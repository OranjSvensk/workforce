"""Drafts that agents write and the owner may post under their own account.

An agent can only save a draft. Posting needs three things together: the exact
draft the owner saw (matched by its digest), a GitHub sign-in that only they
can complete, and Windows Hello for that one post. The sign-in token arrives on
standard input and is never written to disk, printed to a terminal or logged.
"""

import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from . import autonomy
from .auth import API_URL, REGISTRY_AGENTS, api_request
from .audit import audit, failure_reason
from .safety import clean
from .session import SessionError, select_project

KINDS = {"issue": "a new issue", "issue-comment": "issue", "pr-comment": "PR",
         "discussion-comment": "discussion", "discussion-reply": "discussion"}
AGENT_COMMANDS = ("owner-draft", "owner-drafts")
OWNER_COMMANDS = ("owner-sign-in", "owner-sign-out", "owner-post", "owner-decline")
COMMANDS = AGENT_COMMANDS + OWNER_COMMANDS
MAX_BODY, MAX_WAITING, DRAFT_DAYS = 10_000, 10, 7
DEVICE_PAGE = "https://github.com/login/device"
TOKEN = re.compile(r"ghu_[A-Za-z0-9_]{20,255}")
# Characters that can make text read differently from what is really there.
HIDDEN = re.compile("[\u200b\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff\x00-\x08\x0b-\x1f\x7f]")
CREDIT = re.compile(r"(?im)^\W*(posted by|co-authored-by|generated (with|by)|claude-session)\b")
PC_PATH = re.compile(r"(?i)\b[a-z]:[\\/](users|home)\b")


def require(condition, message):
    if not condition:
        raise SessionError(message)


def graphql(token, query, **variables):
    response = api_request("POST", "/graphql", token, json={"query": query, "variables": variables})
    require(not response.get("errors") and response.get("data"), "GraphQL operation failed. Verify before retrying.")
    return response["data"]


def register(commands):
    for cmd in COMMANDS:
        p = commands.add_parser(cmd)
        if cmd in AGENT_COMMANDS:
            autonomy.common(p)
        else:
            p.add_argument("project")
        if cmd == "owner-draft":
            p.add_argument("--kind", choices=KINDS, required=True)
            p.add_argument("--number", type=int, help="Issue, PR or discussion number")
            p.add_argument("--reply-to", help="Top-level comment node ID, for discussion-reply")
            p.add_argument("--title", help="For a new issue")
            p.add_argument("--body-file", type=Path, required=True)
            p.add_argument("--execute", action="store_true", help="Save the draft for the owner to decide")
        if cmd in ("owner-post", "owner-decline"):
            p.add_argument("digest", help="Full digest of the draft that was shown")


def settings(project):
    """This project's owner-post settings. Anything missing means switched off."""
    project, registry = select_project(project)
    target = registry["projects"][project]
    found = target.get("owner_posts") or {}
    require(registry.get("policy", {}).get("allow_owner_posts") is True and found.get("enabled") is True,
            "Posting as the owner is switched off in workforce.json.")
    require(re.fullmatch(r"[A-Za-z0-9._-]{8,64}", str(found.get("app_client_id", ""))),
            "Add the owner App's client ID to workforce.json first.")
    require(type(found.get("repository_id")) is int and isinstance(found.get("blocked_categories"), list),
            "Owner post settings are incomplete in workforce.json.")
    return {**found, "repository": target["repository"], "login": registry["owner"]["github_username"]}


def digest_of(draft):
    keys = ("project", "repository", "agent", "kind", "number", "reply_to", "title", "body")
    return hashlib.sha256(json.dumps({k: draft[k] for k in keys}, sort_keys=True).encode()).hexdigest()


def code_of(digest):
    """Shown in the companion and in the Windows Hello prompt, so the owner can match them."""
    return digest[:6].upper()


def where(draft):
    return "a new issue" if draft["kind"] == "issue" else f"{KINDS[draft['kind']]} #{draft['number']}"


def check_text(text, what, limit):
    require(text and text.strip() and len(text) <= limit, f"Use a {what} of 1 to {limit} characters.")
    require(not HIDDEN.search(text), f"The {what} contains hidden characters. Remove them.")
    require(not CREDIT.search(text), f"The {what} has a credit or signature line. The owner's posts carry none.")
    require(not PC_PATH.search(text), f"The {what} contains a path from this PC. Remove it.")
    clean(text)


def make_draft(args, config):
    try:
        body = args.body_file.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise SessionError("Could not read the --body-file as UTF-8 text.") from error
    check_text(body, "body", MAX_BODY)
    if args.kind == "issue":
        require(args.number is None, "A new issue has no number yet.")
        check_text(args.title, "title", 256)
        require("\n" not in args.title, "Use a one-line title.")
    else:
        require(args.number and args.number > 0 and not args.title, "Give the --number and no --title.")
    require(bool(args.reply_to) == (args.kind == "discussion-reply"), "Use --reply-to with discussion-reply only.")
    require(not args.reply_to or re.fullmatch(r"[\w=-]{4,128}", args.reply_to), "Invalid comment ID.")
    draft = dict(project=args.project, repository=config["repository"], agent=args.agent, kind=args.kind,
                 number=args.number, reply_to=args.reply_to, title=args.title, body=body)
    return {**draft, "digest": digest_of(draft)}


# Storage -----------------------------------------------------------------
def table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS owner_drafts (
        digest TEXT PRIMARY KEY, project TEXT, state TEXT, created INTEGER, data TEXT)""")


def fresh(created):
    return time.time() - created < DRAFT_DAYS * 86400


def load(db, project, digest):
    """The waiting draft with this digest, checked against its own text."""
    table(db)
    row = db.execute("SELECT state, created, data FROM owner_drafts WHERE digest=? AND project=?",
                     (digest, project)).fetchone()
    require(row, "That draft doesn't exist.")
    draft = json.loads(row["data"])
    require(draft["digest"] == digest == digest_of(draft), "The draft changed after it was saved. Nothing was posted.")
    require(row["state"] == "waiting", f"That draft is already {row['state']}.")
    require(fresh(row["created"]), "That draft expired. Ask the agent for a new one.")
    return draft


def move(project, digest, old, new):
    with autonomy.transaction() as db:
        table(db)
        changed = db.execute("UPDATE owner_drafts SET state=? WHERE digest=? AND project=? AND state=?",
                             (new, digest, project, old)).rowcount
    require(changed == 1, "Someone else already handled that draft.")


def save(draft):
    with autonomy.transaction() as db:
        table(db)
        row = db.execute("SELECT state, created FROM owner_drafts WHERE digest=?", (draft["digest"],)).fetchone()
        require(not row, f"This exact draft is already {row['state'] if row else ''}. Don't send it again.")
        waiting = [r for r in db.execute("SELECT created FROM owner_drafts WHERE project=? AND state='waiting'",
                                         (draft["project"],)) if fresh(r["created"])]
        require(len(waiting) < MAX_WAITING, "Too many drafts are waiting for the owner. Wait for a decision first.")
        db.execute("INSERT INTO owner_drafts VALUES (?,?,?,?,?)",
                   (draft["digest"], draft["project"], "waiting", int(time.time()), json.dumps(draft)))


# GitHub ------------------------------------------------------------------
def web(url, **data):
    """A sign-in request to github.com itself. These carry no authorization header."""
    with requests.Session() as client:
        client.trust_env = False
        response = client.post(url, data=data, headers={"Accept": "application/json"},
                               timeout=30, allow_redirects=False)
    require(response.status_code == 200, "GitHub refused the sign-in request. Check the App's client ID and device flow.")
    return response.json()


def revoke(token):
    """GitHub's public revocation endpoint. It refuses requests that are signed in."""
    with requests.Session() as client:
        client.trust_env = False
        response = client.post(f"{API_URL}/credentials/revoke", json={"credentials": [token]},
                               headers={"Accept": "application/vnd.github+json"}, timeout=30, allow_redirects=False)
    return response.status_code == 202


def read_token():
    require(not sys.stdin.isatty(), "This command is run by the companion, not typed.")
    token = sys.stdin.readline(400).strip()
    require(TOKEN.fullmatch(token), "Sign in to GitHub from the companion first.")
    return token


def check_owner(config, token):
    user = api_request("GET", "/user", token)
    require(user.get("type") == "User" and user.get("login", "").casefold() == config["login"].casefold(),
            f"That GitHub sign-in isn't {config['login']}.")
    repo = api_request("GET", f"/repos/{config['repository']}", token)
    require(repo.get("id") == config["repository_id"]
            and repo.get("full_name", "").casefold() == config["repository"].casefold(),
            "The sign-in can't reach the registered repository.")


def say(**value):
    print(json.dumps(value), flush=True)


def sign_in(config, project):
    require(not sys.stdout.isatty(), "This command is run by the companion, not typed.")
    client = config["app_client_id"]
    start = web("https://github.com/login/device/code", client_id=client)
    require(start.get("verification_uri") == DEVICE_PAGE
            and re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", start.get("user_code", "")),
            "GitHub didn't start the sign-in. Turn on device flow in the App's settings.")
    say(user_code=start["user_code"], page=DEVICE_PAGE)
    wait = max(5, int(start.get("interval", 5)))
    deadline = time.monotonic() + min(900, int(start.get("expires_in", 900)))
    while True:
        require(time.monotonic() < deadline, "The sign-in code expired. Start again.")
        time.sleep(wait)
        found = web("https://github.com/login/oauth/access_token", client_id=client,
                    device_code=start["device_code"], repository_id=config["repository_id"],
                    grant_type="urn:ietf:params:oauth:grant-type:device_code")
        error = found.get("error")
        if error == "slow_down":
            wait += 5
        elif error == "access_denied":
            raise SessionError("You cancelled the GitHub sign-in.")
        elif error and error != "authorization_pending":
            raise SessionError("GitHub ended the sign-in. Start again.")
        elif not error:
            break
    token = found.get("access_token", "")
    require(TOKEN.fullmatch(token), "GitHub returned an unexpected token.")
    try:
        # A token that never expires is more than one session needs.
        require(type(found.get("expires_in")) is int, "Turn on expiring user tokens in the App's settings.")
        check_owner(config, token)
    except BaseException:
        revoke(token)
        raise
    audit("owner", "owner.sign_in", config["repository"], "success")
    say(token=token, expires_in=min(found["expires_in"], 28800), login=config["login"])


def discussion_target(config, draft, token):
    owner, name = config["repository"].split("/")
    found = graphql(token, "query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){discussion(number:$n)"
                    "{id number locked closed category{name}}}}", o=owner, r=name, n=draft["number"])
    item = found["repository"]["discussion"]
    require(item and item["number"] == draft["number"], "That discussion doesn't exist.")
    require(not item["locked"] and not item["closed"], "That discussion is closed or locked.")
    blocked = {c.casefold() for c in config["blocked_categories"]}
    require(item["category"]["name"].casefold() not in blocked, "Drafts can't be posted in that category.")
    if draft["reply_to"]:
        parent = graphql(token, "query($i:ID!){node(id:$i){... on DiscussionComment{discussion{id} replyTo{id}}}}",
                         i=draft["reply_to"])["node"] or {}
        require((parent.get("discussion") or {}).get("id") == item["id"] and not parent.get("replyTo"),
                "Reply to a top-level comment in that discussion.")
    return item["id"]


def check_target(config, draft, token):
    if draft["kind"] == "issue":
        return None
    if draft["kind"].startswith("discussion"):
        return discussion_target(config, draft, token)
    item = api_request("GET", f"/repos/{config['repository']}/issues/{draft['number']}", token)
    require(item["number"] == draft["number"] and ("pull_request" in item) == (draft["kind"] == "pr-comment"),
            f"#{draft['number']} isn't the kind of item this draft was written for.")
    require(item["state"] == "open" and not item.get("locked"), f"#{draft['number']} is closed or locked.")
    return None


def send(config, draft, target, token):
    """Send once and confirm GitHub saved the same text under the owner's account."""
    root = f"/repos/{config['repository']}/issues"
    if draft["kind"].startswith("discussion"):
        fields = {"discussionId": target, "body": draft["body"]}
        if draft["reply_to"]:
            fields["replyToId"] = draft["reply_to"]
        made = graphql(token, "mutation($i:AddDiscussionCommentInput!){addDiscussionComment(input:$i)"
                       "{comment{url body author{login}}}}", i=fields)["addDiscussionComment"]["comment"]
        login, url = made["author"]["login"], made["url"]
    else:
        path, fields = ((root, {"title": draft["title"], "body": draft["body"]}) if draft["kind"] == "issue"
                        else (f"{root}/{draft['number']}/comments", {"body": draft["body"]}))
        made = api_request("POST", path, token, json=fields)
        login, url = made["user"]["login"], made["html_url"]
    require(login.casefold() == config["login"].casefold()
            and made["body"].replace("\r\n", "\n") == draft["body"]
            and url.startswith(f"https://github.com/{config['repository']}/"), "GitHub's answer didn't match the draft.")
    return url


def post(config, project, digest):
    token = read_token()
    autonomy.running()
    with autonomy.transaction() as db:
        draft = load(db, project, digest)
    require(draft["repository"] == config["repository"], "The draft is for a different repository.")
    check_owner(config, token)
    check_target(config, draft, token)
    autonomy.owner(f"post as {config['login']} on {where(draft)}, code {code_of(digest)}")
    autonomy.running()
    details = dict(kind=draft["kind"], digest=digest, approval="windows-hello", posted_as=config["login"])
    if draft["number"]:
        details["number"] = draft["number"]
    move(project, digest, "waiting", "sending")
    state = "waiting"  # nothing has left this PC yet, so a failure may be tried again
    audit(draft["agent"], "owner.post", config["repository"], "started", **details)
    try:
        target = check_target(config, draft, token)
        state = "unconfirmed"
        details["url"] = send(config, draft, target, token)
        state = "posted"
    except Exception as error:
        details["reason"] = failure_reason(error)
        if state == "unconfirmed":
            raise SessionError("GitHub didn't confirm the post. Check the page before trying again.") from error
        raise
    finally:
        move(project, digest, "sending", state)
        audit(draft["agent"], "owner.post", config["repository"],
              {"posted": "success", "waiting": "failed"}.get(state, state), **details)
    say(url=details["url"])


def run(args):
    cmd = args.command
    if cmd == "owner-sign-out":
        # Works even when the feature has been switched off.
        require(revoke(read_token()), "GitHub didn't confirm the sign-out. The sign-in ends within 8 hours.")
        audit("owner", "owner.sign_out", "local", "success")
        return 0
    if cmd == "owner-decline":
        with autonomy.transaction() as db:
            draft = load(db, args.project, args.digest)
        move(args.project, args.digest, "waiting", "declined")
        audit("owner", "owner.decline", draft["repository"], "recorded", digest=args.digest, drafted_by=draft["agent"])
        return 0
    config = settings(args.project)
    if cmd == "owner-sign-in":
        sign_in(config, args.project)
        return 0
    if cmd == "owner-post":
        post(config, args.project, args.digest)
        return 0
    autonomy.registered(args.agent, args.project)
    if cmd == "owner-drafts":
        with autonomy.transaction() as db:
            table(db)
            for row in db.execute("SELECT state, created, data FROM owner_drafts WHERE project=? ORDER BY created",
                                  (args.project,)):
                draft = json.loads(row["data"])
                if draft["agent"] == args.agent:
                    state = "expired" if row["state"] == "waiting" and not fresh(row["created"]) else row["state"]
                    say(state=state, code=code_of(draft["digest"]), where=where(draft),
                        saved=datetime.fromtimestamp(row["created"], timezone.utc).isoformat())
        return 0
    draft = make_draft(args, config)
    name = REGISTRY_AGENTS[args.agent]["name"]
    print(f"Draft by {name}, to post as {config['login']} on {where(draft)}. Code {code_of(draft['digest'])}.")
    if draft["title"]:
        print(f"Title: {draft['title']}")
    print(draft["body"])
    if not args.execute:
        print("Local preview only. Use --execute to ask the owner. Only they can post it.")
        return 0
    autonomy.running()
    save(draft)
    audit(args.agent, "owner.draft", config["repository"], "recorded", kind=draft["kind"], digest=draft["digest"],
          **({"number": draft["number"]} if draft["number"] else {}))
    print("Saved. The owner will see it in the companion. Don't post it any other way.")
    return 0
