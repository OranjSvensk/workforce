# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Read issues and pull requests, and comment on them."""
import json
from pathlib import Path

from .auth import AGENTS
from .issue import IssueError, MAX_BODY, _target, _with_token, api_request

COMMANDS = {
    "issue-read": "Read an issue and its comments",
    "issue-search": "Find literal text in issue titles and bodies",
    "label-list": "List repository labels",
    "pr-diff": "Show changed files and available patch hunks",
    "pr-read": "Read a pull request, its reviews and its comments",
    "issue-comment": "Preview or post an approved issue comment",
    "pr-comment": "Preview or post an approved pull request comment",
}
NUMBERED = ("issue-read", "issue-comment", "pr-diff", "pr-read", "pr-comment")
POSTING = ("issue-comment", "pr-comment")
PULL_SCOPED = ("pr-diff", "pr-read", "pr-comment")


def register(commands):
    for name, help_text in COMMANDS.items():
        parser = commands.add_parser(name, help=help_text)
        parser.add_argument("agent", choices=AGENTS)
        parser.add_argument("project")
        if name in NUMBERED:
            parser.add_argument("number", type=int)
        if name == "issue-search":
            parser.add_argument("query")
            parser.add_argument("--state", choices=("open", "closed", "all"), default="all")
        if name in POSTING:
            group = parser.add_mutually_exclusive_group(required=True)
            group.add_argument("--body")
            group.add_argument("--body-file", type=Path)
            parser.add_argument("--execute", action="store_true", help="Post the previewed in-scope comment")


def pages(token, path, **params):
    page = 1
    while True:
        batch = api_request("GET", path, token, params=dict(params, page=page, per_page=100))
        yield from batch
        if len(batch) < 100:
            return
        page += 1


def emit(value):
    print(json.dumps(value, ensure_ascii=True))


def run(args):
    cmd = args.command
    number = getattr(args, "number", None)
    if number is not None and number < 1:
        raise IssueError("Use a positive number.")
    identity, config, key, repo = _target(args.agent, args.project)
    actor = identity["github_handle"]
    print(f"GitHub App: {actor} | Repository: {repo}")
    details = {"number": number} if number else {}
    posting = cmd in POSTING
    if posting:
        try:
            body = args.body_file.read_text(encoding="utf-8-sig") if args.body_file else args.body
        except (OSError, UnicodeError) as error:
            raise IssueError("Could not read UTF-8 comment file.") from error
        if not body.strip() or len(body) > MAX_BODY:
            raise IssueError(f"Use a nonblank comment up to {MAX_BODY} characters.")
        print(f"{'Pull request' if cmd == 'pr-comment' else 'Issue'} #{number} comment:")
        emit(body)
        if not args.execute:
            print("Local preview only. Use --execute for an in-scope comment.")
            return 0
    if cmd == "issue-search" and not args.query.strip():
        raise IssueError("Supply search text.")

    def work(token, endpoint, state):
        path = f"{endpoint}/issues/{number}"
        if cmd == "pr-diff":
            pull = f"{endpoint}/pulls/{number}"
            expected = api_request("GET", pull, token)["changed_files"]
            count = 0
            for file in pages(token, pull + "/files"):
                count += 1
                emit([file["status"], file.get("previous_filename"), file["filename"]])
                patch = file.get("patch") or "[Patch unavailable from GitHub]"
                print(patch.replace("\x1b", "\\x1b").encode("ascii", "backslashreplace").decode())
            if count != expected:
                raise IssueError(f"Incomplete diff. Received {count} of {expected} files.")
        elif cmd in ("pr-read", "pr-comment"):
            pull = f"{endpoint}/pulls/{number}"
            item = api_request("GET", pull, token)
            if item.get("number") != number:
                raise IssueError("Expected the requested pull request.")
            if cmd == "pr-comment":
                if item.get("state") != "open":
                    raise IssueError("Comment only on an open pull request.")
                state["status"] = "unconfirmed"
                result = api_request("POST", path + "/comments", token, json={"body": body})
                if (result.get("user", {}).get("login", "").casefold() != actor.casefold()
                        or result.get("body") != body or type(result.get("id")) is not int
                        or not result.get("issue_url", "").endswith(path)):
                    raise IssueError("Unconfirmed comment. Check the pull request before retrying.")
                details["comment_id"] = result["id"]
                print(f"https://github.com/{repo}/pull/{number}#issuecomment-{result['id']}")
            else:
                emit([number, item["state"], item.get("draft"), item.get("merged"), item["title"],
                      item["user"]["login"], item["head"]["ref"], item["head"]["sha"],
                      item["base"]["ref"], item.get("body")])
                for review_item in pages(token, pull + "/reviews"):
                    emit(["review", review_item.get("submitted_at"), review_item["user"]["login"],
                          review_item["state"], review_item.get("body")])
                for comment in pages(token, pull + "/comments"):
                    emit(["review-comment", comment["created_at"], comment["user"]["login"],
                          comment.get("path"), comment.get("line"), comment["body"]])
                for comment in pages(token, path + "/comments"):
                    emit(["comment", comment["created_at"], comment["user"]["login"], comment["body"]])
        elif cmd == "label-list":
            for label in pages(token, endpoint + "/labels"):
                emit([label["name"], label["color"], label.get("description")])
        elif cmd == "issue-search":
            query = args.query.casefold()
            for item in pages(token, endpoint + "/issues", state=args.state):
                if "pull_request" not in item and any(
                    query in (item.get(field) or "").casefold() for field in ("title", "body")
                ):
                    emit([item["number"], item["state"], item["title"], item["html_url"]])
        else:
            item = api_request("GET", path, token)
            if item.get("number") != number or "pull_request" in item:
                raise IssueError("Expected the requested issue. Pull requests are excluded.")
            if posting:
                state["status"] = "unconfirmed"
                result = api_request("POST", path + "/comments", token, json={"body": body})
                if (result.get("user", {}).get("login", "").casefold() != actor.casefold()
                        or result.get("body") != body or type(result.get("id")) is not int
                        or not result.get("issue_url", "").endswith(path)):
                    raise IssueError("Unconfirmed comment. Check the issue before retrying.")
                details["comment_id"] = result["id"]
                print(f"https://github.com/{repo}/issues/{number}#issuecomment-{result['id']}")
            else:
                emit([number, item["state"], item["title"], item["user"]["login"],
                      [label["name"] for label in item["labels"]], item["body"]])
                for comment in pages(token, path + "/comments"):
                    emit([comment["created_at"], comment["user"]["login"], comment["body"]])
        state["status"] = "success"

    _with_token(args.agent, cmd.replace("-", "."), repo, config, key, details, work,
                scope="pull_requests" if cmd in PULL_SCOPED else "issues",
                access="write" if posting else "read")
    return 0
