# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The owner's sign-in stays in memory, and the page never sees it."""
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from workforce import companion_data
from workforce.owner_session import OwnerSession, waiting_drafts

TOKEN = "ghu_" + "a" * 36
# Stands in for the workforce command. It records what it was given, never the token itself.
FAKE = """
import json, sys, time
from pathlib import Path
hub = Path(__file__).resolve().parent.parent
cmd, mode = sys.argv[1], (hub / "mode").read_text()
if cmd == "owner-sign-in":
    if mode == "off":
        print("[workforce] Posting as the owner is switched off in workforce.json."); raise SystemExit(1)
    print(json.dumps({"user_code": "ABCD-1234", "page": "x"}), flush=True)
    while not (hub / "approved").exists(): time.sleep(.02)
    print(json.dumps({"token": "TOKEN", "expires_in": 28800, "login": "owner"}), flush=True)
else:
    ok = sys.stdin.readline().strip() == "TOKEN"
    with (hub / "calls").open("a") as f: f.write(json.dumps([*sys.argv[1:], ok]) + "\\n")
    if cmd == "owner-post":
        if mode == "declined":
            print("[workforce] Windows Hello verification unavailable or declined. No change."); raise SystemExit(1)
        print("[OK] checks"); print(json.dumps({"url": "https://github.com/o/r/issues/1#c"}))
""".replace("TOKEN", TOKEN)


class OwnerSessionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.hub = Path(folder.name)
        (self.hub / "tools").mkdir()
        (self.hub / "tools" / "workforce.py").write_text(FAKE.replace("\\\\n", "\\n"), encoding="utf-8")
        self.mode("ok")
        self.owner = OwnerSession(lambda *args: [sys.executable, str(self.hub / "tools" / "workforce.py"), *args])

    def mode(self, value):
        (self.hub / "mode").write_text(value)

    def wait(self, check):
        end = time.time() + 10
        while time.time() < end:
            if check():
                return
            time.sleep(.02)
        self.fail(f"Timed out in state {self.owner.status('game')}")

    def calls(self):
        path = self.hub / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def sign_in(self):
        self.owner.sign_in("game")
        self.wait(lambda: self.owner.status("game")["code"] == "ABCD-1234")
        (self.hub / "approved").touch()
        self.wait(lambda: self.owner.status("game")["state"] == "signed_in")

    def test_sign_in_post_and_sign_out(self):
        self.assertEqual(self.owner.post("game", "d" * 64), (None, "Sign in to GitHub first."))
        self.sign_in()
        self.assertNotIn(TOKEN, json.dumps(self.owner.status("game")))
        self.assertEqual(self.owner.post("game", "d" * 64), ("https://github.com/o/r/issues/1#c", None))
        self.assertIsNone(self.owner.sign_out())
        self.assertEqual(self.owner.status("game")["state"], "signed_out")
        self.assertEqual(self.calls(), [["owner-post", "game", "d" * 64, True]])  # signing out runs nothing
        self.assertIsNone(self.owner._token)
        for path in self.hub.rglob("*"):
            if path.is_file() and path.name != "workforce.py":
                self.assertNotIn(TOKEN, path.read_text())

    def test_declined_hello_is_reported(self):
        self.sign_in()
        self.mode("declined")
        self.assertEqual(self.owner.post("game", "d" * 64),
                         (None, "Windows Hello verification unavailable or declined. No change."))

    def test_sign_in_is_for_one_project_and_expires(self):
        self.sign_in()
        self.assertEqual(self.owner.status("other")["state"], "signed_out")
        self.owner._expires = time.time() - 1
        self.assertEqual(self.owner.status("game")["state"], "signed_out")
        self.assertIsNone(self.owner._token)

    def test_approving_after_cancel_does_not_sign_in(self):
        class Unkillable:
            """Worst case: the sign-in process outlives the cancel."""
            def kill(self):
                pass
        self.owner.sign_in("game")
        self.wait(lambda: self.owner.status("game")["code"])
        self.owner._process = Unkillable()
        self.owner.sign_out()
        (self.hub / "approved").touch()
        self.wait(lambda: not any(t.name.startswith("Thread") and "_sign_in" in t.name for t in threading.enumerate()))
        self.assertEqual(self.calls(), [])
        self.assertIsNone(self.owner._token)
        self.assertEqual(self.owner.status("game")["state"], "signed_out")

    def test_switched_off_reason_is_shown(self):
        self.mode("off")
        self.owner.sign_in("game")
        self.wait(lambda: self.owner.status("game")["error"])
        self.assertEqual(self.owner.status("game")["error"], "Posting as the owner is switched off in workforce.json.")

    def test_only_waiting_drafts_are_shown(self):
        self.assertEqual(waiting_drafts(self.hub, "game"), [])
        (self.hub / "logs").mkdir()
        db = sqlite3.connect(self.hub / "logs" / "workforce-state.sqlite3")
        db.execute("CREATE TABLE owner_drafts (digest TEXT, project TEXT, state TEXT, created INTEGER, data TEXT)")
        draft = {"digest": "ab" * 32, "repository": "o/r", "agent": "basil", "kind": "pr-comment", "number": 7,
                 "title": None, "body": "<b>hi</b>"}
        now = int(time.time())
        db.executemany("INSERT INTO owner_drafts VALUES (?,?,?,?,?)", [
            ("1", "game", "waiting", now, json.dumps(draft)), ("2", "game", "posted", now, json.dumps(draft)),
            ("3", "game", "waiting", now - 8 * 86400, json.dumps(draft)), ("4", "other", "waiting", now, json.dumps(draft))])
        db.commit()
        db.close()
        found = waiting_drafts(self.hub, "game")
        self.assertEqual(len(found), 1)
        item = companion_data.draft_item(found[0], "o/r", {"basil": "Basil"})
        self.assertEqual((item["title"], item["detail"], item["code"], item["body"], item["url"]),
                         ("Basil wants to post as you", "Comment on PR #7", "ABABAB", "<b>hi</b>",
                          "https://github.com/o/r/pull/7"))


if __name__ == "__main__":
    unittest.main()
