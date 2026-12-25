# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Posting as Owner, with GitHub and Windows Hello simulated. Nothing leaves this PC."""
import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from workforce import autonomy
from workforce import owner_post as o
from workforce.session import SessionError

TOKEN = "ghu_" + "a" * 36
CONFIG = dict(repository="org/game", login="Owner", repository_id=5, app_client_id="Iv23example",
              blocked_categories=["Agent Votes"], enabled=True)
USER = {"type": "User", "login": "Owner"}
REPO = {"id": 5, "full_name": "org/game"}


class Hello(io.StringIO):
    def isatty(self):
        return False


class OwnerPostTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        for name in ("DB", "STOP"):
            self.enterContext(patch.object(autonomy, name, self.root / name))
        self.enterContext(patch.object(autonomy, "registered"))
        self.enterContext(patch.object(o, "settings", return_value=CONFIG))
        self.hello = self.enterContext(patch.object(autonomy, "owner"))
        self.audit = self.enterContext(patch.object(o, "audit"))
        self.api = self.enterContext(patch.object(o, "api_request", side_effect=self.github))
        self.enterContext(patch("sys.stdin", Hello(TOKEN + "\n")))
        self.item = {"number": 7, "state": "open", "pull_request": {}}
        self.sent = []
        parser = argparse.ArgumentParser()
        o.register(parser.add_subparsers(dest="command"))
        self.parse = parser.parse_args

    def github(self, method, path, token, json=None):
        self.assertEqual(token, TOKEN)
        if method == "POST":
            self.sent.append((path, json))
            return {"user": {"login": "Owner"}, "body": json["body"], "html_url": "https://github.com/org/game/pull/7#c1"}
        return {"/user": USER, "/repos/org/game": REPO}.get(path, self.item)

    def draft(self, body="Looks good to me.", *extra, execute=True):
        path = self.root / "body.md"
        path.write_text(body, encoding="utf-8")
        args = extra or ("--kind", "pr-comment", "--number", "7")
        o.run(self.parse(["owner-draft", "basil", "game", *args, "--body-file", str(path), *(["--execute"] if execute else [])]))
        with autonomy.transaction() as db:
            o.table(db)
            row = db.execute("SELECT digest FROM owner_drafts ORDER BY rowid DESC").fetchone()
        return row and row[0]

    def post(self, digest):
        with patch("sys.stdin", Hello(TOKEN + "\n")):
            return o.run(self.parse(["owner-post", "game", digest]))

    def state(self, digest):
        with autonomy.transaction() as db:
            return db.execute("SELECT state FROM owner_drafts WHERE digest=?", (digest,)).fetchone()[0]

    def test_approved_post_goes_out_once_with_the_exact_text(self):
        digest = self.draft()
        self.post(digest)
        self.assertEqual(self.sent, [("/repos/org/game/issues/7/comments", {"body": "Looks good to me."})])
        self.assertIn(f"PR #7, code {digest[:6].upper()}", self.hello.call_args.args[0])
        last = self.audit.call_args
        self.assertEqual((last.args[0], last.args[1], last.args[3]), ("basil", "owner.post", "success"))
        self.assertEqual((last.kwargs["posted_as"], last.kwargs["approval"]), ("Owner", "windows-hello"))
        self.assertNotIn(TOKEN, str(self.audit.mock_calls) + self.out.getvalue())
        with self.assertRaisesRegex(SessionError, "already posted"):
            self.post(digest)
        with self.assertRaisesRegex(SessionError, "already posted"):
            self.draft()
        self.assertEqual(len(self.sent), 1)

    def test_preview_saves_nothing(self):
        self.assertIsNone(self.draft(execute=False))

    def test_declined_hello_sends_nothing_and_can_be_retried(self):
        digest = self.draft()
        self.hello.side_effect = SessionError("Windows Hello verification unavailable or declined. No change.")
        with self.assertRaises(SessionError):
            self.post(digest)
        self.assertEqual((self.sent, self.state(digest)), ([], "waiting"))

    def test_swapped_text_is_refused(self):
        digest = self.draft()
        with autonomy.transaction() as db:
            data = json.loads(db.execute("SELECT data FROM owner_drafts").fetchone()[0])
            db.execute("UPDATE owner_drafts SET data=?", (json.dumps({**data, "body": "Something else"}),))
        with self.assertRaisesRegex(SessionError, "changed"):
            self.post(digest)
        self.hello.assert_not_called()
        self.assertEqual(self.sent, [])

    def test_wrong_account_or_repository_never_reaches_hello(self):
        digest = self.draft()
        for user, repo in (({"type": "User", "login": "Mallory"}, REPO), ({"type": "Bot", "login": "Owner"}, REPO),
                           (USER, {"id": 6, "full_name": "org/game"})):
            with patch.dict(USER, user, clear=True), patch.dict(REPO, repo, clear=True), self.assertRaises(SessionError):
                self.post(digest)
        self.hello.assert_not_called()

    def test_pause_blocks_even_after_hello(self):
        digest = self.draft()
        self.hello.side_effect = lambda _: autonomy.STOP.touch()
        with self.assertRaisesRegex(SessionError, "paused"):
            self.post(digest)
        self.assertEqual((self.sent, self.state(digest)), ([], "waiting"))

    def test_target_must_be_open_and_the_right_kind(self):
        digest = self.draft()
        for change in ({"state": "closed"}, {"locked": True}, {"number": 8}):
            with patch.dict(self.item, change), self.assertRaises(SessionError):
                self.post(digest)
        self.item.pop("pull_request")
        with self.assertRaisesRegex(SessionError, "kind"):
            self.post(digest)
        self.assertEqual(self.sent, [])

    def test_uncertain_post_is_never_retried(self):
        digest = self.draft()
        real = self.github

        def lost(method, path, token, json=None):
            if method == "POST":
                raise RuntimeError("GitHub API error 502: POST /repos/org/game/issues/7/comments")
            return real(method, path, token, json)
        self.api.side_effect = lost
        with self.assertRaisesRegex(SessionError, "didn't confirm"):
            self.post(digest)
        self.assertEqual((self.state(digest), self.audit.call_args.args[3]), ("unconfirmed", "unconfirmed"))
        with self.assertRaisesRegex(SessionError, "already unconfirmed"):
            self.post(digest)

    def test_drafts_with_risky_text_are_refused(self):
        for body in ("", "x" * 10001, "safe\u202etxt", "hi\u200bthere", "Thanks!\n\nPosted by Basil",
                     "Done.\n\nCo-Authored-By: A <a@b.c>", "See C:\\Users\\Example\\notes.md",
                     "token: ghp_" + "a" * 30):
            with self.assertRaises(Exception, msg=body[:30]):
                self.draft(body)
        self.assertEqual(self.draft("Unicode is fine: caf\u00e9 \U0001F44D"), self.draft_digest())

    def draft_digest(self):
        with autonomy.transaction() as db:
            return db.execute("SELECT digest FROM owner_drafts").fetchone()[0]

    def test_discussion_votes_are_blocked(self):
        digest = self.draft("My view.", "--kind", "discussion-comment", "--number", "9")
        for category, closed, ok in (("Agent Votes", False, False), ("Agent Lounge", True, False), ("Agent Lounge", False, True)):
            item = {"id": "D_1", "number": 9, "locked": False, "closed": closed, "category": {"name": category}}

            def graph(token, query, **kw):
                if query.startswith("mutation"):
                    self.sent.append(kw["i"])
                    return {"addDiscussionComment": {"comment": {"url": "https://github.com/org/game/discussions/9#c",
                                                                "body": kw["i"]["body"], "author": {"login": "Owner"}}}}
                return {"repository": {"discussion": item}}
            with patch.object(o, "graphql", side_effect=graph):
                if ok:
                    self.post(digest)
                else:
                    with self.assertRaises(SessionError):
                        self.post(digest)
        self.assertEqual(self.sent, [{"discussionId": "D_1", "body": "My view."}])

    def test_decline_and_waiting_limit(self):
        digest = self.draft()
        o.run(self.parse(["owner-decline", "game", digest]))
        with self.assertRaisesRegex(SessionError, "already declined"):
            self.post(digest)
        for n in range(o.MAX_WAITING):
            self.draft(f"Number {n}")
        with self.assertRaisesRegex(SessionError, "Too many"):
            self.draft("One more")

    def sign_in(self, *answers):
        start = {"verification_uri": o.DEVICE_PAGE, "user_code": "ABCD-1234", "device_code": "x", "interval": 5, "expires_in": 900}
        with patch.object(o, "web", side_effect=[start, *answers]) as web, patch.object(o.time, "sleep"):
            self.web = web
            o.run(self.parse(["owner-sign-in", "game"]))

    def test_sign_in_is_limited_to_one_repository(self):
        self.sign_in({"error": "authorization_pending"}, {"error": "slow_down"}, {"access_token": TOKEN, "expires_in": 28800})
        self.assertEqual(self.web.call_args.kwargs["repository_id"], 5)
        self.assertEqual(json.loads(self.out.getvalue().splitlines()[-1])["login"], "Owner")
        self.assertNotIn(TOKEN, str(self.audit.mock_calls))

    def test_bad_sign_ins_are_refused_and_never_reported_as_leaks(self):
        with self.assertRaisesRegex(SessionError, "expiring"):
            self.sign_in({"access_token": TOKEN})
        with patch.dict(USER, login="Mallory"), self.assertRaisesRegex(SessionError, "isn't Owner"):
            self.sign_in({"access_token": TOKEN, "expires_in": 28800})
        with self.assertRaisesRegex(SessionError, "cancelled"):
            self.sign_in({"error": "access_denied"})
        self.assertNotIn(TOKEN, self.out.getvalue())
        self.assertTrue(all(call.args[0].startswith("https://github.com/login/") for call in self.web.call_args_list))
        self.assertEqual({call.args[0] for call in self.api.call_args_list}, {"GET"})


class SettingsTests(unittest.TestCase):
    def test_off_unless_everything_is_set(self):
        good = {"policy": {"allow_owner_posts": True}, "owner": {"github_username": "Owner"},
                "projects": {"game": {"repository": "org/game", "owner_posts": CONFIG}}}
        with patch.object(o, "select_project", side_effect=lambda name: (name, good)):
            self.assertEqual(o.settings("game")["login"], "Owner")
            with patch.dict(good, policy={}), self.assertRaisesRegex(SessionError, "switched off"):
                o.settings("game")
            for key in ("enabled", "app_client_id", "repository_id", "blocked_categories"):
                broken = {k: v for k, v in CONFIG.items() if k != key}
                with patch.dict(good["projects"]["game"], owner_posts=broken), self.assertRaises(SessionError):
                    o.settings("game")


if __name__ == "__main__":
    unittest.main()
