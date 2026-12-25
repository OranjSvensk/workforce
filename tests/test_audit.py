# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The audit log must survive crashes and several writers, and say why things failed."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workforce import auth
from workforce import autonomy
from workforce import audit
from workforce import draft_pr
from workforce import fetch
from workforce import issue
from workforce import push
from workforce import session

SRC = Path(audit.__file__).resolve().parents[1]
PUSH = dict(operation="git.push", repository="org/game", status="success", agent="basil")


class AuditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.log = self.root / "audit.jsonl"
        for module, name, value in ((audit, "AUDIT_FILE", self.log), (audit, "LOG_DIR", self.root),
                                    (autonomy, "AUDIT_FILE", self.log)):
            self.enterContext(patch.object(module, name, value))

    def write(self, *lines):
        self.log.write_text("".join(x if isinstance(x, str) else json.dumps(x) + "\n" for x in lines),
                            encoding="utf-8")

    def test_damaged_line_does_not_stop_pushes(self):
        self.write(dict(PUSH, branch="agent/a", commit="1"), '{"operation": "git.pu\n',
                   dict(PUSH, branch="agent/a", commit="2"))
        self.assertEqual(autonomy.last_push("org/game", "agent/a")["commit"], "2")
        self.assertIsNone(autonomy.last_push("org/game", "agent/b"))

    def test_damaged_line_never_allows_a_self_review(self):
        self.write('{"operation": "git.push", "branch": "agent/a", "agent": "mi\n')
        self.assertTrue(autonomy.contributed("org/game", "agent/a", "basil"))
        self.assertFalse(autonomy.contributed("org/game", "agent/b", "basil"))

    def test_write_after_a_crash_starts_a_new_line(self):
        self.write('{"half": ')
        audit.audit("basil", "git.fetch", "org/game", "success")
        entries = [entry for entry, _ in audit.audit_lines(self.log)]
        self.assertIsNone(entries[0])
        self.assertEqual(entries[1]["operation"], "git.fetch")

    def test_many_processes_keep_every_line_whole(self):
        code = ("import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from workforce import audit;"
                "audit.LOG_DIR=Path(sys.argv[2]);audit.AUDIT_FILE=audit.LOG_DIR/'audit.jsonl';"
                "[audit.audit('basil','x','r','success',pad='y'*3000,n=i) for i in range(40)]")
        jobs = [subprocess.Popen([sys.executable, "-B", "-c", code, str(SRC), str(self.root)]) for _ in range(5)]
        self.assertEqual([job.wait(60) for job in jobs], [0] * 5)
        entries = [entry for entry, _ in audit.audit_lines(self.log)]
        self.assertEqual(len(entries), 200)
        self.assertNotIn(None, entries)

    def test_reason_is_safe_and_short(self):
        self.assertEqual(audit.failure_reason(ValueError("private detail")), "ValueError")
        self.assertEqual(audit.failure_reason(RuntimeError("GitHub API error 404: GET /repos/a/b")),
                         "GitHub API error 404: GET /repos/a/b")
        self.assertEqual(audit.failure_reason(push.PushError("The branch\n moved ghp_" + "a" * 30)),
                         "The branch moved [redacted]")
        self.assertEqual(audit.with_reason({"n": 1}), {"n": 1})

    def test_every_writer_can_record_a_reason(self):
        for module in (draft_pr, fetch, issue, push):
            self.assertTrue(callable(module.with_reason), module.__name__)

    def test_failed_operation_logs_its_reason(self):
        with patch.object(issue, "create_token", side_effect=session.SessionError("Workforce paused.")), \
                self.assertRaises(session.SessionError):
            issue._with_token("basil", "issue.read", "org/game", {}, None, {"number": 1}, None)
        last = [entry for entry, _ in audit.audit_lines(self.log)][-1]
        self.assertEqual((last["status"], last["reason"]), ("failed", "Workforce paused."))


class RegistryTests(unittest.TestCase):
    def test_agents_come_from_the_registry(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(auth, "ROOT", Path(folder)):
            self.assertEqual(auth.registered_agents(), {})
            path = Path(folder) / "workforce.json"
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(auth.registered_agents(), {})
            path.write_text(json.dumps({"agents": {"ada": {"name": "Ada Fern"}, "../x": {"name": "Bad"}}}),
                            encoding="utf-8")
            self.assertEqual(list(auth.registered_agents()), ["ada"])
        self.assertEqual(auth.credential_folder({"name": "Ada Fern"}), "ada-fern")
        self.assertEqual(auth.credential_folder({"name": "../../Etc"}), "etc")

    def test_no_list_means_nobody_is_autonomous(self):
        for value in (None, [], "basil", ["stranger"]):
            with patch.object(autonomy, "policy", return_value={"autonomous_agents": value}):
                self.assertEqual(autonomy.autonomous_agents(), ())

    def test_switched_off_project_is_refused(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(session, "ROOT", Path(folder)):
            (Path(folder) / "workforce.json").write_text(json.dumps(
                {"projects": {"old": {"enabled": False}, "game": {}}}), encoding="utf-8")
            self.assertEqual(session.select_project()[0], "game")
            with self.assertRaisesRegex(session.SessionError, "switched off"):
                session.select_project("old")


if __name__ == "__main__":
    unittest.main()
