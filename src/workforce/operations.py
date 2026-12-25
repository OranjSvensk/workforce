# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Narrow, head-pinned GitHub actions for the CLI."""
import re
from pathlib import Path

from .issue import IssueError, _target, _with_token, _checked_labels, _label_exists, api_request
from .review import emit, pages
from . import autonomy

PR = ("pr-ready", "pr-draft", "pr-edit", "pr-close", "pr-reopen", "review-submit",
      "ci-inspect", "ci-rerun", "ci-log")
COMMANDS = PR + ("issue-close", "issue-reopen", "apply-labels", "branch-cleanup")
READ = ("ci-inspect", "ci-log")


def register(commands):
    for cmd in COMMANDS:
        if cmd == "branch-cleanup":
            p = commands.add_parser(cmd, help="Delete your own pushed feature branch")
            autonomy.common(p)
            p.add_argument("branch", help="Your own branch name")
            p.add_argument("--sha", required=True, help="Full expected remote head SHA")
            p.add_argument("--execute", action="store_true")
            continue
        p = commands.add_parser(cmd, help="Head-pinned PR operation" if cmd in PR else "Issue operation")
        autonomy.common(p)
        p.add_argument("number", type=int)
        if cmd in PR:
            p.add_argument("--sha", required=True, help="Full expected head SHA")
        if cmd=="pr-ready":
            p.add_argument("--check-only",action="store_true")
        if cmd not in READ:
            p.add_argument("--execute", action="store_true")
            p.add_argument("--task")
        if cmd in ("review-submit", "pr-edit"):
            group = p.add_mutually_exclusive_group(required=cmd == "review-submit")
            group.add_argument("--body")
            group.add_argument("--body-file", type=Path)
            if cmd == "pr-edit":
                p.add_argument("--title")
            else:
                p.add_argument("--event", choices=("COMMENT","APPROVE","REQUEST_CHANGES"), default="COMMENT")
        if cmd == "apply-labels":
            p.add_argument("--label", action="append", required=True)
        if cmd in ("ci-log","ci-rerun"):
            p.add_argument("--run", required=True, type=int)
        if cmd == "ci-log":
            p.add_argument("--job", required=True, type=int)


def require(condition, message):
    if not condition:
        raise IssueError(message)


def pinned(item, args, repo):
    require(item["number"] == args.number and item["head"]["sha"] == args.sha and
            all((item[k]["repo"] or {}).get("full_name","").casefold() == repo.casefold()
                for k in ("base","head")), "Wrong repository, fork or changed head. Refresh PR status.")
    require(not item["merged"] and item["state"] == ("closed" if args.command == "pr-reopen" else "open"),
            "Unexpected PR state.")


def checks(token, root, sha):
    path = root + "/commits/" + sha
    runs = []
    for page in range(1, 21):
        batch = api_request("GET", path + "/check-runs", token,
                            params=dict(filter="latest", per_page=100, page=page))
        runs.extend(batch["check_runs"])
        if len(runs) >= batch["total_count"]:
            break
    require(len(runs) == batch["total_count"], "Incomplete CI results.")
    status = api_request("GET", path + "/status", token, params={"per_page":1})
    require(status["sha"] == sha, "Wrong status SHA.")
    return runs, status


def green(runs, status, required):
    require(any(c["conclusion"] == "success" for c in runs)
            and all(c["status"] == "completed" and c["conclusion"] in ("success","skipped","neutral")
                    for c in runs)
            and (not status["total_count"] or status["state"] == "success"),
            "CI missing, pending or unsuccessful.")
    for name in required:
        require(any(c["name"] == name and c["conclusion"] == "success"
                    and (c.get("app") or {}).get("slug") == "github-actions" for c in runs),
                "Required GitHub Actions check missing or unsuccessful.")


def change_draft(token, item, ready):
    mutation = "markPullRequestReadyForReview" if ready else "convertPullRequestToDraft"
    query = ("mutation($id:ID!){"+mutation+"(input:{pullRequestId:$id})"
             "{pullRequest{id headRefOid isDraft}}}")
    result = api_request("POST", "/graphql", token,
                         json={"query":query,"variables":{"id":item["node_id"]}})
    require(not result.get("errors"), "GitHub rejected draft change. Check App permissions and PR state.")
    out = result["data"][mutation]["pullRequest"]
    require(out["id"] == item["node_id"] and out["headRefOid"] == item["head"]["sha"]
            and out["isDraft"] is (not ready), "PR changed during update. Inspect before retry.")


def job_log(token, path):
    # Retrieve a single job, never forward credentials to the signed download URL.
    import requests
    from urllib.parse import urlsplit
    with requests.Session() as client:
        client.trust_env = False
        url = "https://api.github.com" + path + "/logs"
        with client.get(url, headers={"Authorization":"Bearer "+token}, timeout=30,
                        allow_redirects=False, stream=True) as r:
            require(r.status_code == 302, "Job logs unavailable. Check Actions read permission.")
            location = r.headers["Location"]
        parsed = urlsplit(location)
        require(parsed.scheme == "https" and not parsed.username and not parsed.password
                and parsed.port in (None,443) and (parsed.hostname or "").endswith(
                    (".blob.core.windows.net",".actions.githubusercontent.com")),
                "Unexpected log storage host.")
    with requests.Session() as client:
        client.trust_env = False
        with client.get(location, timeout=30, allow_redirects=False, stream=True) as r:
            require(r.status_code == 200, "Job log download failed.")
            data = bytearray()
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                require(len(data) <= 8388608, "Log exceeds 8 MiB. Use ci-inspect.")
    for line in data.decode("utf8","replace").splitlines()[-200:]:
        if not re.search(r"(?i)token|secret|password|credential|authorization|private.key|https?://|gh[pousr]_", line):
            emit(line[:1000])


def ci(args, token, root, item, state, details):
    if args.command == "ci-inspect":
        runs, status = checks(token, root, args.sha)
        emit(["status", status["state"] if status["total_count"] else None, status["total_count"]])
        for c in runs:
            emit([c["id"], c["name"], c["status"], c["conclusion"], c.get("details_url")])
            if c["output"]["annotations_count"]:
                for note in pages(token, root + "/check-runs/" + str(c["id"]) + "/annotations"):
                    emit([note["path"],note["start_line"],note["message"][:2000]])
        return
    path = root + "/actions/runs/" + str(args.run)
    run = api_request("GET", path, token)
    require(run["head_sha"] == args.sha and run["head_branch"] == item["head"]["ref"]
            and run["event"] == "pull_request" and run["head_repository"]["full_name"] == root[7:]
            and any(p["number"] == args.number for p in run["pull_requests"]),
            "Workflow must belong to this PR and head.")
    if args.command == "ci-log":
        job = root + "/actions/jobs/" + str(args.job)
        require(api_request("GET",job,token)["run_id"] == args.run,"Unrelated job.")
        job_log(token,job)
        return
    limit = autonomy.ci_retry_limit()
    require(run["status"] == "completed" and run["conclusion"] in ("failure","timed_out")
            and run["run_attempt"] <= limit,
            f"Only failed runs within the retry limit ({limit}) can be retried.")
    pinned(api_request("GET",root+f"/pulls/{args.number}",token), args, root[7:])
    autonomy.reserve_retry(root, args.run, limit=limit)
    state["status"] = "unconfirmed"
    api_request("POST", path + "/rerun-failed-jobs", token)


def branch_cleanup(args):
    from urllib.parse import quote
    require(autonomy.allow_own_branch_cleanup(), "Own branch cleanup is disabled in workforce.json.")
    require(args.branch.startswith(autonomy.branch_prefix()), "Only agent feature branches may be cleaned up.")
    require(re.fullmatch("[0-9a-f]{40}", args.sha), "Expected a full SHA.")
    identity, config, key, repo = _target(args.agent, args.project)
    actor = identity["github_handle"]
    details = {"branch": args.branch, "sha": args.sha}
    emit([actor, repo, "branch-cleanup", details, {}])
    if not args.execute:
        return 0
    previous = autonomy.last_push(repo, args.branch)
    require(previous and previous.get("agent") == args.agent and previous.get("commit") == args.sha,
            "Branch head does not match this agent's last Workforce push.")

    def work(token, root, state):
        ref_path = root + "/git/refs/heads/" + quote(args.branch, safe="/")
        current = api_request("GET", ref_path, token)
        require(current.get("ref") == "refs/heads/" + args.branch
                and (current.get("object") or {}).get("sha") == args.sha,
                "Remote branch head changed. Refresh before deleting.")
        autonomy.running()
        state["status"] = "unconfirmed"
        api_request("DELETE", ref_path, token)
        state["status"] = "success"
        print("Deleted", args.branch, "in", repo)

    _with_token(args.agent, "branch-cleanup", repo, config, key, details, work, scope="contents", access="write")
    return 0


def run(args):
    cmd = args.command
    if cmd == "branch-cleanup":
        return branch_cleanup(args)
    require(min(args.number,getattr(args,"run",1),getattr(args,"job",1)) > 0, "Positive IDs required.")
    if cmd in PR:
        require(re.fullmatch("[0-9a-f]{40}",args.sha), "Expected a full SHA.")
    identity, config, key, repo = _target(args.agent,args.project)
    actor = identity["github_handle"]
    payload = {}
    if cmd in ("review-submit","pr-edit"):
        body = args.body_file.read_text(encoding="utf-8-sig") if args.body_file else args.body
        if body is not None:
            require(body.strip() and len(body) <= 60000, "Invalid body.")
            payload["body"] = body
        if cmd == "pr-edit" and args.title:
            require(args.title.strip() and len(args.title)<=256 and len(args.title.splitlines())==1,"Invalid title.")
            payload["title"] = args.title
        require(payload,"Supply title or body.")
        if cmd == "review-submit":
            payload.update(event=args.event,commit_id=args.sha)
    if cmd == "apply-labels":
        payload["labels"] = _checked_labels(args.label)
    details = {k:v for k,v in vars(args).items() if k in ("number","sha","task","run","job","event")}
    emit([actor,repo,cmd,details,payload])
    inspect = getattr(args,"check_only",False)
    require(not (inspect and args.execute),"Choose --check-only or --execute.")
    if cmd not in READ and not args.execute and not inspect:
        return 0
    scope = "pull_requests" if cmd in PR else "issues"
    extra = {}
    if cmd in ("pr-ready","ci-inspect"):
        extra = {"checks":"read","statuses":"read"}
    # GitHub requires Contents write for GraphQL draft transitions, even for the PR author.
    if cmd in ("pr-ready", "pr-draft") and args.execute and not inspect:
        extra["contents"] = "write"
    if cmd=="ci-rerun":
        from .auth import generate_jwt, verify_installation
        installation = verify_installation(config,generate_jwt(config,key))
        require(installation["permissions"].get("actions")=="write",
                "CI retry needs Actions read/write for this App. Ask the owner to accept the installation change.")
    if cmd in ("ci-log","ci-rerun"):
        extra = {"actions":"read" if cmd == "ci-log" else "write"}

    def work(token, root, state):
        path = root + ("/pulls/" if cmd in PR else "/issues/") + str(args.number)
        item = api_request("GET",path,token)
        if cmd in PR:
            pinned(item,args,repo)
        else:
            require(item["number"] == args.number and "pull_request" not in item,"Expected issue.")
        own = item["user"]["login"].casefold() == actor.casefold()
        if cmd in ("pr-edit","pr-draft"):
            require(own, "Only the author can edit or restore a draft.")
        if cmd == "review-submit":
            if args.event != "COMMENT":
                for commit in pages(token,path+"/commits"):
                    people = (commit.get("author") or {},commit.get("committer") or {})
                    require(all(person.get("login","").casefold()!=actor.casefold() for person in people),
                            "Cannot independently review your own commit.")
            require(not own and not autonomy.contributed(repo,item["head"]["ref"],args.agent),
                    "Independent reviews require another agent.")
        peer_ready = cmd == "pr-ready" and autonomy.peer_ready(args.project)
        if inspect:
            green(*checks(token,root,args.sha),autonomy.required_checks(args.project))
            emit({"green":True,"draft":item["draft"],"grant_required":not (own or peer_ready)})
            state["status"]="checked"
            return
        own_close_allowed = autonomy.allow_own_close_reopen() and own
        if cmd == "pr-close":
            needs_grant = not (own_close_allowed and item.get("draft") is True)
        elif cmd in ("pr-reopen", "issue-close", "issue-reopen"):
            needs_grant = not own_close_allowed
        elif cmd == "pr-ready":
            needs_grant = not (own or peer_ready)
        else:
            needs_grant = False
        if needs_grant:
            autonomy.check_grant(args,cmd,str(args.number)+(":"+args.sha if cmd in PR else ""))
        if cmd.startswith("ci-"):
            ci(args,token,root,item,state,details)
        elif cmd in ("pr-ready","pr-draft"):
            ready = cmd == "pr-ready"
            if item["draft"] is not ready:
                state["status"]="already_set"
                return
            if ready:
                green(*checks(token,root,args.sha),autonomy.required_checks(args.project))
            latest = api_request("GET",path,token)
            pinned(latest,args,repo)
            require(latest["node_id"]==item["node_id"] and latest["draft"] is ready,"PR state changed.")
            if ready and not own and not peer_ready:
                autonomy.check_grant(args,cmd,str(args.number)+":"+args.sha)
            autonomy.running()
            state["status"]="unconfirmed"
            change_draft(token,item,ready)
        else:
            method = "PATCH"
            if cmd == "apply-labels":
                require(all(_label_exists(token,root,n) for n in payload["labels"]),"Existing labels only.")
                method, path = "POST",path+"/labels"
            elif cmd == "review-submit":
                method, path = "POST",path+"/reviews"
            elif cmd != "pr-edit":
                payload["state"] = "open" if cmd.endswith("reopen") else "closed"
            autonomy.running()
            state["status"]="unconfirmed"
            result = api_request(method,path,token,json=payload)
            if cmd == "apply-labels":
                require(set(map(str.casefold,payload["labels"])) <= {x["name"].casefold() for x in result},
                        "Labels unconfirmed.")
            elif cmd == "review-submit":
                require(result["user"]["login"].casefold()==actor.casefold() and result["commit_id"]==args.sha
                        and result["state"]=={"COMMENT":"COMMENTED","APPROVE":"APPROVED",
                        "REQUEST_CHANGES":"CHANGES_REQUESTED"}[args.event], "Unconfirmed review.")
            else:
                require(result["number"]==args.number and all(result[k]==v for k,v in payload.items())
                        and (cmd not in PR or result["head"]["sha"]==args.sha),"Unconfirmed update.")
        state["status"]="success"
        print("Verified",cmd,repo,args.number)

    _with_token(args.agent,"pr-ready.check" if inspect else cmd,repo,config,key,details,work,scope=scope,
                access="read" if inspect or cmd in READ+("ci-rerun",) else "write",extra=extra)
    return 0
