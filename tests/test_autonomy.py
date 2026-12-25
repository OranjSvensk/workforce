# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""All fixtures are local and every GitHub mutation is simulated."""
import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from workforce import autonomy as a
from workforce import operations as op
from workforce import team
from workforce.issue import IssueError
from workforce.session import SessionError

SHA = "a"*40
REPO = "org/game"
ACTOR = "ada[bot]"


class Cases(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        for k in ("DB","STOP","AUDIT_FILE"):
            self.enterContext(patch.object(a,k,self.root/k))
        for module in (a,team):
            self.enterContext(patch.object(module,"registered",return_value=({},{"repository":REPO})))
            self.enterContext(patch.object(module,"audit"))
        self.enterContext(redirect_stdout(io.StringIO()))
        parser = argparse.ArgumentParser()
        commands = parser.add_subparsers(dest="command")
        for module in (op,a,team):
            module.register(commands)
        self.parse = lambda cmd,*args: parser.parse_args([cmd,"ada","orchard",*args])
        self.item = dict(number=1,head=dict(sha=SHA,repo=dict(full_name=REPO),ref="agent/test"),
                         base=dict(repo=dict(full_name=REPO)),node_id="test",draft=True,
                         state="open",merged=False,user=dict(login=ACTOR))
        self.check = dict(status="completed",conclusion="success",name="checks",app=dict(slug="github-actions"))
        self.status = dict(total_count=0,sha=SHA)
        self.enterContext(patch.object(op,"_target",return_value=({"github_handle":ACTOR},{},None,REPO)))
        self.api = self.enterContext(patch.object(op,"api_request"))
        self.token = self.enterContext(patch.object(op,"_with_token"))
        self.token.side_effect = lambda *args,**kwargs: args[6]("test","/repos/"+REPO,{})

    def test_pinned(self):
        args=self.parse("pr-ready","1","--sha",SHA)
        op.pinned(self.item,args,REPO)
        for bad in (dict(number=2),dict(merged=True),dict(state="closed"),
                    dict(head=dict(sha=SHA,repo=None)),dict(head=dict(sha="x"))):
            with self.assertRaises(IssueError):
                op.pinned({**self.item,**bad},args,REPO)

    def test_green(self):
        op.green([self.check],self.status,["checks"])
        for bad in ([],[dict(self.check,conclusion="skipped")],[dict(self.check,status="queued")],
                    [dict(self.check,app={})],[dict(self.check,name="unrelated")],
                    [self.check,dict(self.check,conclusion="failure")]):
            with self.assertRaises(IssueError):
                op.green(bad,self.status,["checks"])
        with self.assertRaises(IssueError):
            op.green([self.check],dict(total_count=1,state="pending"),["checks"])

    def test_preview(self):
        op.run(self.parse("pr-ready","1","--sha",SHA))
        self.token.assert_not_called()

    def test_ready(self):
        self.api.side_effect=[self.item,dict(total_count=1,check_runs=[self.check]),self.status,self.item,
            {"data":{"markPullRequestReadyForReview":{"pullRequest":dict(id="test",headRefOid=SHA,isDraft=False)}}}]
        op.run(self.parse("pr-ready","1","--sha",SHA,"--execute"))
        self.assertEqual(self.api.call_args.args[:2],("POST","/graphql"))
        self.assertEqual(self.token.call_args.kwargs["extra"],
                         {"checks":"read","statuses":"read","contents":"write"})

    def test_draft_transition_scopes_for_each_agent(self):
        for agent in ("ada", "basil", "clover"):
            for cmd, flag, extra in (
                ("pr-ready", "--execute", {"checks":"read", "statuses":"read", "contents":"write"}),
                ("pr-draft", "--execute", {"contents":"write"}),
                ("pr-ready", "--check-only", {"checks":"read", "statuses":"read"}),
                ("ci-inspect", None, {"checks":"read", "statuses":"read"}),
                ("pr-edit", "--execute", {}),
            ):
                with self.subTest(agent=agent, cmd=cmd, flag=flag):
                    args = self.parse(cmd, "1", "--sha", SHA, *([flag] if flag else []))
                    args.agent = agent
                    if cmd == "pr-edit":
                        args.title = "Updated title"
                    self.token.side_effect = None
                    op.run(args)
                    call = self.token.call_args
                    self.assertEqual(call.args[0], agent)
                    self.assertEqual(call.kwargs["scope"], "pull_requests")
                    self.assertEqual(call.kwargs["access"], "write" if flag=="--execute" else "read")
                    self.assertEqual(call.kwargs["extra"], extra)

    def test_already_ready_does_not_mutate(self):
        self.api.return_value = dict(self.item, draft=False)
        op.run(self.parse("pr-ready","1","--sha",SHA,"--execute"))
        self.api.assert_called_once_with("GET","/repos/org/game/pulls/1","test")

    def test_restore_draft(self):
        item = dict(self.item, draft=False)
        self.api.side_effect = [item, item, {"data":{"convertPullRequestToDraft":{
            "pullRequest":dict(id="test",headRefOid=SHA,isDraft=True)}}}]
        op.run(self.parse("pr-draft","1","--sha",SHA,"--execute"))
        self.assertIn("convertPullRequestToDraft", self.api.call_args.kwargs["json"]["query"])

    def test_check_only(self):
        self.api.side_effect=[self.item,dict(total_count=1,check_runs=[self.check]),self.status]
        op.run(self.parse("pr-ready","1","--sha",SHA,"--check-only"))
        self.assertEqual(self.token.call_args.kwargs["access"],"read")
        self.assertTrue(all(c.args[0]=="GET" for c in self.api.call_args_list))

    def test_head_changed(self):
        self.api.side_effect=[self.item,dict(total_count=1,check_runs=[self.check]),self.status,
                              dict(self.item,head=dict(sha="b"*40))]
        with self.assertRaises(IssueError):
            op.run(self.parse("pr-ready","1","--sha",SHA,"--execute"))
        self.assertTrue(all(c.args[0]=="GET" for c in self.api.call_args_list))

    def test_other_author(self):
        self.api.return_value=dict(self.item,user=dict(login="someone"))
        for cmd in ("pr-ready","pr-draft","pr-close"):
            with self.assertRaises((IssueError,SessionError)):
                op.run(self.parse(cmd,"1","--sha",SHA,"--execute"))
        self.assertTrue(all(c.args[0]=="GET" for c in self.api.call_args_list))

    def test_self_review(self):
        self.api.return_value=self.item
        with self.assertRaises(IssueError):
            op.run(self.parse("review-submit","1","--sha",SHA,"--body","review","--execute"))

    def test_retry(self):
        with patch.object(a, "ci_retry_limit", return_value=2):
            self.assertEqual(a.reserve_retry(REPO, 1), 1)
            self.assertEqual(a.reserve_retry(REPO, 1), 2)
            with self.assertRaises(SessionError):
                a.reserve_retry(REPO, 1)

    def test_pause(self):
        a.STOP.touch()
        with self.assertRaises(SessionError):
            a.reserve_retry(REPO,2)
        with patch("workforce.owner_consent.verify",return_value=False),self.assertRaises(SessionError):
            a.run(argparse.Namespace(command="resume"))
        self.assertTrue(a.STOP.exists())

    def test_grant(self):
        args = self.parse("authorize","--task","t","--allow","pr-ready","--target","1:"+SHA)
        with patch("workforce.owner_consent.verify",return_value=False),self.assertRaises(SessionError):
            a.run(args)
        with self.assertRaises(SessionError):
            a.check_grant(args,args.allow,args.target)
        with patch("workforce.owner_consent.verify",return_value=True):
            a.run(args)
        a.check_grant(args,args.allow,args.target)
        for key,value in (("agent","basil"),("task","s"),("project","other")):
            with patch.object(args,key,value),self.assertRaises(SessionError):
                a.check_grant(args,args.allow,args.target)
        with self.assertRaises(SessionError):
            a.check_grant(args,"pr-close",args.target)
        with self.assertRaises(SessionError):
            a.check_grant(args,args.allow,"2:"+SHA)
        with patch("workforce.autonomy.time.time",return_value=10**11),self.assertRaises(SessionError):
            a.check_grant(args,args.allow,args.target)
        a.run(self.parse("revoke","--task","t"))
        with self.assertRaises(SessionError):
            a.check_grant(args,args.allow,args.target)

    def test_overlap(self):
        team.run(self.parse("task-claim","a","--area","src/UI"))
        with self.assertRaises(SessionError):
            team.run(self.parse("task-claim","b","--area","SRC/ui/file"))
        team.check_push("orchard","ada",["src/ui"])
        team.check_push("orchard","basil",["src/uib"])
        with self.assertRaises(SessionError):
            team.check_push("orchard","basil",["src/ui"])

    def test_transfer(self):
        team.run(self.parse("task-claim","a","--area","x"))
        team.run(self.parse("review-request","a","--to","basil","--note","Check"))
        args = self.parse("review-result","a","--result","passed","--note","tested")
        with self.assertRaises(SessionError):
            team.run(args)
        args.agent="basil"
        team.run(args)
        team.run(self.parse("handoff","a","--to","clover","--note","finish"))
        with self.assertRaises(SessionError):
            team.run(self.parse("task-status","a","--state","done"))
        with a.transaction() as db:
            self.assertEqual(team.rows(db,"orchard")["a"]["owner"],"clover")

    def test_branch(self):
        plan=argparse.Namespace(repository=REPO,branch="agent/a",head=SHA,workspace=self.root)
        with patch("workforce.autonomy.git",return_value="a\na"),patch("workforce.autonomy.api_request") as api:
            api.return_value=[]
            self.assertIsNone(a.own_branch(plan,"ada",{"git_email":"a"},"token"))
            api.return_value=[dict(ref="refs/heads/agent/a",object=dict(sha=SHA))]
            with self.assertRaises(SessionError):
                a.own_branch(plan,"ada",{"git_email":"a"},"token")
            a.AUDIT_FILE.write_text(json.dumps(dict(operation="git.push",repository=REPO,
                branch=plan.branch,commit=SHA,agent="ada",status="success")))
            self.assertEqual(a.own_branch(plan,"ada",{"git_email":"a"},"token"),SHA)
            with self.assertRaises(SessionError):
                a.own_branch(plan,"basil",{"git_email":"a"},"token")

    def test_role_limits(self):
        rules = {"autonomous_agents": ["ada", "basil"], "custom_operations": ["deploy-preview", "Bad Name"],
                 "delegated_eligibility": {"deploy-preview": ["ada"]}}
        with patch.object(a, "policy", return_value=rules):
            self.assertTrue(a.eligible("ada","deploy-preview"))
            self.assertTrue(a.eligible("basil","pr-close"))
            for agent, action in (("basil","deploy-preview"),("clover","pr-close"),("ada","merge"),("ada","Bad Name")):
                self.assertFalse(a.eligible(agent,action))

    def test_capabilities_describe_peer_readiness(self):
        for allowed in (True, False):
            with patch.object(a, "peer_ready", return_value=allowed), redirect_stdout(io.StringIO()) as out, \
                    patch.object(a, "registered", return_value=({"github_handle": ACTOR}, {"repository": REPO})):
                a.run(self.parse("capabilities"))
            grants = next(line for line in out.getvalue().splitlines() if line.startswith("Owner grant"))
            self.assertEqual("pr-ready" in grants, not allowed)

    def test_branch_prefix_is_one_folder(self):
        for value, ok in (("agent/", True), ("bots/", True), ("", False), ("a/b/", False), ("../", False)):
            with patch.object(a, "policy", return_value={"branch_prefix": value}):
                if ok:
                    self.assertEqual(a.branch_prefix(), value)
                else:
                    with self.assertRaises(SessionError):
                        a.branch_prefix()

    def test_missing_actions(self):
        with patch("workforce.auth.generate_jwt",return_value="fake"), patch("workforce.auth.verify_installation",return_value={"permissions":{"actions":"read"}}):
            with self.assertRaisesRegex(IssueError,"Actions read/write"):
                op.run(self.parse("ci-rerun","1","--sha",SHA,"--run","9","--execute"))
        self.token.assert_not_called()

    def test_rerun_exact_run(self):
        args = self.parse("ci-rerun","1","--sha",SHA,"--run","9","--execute")
        run = dict(head_sha=SHA, head_branch="agent/test",event="pull_request",
                   head_repository=dict(full_name=REPO),pull_requests=[dict(number=1)],
                   status="completed",conclusion="failure",run_attempt=1)
        with patch.object(a, "ci_retry_limit", return_value=1):
            self.api.side_effect=[run,self.item,{},dict(run,run_attempt=2)]
            op.ci(args,"mock","/repos/"+REPO,self.item,{}, {})
            self.assertEqual(self.api.call_args.args[:2],("POST","/repos/org/game/actions/runs/9/rerun-failed-jobs"))
            with self.assertRaises(IssueError):
                op.ci(args,"mock","/repos/"+REPO,self.item,{}, {})

    def test_own_draft_close_and_wildcard_grant(self):
        self.api.side_effect = [self.item, dict(self.item, state="closed")]
        op.run(self.parse("pr-close", "1", "--sha", SHA, "--execute"))
        self.assertEqual(self.api.call_args.kwargs["json"], {"state": "closed"})

        grant = self.parse("authorize", "--task", "w", "--allow", "pr-ready", "--target", "1:*", "--hours", "72")
        with patch("workforce.owner_consent.verify", return_value=True):
            a.run(grant)
        a.check_grant(grant, "pr-ready", "1:" + SHA)
        with self.assertRaises(SessionError):
            a.check_grant(grant, "pr-ready", "2:" + SHA)

    def test_branch_cleanup_own_only(self):
        args = self.parse("branch-cleanup", "agent/test", "--sha", SHA, "--execute")
        with patch.object(a, "last_push", return_value={"agent": "basil", "commit": SHA}):
            with self.assertRaises(IssueError):
                op.run(args)
        self.api.side_effect = [dict(ref="refs/heads/agent/test", object=dict(sha=SHA)), {}]
        with patch.object(a, "last_push", return_value={"agent": "ada", "commit": SHA}):
            op.run(args)
        self.assertEqual(self.api.call_args.args[:2], ("DELETE", "/repos/org/game/git/refs/heads/agent/test"))

    def test_draft_pr_fast_forward_guards(self):
        old_sha = "b" * 40
        new_sha = "c" * 40
        plan = argparse.Namespace(repository=REPO, branch="feature/shared", head=new_sha,
                                  default="master", workspace=self.root)
        draft_pr = dict(number=42, state="open", merged=False, draft=True,
                        head=dict(ref="feature/shared", sha=old_sha, repo=dict(full_name=REPO)),
                        base=dict(repo=dict(full_name=REPO)))

        def fake_git(_ws, *cmd):
            if cmd[0] == "show":
                return "a\na"
            if cmd[0] == "merge-base":
                return old_sha
            raise AssertionError(f"Unexpected git call: {cmd}")

        with patch.object(a, "allow_draft_pr_fast_forward", return_value=True), \
             patch("workforce.autonomy.git", side_effect=fake_git), \
             patch("workforce.autonomy.api_request") as api:
            # Without --draft-pr, non-agent/ branches are still refused.
            with self.assertRaises(SessionError):
                a.own_branch(plan, "clover", {"git_email": "a"}, "token")

            # Ada, Basil, and Clover can all fast-forward an existing open same-repo draft PR.
            for agent in ("ada", "basil", "clover"):
                api.side_effect = [
                    [dict(ref="refs/heads/feature/shared", object=dict(sha=old_sha))],
                    draft_pr,
                ]
                self.assertEqual(
                    a.own_branch(plan, agent, {"git_email": "a"}, "token", draft_pr=42),
                    old_sha,
                )

            # Default/main/master branches are always blocked even with --draft-pr.
            for bad_branch in ("master", "main", "HEAD"):
                bad_plan = argparse.Namespace(**{**vars(plan), "branch": bad_branch})
                with self.assertRaises(SessionError):
                    a.own_branch(bad_plan, "clover", {"git_email": "a"}, "token", draft_pr=42)

            # Missing remote branch is refused.
            api.side_effect = [[]]
            with self.assertRaises(SessionError):
                a.own_branch(plan, "clover", {"git_email": "a"}, "token", draft_pr=42)

            # Non-draft, closed, merged, fork, wrong ref, and stale SHA are all refused.
            bad_prs = (
                dict(draft_pr, draft=False),
                dict(draft_pr, state="closed"),
                dict(draft_pr, merged=True),
                dict(draft_pr, head=dict(draft_pr["head"], repo=dict(full_name="fork/game"))),
                dict(draft_pr, head=dict(draft_pr["head"], ref="other/branch")),
                dict(draft_pr, head=dict(draft_pr["head"], sha="d" * 40)),
            )
            for bad_pr in bad_prs:
                api.side_effect = [
                    [dict(ref="refs/heads/feature/shared", object=dict(sha=old_sha))],
                    bad_pr,
                ]
                with self.assertRaises(SessionError):
                    a.own_branch(plan, "clover", {"git_email": "a"}, "token", draft_pr=42)

        # Non-fast-forward (diverged history) is refused.
        def diverged_git(_ws, *cmd):
            return "a\na" if cmd[0] == "show" else "e" * 40

        with patch.object(a, "allow_draft_pr_fast_forward", return_value=True), \
             patch("workforce.autonomy.git", side_effect=diverged_git), \
             patch("workforce.autonomy.api_request", side_effect=[
                 [dict(ref="refs/heads/feature/shared", object=dict(sha=old_sha))],
                 draft_pr,
             ]):
            with self.assertRaisesRegex(SessionError, "not a fast-forward"):
                a.own_branch(plan, "basil", {"git_email": "a"}, "token", draft_pr=42)

        # Disabled policy flag blocks --draft-pr.
        with patch.object(a, "allow_draft_pr_fast_forward", return_value=False), \
             patch("workforce.autonomy.git", side_effect=fake_git):
            with self.assertRaises(SessionError):
                a.own_branch(plan, "ada", {"git_email": "a"}, "token", draft_pr=42)

        # Missing remote commit object locally asks the agent to fetch first.
        def missing_git(_ws, *cmd):
            if cmd[0] == "show":
                return "a\na"
            raise SessionError("Git could not complete merge-base in the registered worktree.")

        with patch.object(a, "allow_draft_pr_fast_forward", return_value=True), \
             patch("workforce.autonomy.git", side_effect=missing_git), \
             patch("workforce.autonomy.api_request", side_effect=[
                 [dict(ref="refs/heads/feature/shared", object=dict(sha=old_sha))],
                 draft_pr,
             ]):
            with self.assertRaisesRegex(SessionError, "Fetch PR #42"):
                a.own_branch(plan, "clover", {"git_email": "a"}, "token", draft_pr=42)

    def test_draft_pr_push_rechecks_and_scopes_token(self):
        from workforce import push as p
        old_sha = "b" * 40
        new_sha = "c" * 40
        plan = p.PushPlan(self.root, REPO, "master", "feature/shared", new_sha, self.root)
        draft_pr = dict(number=42, state="open", merged=False, draft=True,
                        head=dict(ref="feature/shared", sha=old_sha, repo=dict(full_name=REPO)),
                        base=dict(repo=dict(full_name=REPO)))
        live_repo = dict(full_name=REPO, default_branch="master")

        with patch.object(a, "allow_draft_pr_fast_forward", return_value=True), \
             patch.object(p, "assignment", return_value=({"github_handle": ACTOR}, {"repository": REPO})), \
             patch.object(p, "verified_app_config", return_value=({"git_email": "a"}, self.root / "k")), \
             patch.object(p, "prepare_push", return_value=plan), \
             patch.object(p, "push_policy", return_value=False), \
             patch.object(p, "run_pre_push"), \
             patch.object(p, "touches_workflows", return_value=False), \
             patch.object(p, "create_token", return_value="tok") as make_token, \
             patch.object(p, "send_commit") as send_commit, \
             patch.object(p, "audit") as mock_audit, \
             patch.object(p, "git", return_value="docs/a.md\0"), \
             patch("workforce.team.check_push"), \
             patch.object(a, "git", side_effect=lambda _ws, *cmd: "a\na" if cmd[0] == "show" else old_sha), \
             patch.object(p, "api_request", side_effect=[live_repo, None]) as p_api, \
             patch.object(a, "api_request", side_effect=[
                 # own_branch check
                 [dict(ref="refs/heads/feature/shared", object=dict(sha=old_sha))],
                 draft_pr,
                 # re-check immediately before send_commit: flipped to ready!
                 [dict(ref="refs/heads/feature/shared", object=dict(sha=old_sha))],
                 dict(draft_pr, draft=False),
             ]):
            with self.assertRaisesRegex(SessionError, "not an open draft"):
                p.push_branch("ada", "orchard", execute=True, draft_pr=42)
            self.assertEqual(make_token.call_args.args[3]["pull_requests"], "read")
            send_commit.assert_not_called()
            p_api.assert_any_call("DELETE", "/installation/token", "tok")
            self.assertEqual(mock_audit.call_args.kwargs.get("draft_pr"), 42)
            self.assertEqual(mock_audit.call_args.kwargs.get("previous_commit"), old_sha)
            self.assertTrue(mock_audit.call_args.kwargs.get("draft_pr_ff"))
