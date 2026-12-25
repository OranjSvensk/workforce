# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Local policy, short-lived owner grants and branch ownership."""
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import quote

from .auth import AGENTS as REGISTERED, ROOT, api_request, generate_jwt, verify_installation
from .session import SessionError, assignment, verified_workspace, verified_app_config, git
from .audit import audit, audit_lines, AUDIT_FILE

ALL_AGENTS = tuple(REGISTERED)
DELEGATED = ("pr-ready","pr-close","pr-reopen","issue-close","issue-reopen")
COMMANDS = ("capabilities","authorize","revoke","permit-check","grants","pause","resume")
DB = ROOT / "logs" / "workforce-state.sqlite3"
STOP = ROOT / "logs" / "PAUSED"


def load_registry():
    path = ROOT / "workforce.json"
    try:
        with path.open(encoding="utf-8-sig") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}


def policy():
    return load_registry().get("policy", {})


def project_config(project):
    return load_registry().get("projects", {}).get(project, {})


def delegated():
    """Built-in operations plus any the owner names for tools outside this one."""
    return DELEGATED + tuple(x for x in policy().get("custom_operations", []) if re.fullmatch(r"[a-z][a-z0-9-]{1,31}",x))


def branch_prefix():
    """Agents only push branches under this prefix, such as agent/fix-login."""
    prefix = str(policy().get("branch_prefix", "agent/"))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/",prefix):
        raise SessionError("Set policy.branch_prefix to one folder, such as agent/.")
    return prefix


def peer_ready(project):
    """Whether agents may mark each other's verified green PRs ready here."""
    return project_config(project).get("allow_peer_ready") is True


def new_labels(project):
    """Whether agents may create labels here without asking the owner."""
    return project_config(project).get("allow_new_labels") is True


def autonomous_agents():
    configured = policy().get("autonomous_agents")
    # No list, or an empty one, means nobody acts without the owner.
    return tuple(a for a in configured if a in ALL_AGENTS) if isinstance(configured, list) else ()


def allow_own_close_reopen():
    return bool(policy().get("allow_own_close_reopen", False))


def allow_own_branch_cleanup():
    return bool(policy().get("allow_own_branch_cleanup", False))


def allow_draft_pr_fast_forward():
    return bool(policy().get("allow_draft_pr_fast_forward", False))


def allow_wildcard_pr_grant():
    return bool(policy().get("allow_wildcard_pr_grant", False))


def max_grant_hours():
    raw = policy().get("max_grant_hours", 24)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 24
    return max(1, min(value, 168))


def ci_retry_limit():
    raw = policy().get("ci_retry_limit", 1)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 1
    return max(1, min(value, 3))


def common(p):
    p.add_argument("agent", choices=ALL_AGENTS)
    p.add_argument("project")


def register(commands):
    limit = max_grant_hours()
    for cmd in COMMANDS:
        p = commands.add_parser(cmd)
        if cmd in ("pause","resume"):
            continue
        common(p)
        if cmd in ("authorize","permit-check","revoke"):
            p.add_argument("--task",required=True)
        if cmd in ("authorize","permit-check"):
            p.add_argument("--allow", choices=delegated(), required=True)
            p.add_argument("--target", required=True)
        if cmd == "authorize":
            p.add_argument("--hours", type=int, choices=range(1, limit + 1), default=8)
        if cmd == "capabilities":
            p.add_argument("--live",action="store_true")


def running():
    try:
        STOP.stat()
    except FileNotFoundError:
        return
    raise SessionError("Workforce paused by operator. Reads and revocation remain available.")


def registered(agent,project):
    if agent not in autonomous_agents():
        raise SessionError("This agent isn't in policy.autonomous_agents.")
    identity, target = assignment(agent,project)
    verified_workspace(identity,target)
    return identity,target


def required_checks(project):
    configured = project_config(project).get("required_checks")
    if isinstance(configured, list):
        return tuple(str(name) for name in configured if str(name).strip())
    return ()


@contextmanager
def transaction():
    DB.parent.mkdir(exist_ok=True)
    db = sqlite3.connect(DB,timeout=8)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS permits (
                agent TEXT, project TEXT, repo TEXT, task TEXT, action TEXT, target TEXT, expires INTEGER,
                PRIMARY KEY(agent,project,repo,task,action,target))""")
            db.execute("CREATE TABLE IF NOT EXISTS retries(repo TEXT, run INTEGER, PRIMARY KEY(repo,run))")
            db.execute("CREATE TABLE IF NOT EXISTS retry_counts(repo TEXT, run INTEGER, count INTEGER, PRIMARY KEY(repo,run))")
            yield db
    finally:
        db.close()


def reserve_retry(repo,run,limit=None):
    running()
    allowed = ci_retry_limit() if limit is None else max(1, int(limit))
    with transaction() as db:
        row = db.execute("SELECT count FROM retry_counts WHERE repo=? AND run=?", (repo, run)).fetchone()
        if row:
            used = row[0]
        else:
            legacy = db.execute("SELECT 1 FROM retries WHERE repo=? AND run=?", (repo, run)).fetchone()
            used = 1 if legacy else 0
        if used >= allowed:
            raise SessionError(f"Retry limit reached ({used}/{allowed}). Inspect its status.")
        new_count = used + 1
        db.execute("INSERT OR REPLACE INTO retry_counts VALUES(?,?,?)", (repo, run, new_count))
        db.execute("INSERT OR IGNORE INTO retries VALUES(?,?)", (repo, run))
        return new_count


def safe_name(value):
    if not value or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",value):
        raise SessionError("Use a short task identifier.")


def eligible(agent,action):
    if action not in delegated() or agent not in autonomous_agents():
        return False
    chosen = policy().get("delegated_eligibility", {}).get(action)
    return chosen is None or agent in chosen


def validate_target(action,target):
    if action.startswith("pr-"):
        pattern = r"[1-9][0-9]{0,9}:([a-f0-9]{40}|\*)" if allow_wildcard_pr_grant() else r"[1-9][0-9]{0,9}:[a-f0-9]{40}"
    elif action.startswith("issue-"):
        pattern = r"[1-9][0-9]{0,9}"
    else:
        pattern = r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}"
    if not re.fullmatch(pattern,target):
        raise SessionError("Expected PR:SHA (or PR:* when allowed), an issue number, or a short exact target.")


def check_grant(args,action,target):
    running()
    if not eligible(args.agent,action):
        raise SessionError("Operation unavailable for this agent.")
    validate_target(action,target)
    _,project = registered(args.agent,args.project)
    if not args.task:
        raise SessionError("Use --task with an owner-approved grant.")
    safe_name(args.task)
    candidates = [target]
    if action.startswith("pr-") and ":" in target and not target.endswith(":*") and allow_wildcard_pr_grant():
        candidates.append(target.split(":", 1)[0] + ":*")
    with transaction() as db:
        for candidate in candidates:
            row = db.execute("""SELECT expires FROM permits WHERE agent=? AND project=? AND repo=?
                AND task=? AND action=? AND target=?""",
                (args.agent,args.project,project["repository"],args.task,action,candidate)).fetchone()
            if row and row[0] > time.time():
                return row[0]
        raise SessionError("No current owner grant for this agent, task, operation and target.")


def owner(message):
    # No password handling, stdin fallback, environment flag or auto-confirm mode.
    from .owner_consent import verify
    try:
        verified = verify(message)
    except OSError:
        verified = False
    if not verified:
        raise SessionError("Windows Hello verification unavailable or declined. No change.")


def last_push(repo, branch):
    # A damaged line is skipped. If it held the newest push, own_branch sees a head
    # that doesn't match and refuses, so a gap never grants a push.
    last = None
    for r, _ in audit_lines(AUDIT_FILE):
        if (r and r.get("operation")=="git.push" and r.get("repository")==repo
            and r.get("status")=="success" and r.get("branch")==branch):
            last = r
    return last


def contributed(repo,branch,agent):
    # A damaged line that names the branch counts as a contribution, so a gap in
    # the log can't let an agent review its own work.
    return any(branch in line if r is None else
               r.get("agent")==agent and r.get("operation")=="git.push" and r.get("status")=="success"
               and r.get("repository")==repo and r.get("branch")==branch
               for r, line in audit_lines(AUDIT_FILE))


def _remote_branch_sha(repository, branch, token):
    endpoint = "/repos/" + repository + "/git/matching-refs/heads/" + quote(branch, safe="/")
    refs = api_request("GET", endpoint, token)
    matches = [r for r in refs if r["ref"] == "refs/heads/" + branch]
    return matches[0]["object"]["sha"] if matches else None


def verified_draft_pr(plan, draft_pr, remote_sha, token):
    if draft_pr <= 0:
        raise SessionError("Use a positive pull request number for --draft-pr.")
    pr = api_request("GET", f"/repos/{plan.repository}/pulls/{draft_pr}", token)
    head = pr.get("head") or {}
    base = pr.get("base") or {}
    head_repo = (head.get("repo") or {}).get("full_name") or ""
    base_repo = (base.get("repo") or {}).get("full_name") or ""
    if (
        pr.get("number") != draft_pr
        or pr.get("state") != "open"
        or pr.get("merged") is True
        or pr.get("draft") is not True
    ):
        raise SessionError(f"PR #{draft_pr} is not an open draft pull request.")
    if (
        head_repo.casefold() != plan.repository.casefold()
        or base_repo.casefold() != plan.repository.casefold()
    ):
        raise SessionError(f"PR #{draft_pr} must be a same-repository pull request.")
    if head.get("ref") != plan.branch:
        raise SessionError(f"PR #{draft_pr} targets branch {head.get('ref')!r}, not {plan.branch!r}.")
    if head.get("sha") != remote_sha:
        raise SessionError(f"PR #{draft_pr} head changed while checking. Retry after verifying the branch.")
    return pr


def own_branch(plan, agent, config, token, draft_pr=0):
    running()
    default = getattr(plan, "default", "master")
    if plan.branch.casefold() in {default.casefold(), "main", "master", "head"}:
        raise SessionError("Refusing to push to the default branch.")
    if git(plan.workspace, "show", "-s", "--format=%ae%n%ce", plan.head).splitlines() != [config["git_email"]] * 2:
        raise SessionError("Head author and committer must match the assigned App.")
    if draft_pr:
        if agent not in autonomous_agents() or not allow_draft_pr_fast_forward():
            raise SessionError("Draft PR fast-forward is disabled in workforce.json.")
        remote_sha = _remote_branch_sha(plan.repository, plan.branch, token)
        if not remote_sha:
            raise SessionError(f"Branch {plan.branch} does not exist on origin; cannot fast-forward PR #{draft_pr}.")
        verified_draft_pr(plan, draft_pr, remote_sha, token)
        try:
            merge_base = git(plan.workspace, "merge-base", remote_sha, plan.head)
        except SessionError as error:
            raise SessionError(
                f"Remote commit {remote_sha[:12]} is not available locally. Fetch PR #{draft_pr} first."
            ) from error
        if merge_base != remote_sha:
            raise SessionError(
                f"Push is not a fast-forward over PR #{draft_pr} head {remote_sha[:12]}."
            )
        return remote_sha
    if not plan.branch.startswith(branch_prefix()):
        raise SessionError(f"Choose a feature branch under {branch_prefix()}.")
    previous = last_push(plan.repository, plan.branch)
    if previous and previous["agent"] != agent:
        raise SessionError("Branch belongs to another agent.")
    remote_sha = _remote_branch_sha(plan.repository, plan.branch, token)
    if remote_sha and (not previous or remote_sha != previous["commit"]):
        raise SessionError("Existing branch lacks a matching Workforce push. Use a fresh branch or --draft-pr.")
    if not remote_sha and previous:
        raise SessionError("Previously pushed branch disappeared. Use a fresh branch.")
    return remote_sha


def run(args):
    cmd = args.command
    if cmd in ("pause","resume"):
        STOP.parent.mkdir(exist_ok=True)
        if cmd=="pause":
            STOP.touch()
        else:
            owner("Resume Workforce operations for all agents")
            STOP.unlink(missing_ok=True)
        audit("owner" if cmd=="resume" else "local",cmd,"local","success")
        print(cmd)
        return 0
    identity,target = registered(args.agent,args.project)
    repo = target["repository"]
    if cmd=="capabilities":
        print(identity["github_handle"],repo,target.get("roles",{}).get(args.agent,""))
        print("Paused:",STOP.exists())
        print("Autonomous within assigned tasks: own feature push, draft-pr, own pr-edit/pr-ready/pr-draft,")
        if allow_own_close_reopen():
            print("own draft pr-close/pr-reopen, own issue-close/issue-reopen,")
        if allow_own_branch_cleanup():
            print("own branch-cleanup,")
        if allow_draft_pr_fast_forward():
            print("fast-forward push to existing open same-repo draft PRs (--draft-pr),")
        print(f"issue, comments, apply-labels, independent reviews, CI inspection and up to {ci_retry_limit()} failed-job retries.")
        peers = peer_ready(args.project)
        if peers:
            print("Also here: marking other agents' verified green PRs ready.")
        allowed = [x for x in delegated() if eligible(args.agent,x) and not (peers and x=="pr-ready")]
        print("Owner grant:",", ".join(allowed),f"(max {max_grant_hours()}h)")
        print("No merge, publication, default/force push, credential access or administration.")
        if args.live:
            config,key = verified_app_config(args.agent,identity,target)
            app = verify_installation(config,generate_jwt(config,key))
            permissions = app["permissions"]
            if permissions.get("actions") != "write":
                print("CI retry unavailable until the owner enables Actions read/write.")
            print(json.dumps({k:permissions.get(k,"none") for k in
                  ("contents","pull_requests","issues","checks","statuses","actions","workflows","discussions")}))
            audit(args.agent,"capabilities",repo,"success")
        return 0
    if cmd=="permit-check":
        expires = check_grant(args,args.allow,args.target)
        audit(args.agent,cmd,repo,"success",task=args.task,action=args.allow,target=args.target)
        print("Valid until",expires,"UTC epoch seconds")
        return 0
    if cmd=="grants":
        with transaction() as db:
            for r in db.execute("SELECT * FROM permits WHERE agent=? AND project=? AND repo=? AND expires>?",
                                (args.agent,args.project,repo,time.time())):
                print(json.dumps(dict(r)))
        return 0
    safe_name(args.task)
    key = (args.agent,args.project,repo,args.task)
    if cmd=="authorize":
        if not eligible(args.agent,args.allow):
            raise SessionError("Operation unavailable for this agent.")
        running()
        validate_target(args.allow,args.target)
        owner(f"{args.agent} {repo} task {args.task} {args.allow} {args.target} for {args.hours}h")
        running()
    with transaction() as db:
        if cmd=="authorize":
            db.execute("INSERT OR REPLACE INTO permits VALUES(?,?,?,?,?,?,?)",
                       (*key,args.allow,args.target,int(time.time())+args.hours*3600))
        else:
            db.execute("DELETE FROM permits WHERE agent=? AND project=? AND repo=? AND task=?",key)
    audit(args.agent,cmd,repo,"success",task=args.task,action=getattr(args,"allow",None),
          target=getattr(args,"target",None),hours=getattr(args,"hours",None))
    print(cmd,args.task)
    return 0
