# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Freeing a branch must never lose work. These tests use real Git folders."""
import argparse
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from workforce import autonomy, backup, presence
from workforce.session import SessionError


class FreeBranchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.main, self.work = Path(folder.name, "main"), Path(folder.name, "ada")
        self.main.mkdir()
        self.git(self.main, "init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("core.autocrlf", "false"), ("commit.gpgsign", "false")):
            self.git(self.main, "config", key, value)
        for name in ("keep.txt", "edit.txt", "gone.txt"):
            (self.main / name).write_text("one\n", newline="\n")
        (self.main / ".gitignore").write_text("ignored.txt\n", newline="\n")
        self.commit(self.main, "first")
        self.git(self.main, "worktree", "add", "-q", "-b", "agent/leaf", str(self.work))
        self.commit(self.work, "unpushed", allow=True)
        (self.main / "later.txt").write_text("from main\n", newline="\n")
        self.commit(self.main, "second")
        self.git(self.main, "update-ref", "refs/remotes/origin/main", "main")
        target = {"repository": "org/game", "default_branch": "main", "workspaces": {"ada": str(self.work)}}
        for name, value in (("DB", Path(folder.name, "db")), ("STOP", Path(folder.name, "stop"))):
            self.enterContext(patch.object(autonomy, name, value))
        self.enterContext(patch.object(autonomy, "registered", return_value=({}, target)))
        self.enterContext(patch.object(presence, "audit"))
        self.worked = self.enterContext(patch.object(presence, "last_work", return_value=None))
        self.tip = self.git(self.work, "rev-parse", "agent/leaf")

    def git(self, where, *args):
        return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, where, text, allow=False):
        self.git(where, "add", "-A")
        self.git(where, "commit", "-q", "-m", text, *(["--allow-empty"] if allow else []))

    def run_(self, command, execute=True):
        with redirect_stdout(io.StringIO()) as out:
            presence.run(argparse.Namespace(command=command, agent="ada", project="game", execute=execute, note="Out of usage"))
        return out.getvalue()

    def files(self):
        return {p.name: p.read_text() for p in self.work.iterdir() if p.is_file() and p.name != ".git"}

    def make_mess(self):
        (self.work / "edit.txt").write_text("changed\n", newline="\n")
        (self.work / "gone.txt").unlink()
        (self.work / "new draft é.txt").write_text("draft\n", newline="\n")
        (self.work / "staged.txt").write_text("staged\n", newline="\n")
        self.git(self.work, "add", "staged.txt")
        (self.work / "ignored.txt").write_text("mine\n", newline="\n")
        return self.files()

    def branch(self):
        return self.git(self.work, "rev-parse", "--abbrev-ref", "HEAD")

    def test_round_trip_keeps_every_file_and_commit(self):
        before = self.make_mess()
        self.assertIn("Preview only", self.run_("free-branch", execute=False))
        self.assertEqual((self.files(), self.branch()), (before, "agent/leaf"))
        out = self.run_("free-branch")
        self.assertEqual(self.branch(), "HEAD")
        self.assertIn("later.txt", self.files())
        self.assertEqual(self.files()["edit.txt"], "one\n")
        saved = presence.load("game", "ada")["saved"]
        self.assertIn(saved, out)
        self.assertEqual(self.git(self.work, "show", f"{saved}:new draft é.txt"), "draft")
        self.assertEqual(self.git(self.work, "rev-parse", "agent/leaf"), self.tip)
        # Another folder can use the branch now, then hand it back.
        self.git(self.main, "switch", "-q", "agent/leaf")
        with self.assertRaisesRegex(SessionError, "in use"):
            self.run_("back")
        self.git(self.main, "switch", "-q", "main")
        self.run_("back")
        self.assertEqual((self.files(), self.branch()), (before, "agent/leaf"))
        self.assertIsNone(presence.load("game", "ada"))

    def test_clashing_new_file_is_kept(self):
        (self.work / "later.txt").write_text("ada's own\n", newline="\n")
        (self.work / "edit.txt").write_text("changed\n", newline="\n")
        before = self.files()
        self.assertIn("clash", self.run_("free-branch"))
        self.assertEqual((self.files(), self.branch()), (before, "HEAD"))
        self.run_("back")
        self.assertEqual((self.files(), self.branch()), (before, "agent/leaf"))

    def test_new_commits_by_someone_else_are_not_overwritten(self):
        self.make_mess()
        self.run_("free-branch")
        self.git(self.main, "switch", "-q", "agent/leaf")
        (self.main / "edit.txt").write_text("basil\n", newline="\n")
        self.commit(self.main, "Basil carried on")
        self.git(self.main, "switch", "-q", "main")
        self.assertIn("wasn't put on top", self.run_("back"))
        self.assertEqual(self.files()["edit.txt"], "basil\n")

    def test_refuses_when_busy_paused_or_mid_merge(self):
        before = self.make_mess()
        self.worked.return_value = datetime.now(timezone.utc) - timedelta(minutes=2)
        with self.assertRaisesRegex(SessionError, "last 10 minutes"):
            self.run_("free-branch")
        self.worked.return_value = None
        autonomy.STOP.touch()
        with self.assertRaisesRegex(SessionError, "paused"):
            self.run_("free-branch")
        autonomy.STOP.unlink()
        Path(self.git(self.work, "rev-parse", "--absolute-git-dir"), "MERGE_HEAD").write_text(self.tip)
        with self.assertRaisesRegex(SessionError, "half finished"):
            self.run_("free-branch")
        self.assertEqual((self.files(), self.branch()), (before, "agent/leaf"))

    def test_backup_can_restore_everything_elsewhere(self):
        before = self.make_mess()
        (self.work / "private").mkdir()
        (self.work / "private" / "notes.txt").write_text("keep me")
        (self.work / ".git").read_text()
        root = Path(self.main.parent, "backups")
        target = {"repository": "org/game", "default_branch": "main", "workspaces": {"ada": str(self.work)}, "backup_ignored": ["private", "../main"]}
        with patch.object(autonomy, "registered", return_value=({}, target)), patch.object(backup, "audit"), \
                patch.object(backup, "select_project", return_value=("game", {"backup_folder": str(root)})), redirect_stdout(io.StringIO()):
            backup.run(argparse.Namespace(command="backup", agent="ada", project="game"))
        self.assertEqual((self.files(), self.branch()), (before, "agent/leaf"))
        [folder] = root.iterdir()
        self.assertEqual([p.name for p in (folder / "ignored").iterdir()], ["private"])
        clone = Path(self.main.parent, "clone")
        self.git(self.main, "clone", "-q", "-b", "main", "--single-branch", str(self.main), str(clone))
        self.git(clone, "fetch", "-q", str(folder / "work.bundle"), "refs/*:refs/backup/*")
        self.assertEqual(self.git(clone, "rev-parse", "refs/backup/heads/agent/leaf"), self.tip)
        saved = self.git(clone, "for-each-ref", "--format=%(refname)", "refs/backup/workforce/saved/ada/")
        self.assertEqual(self.git(clone, "show", f"{saved}:new draft é.txt"), "draft")

    def test_away_only_changes_the_label(self):
        before = self.make_mess()
        self.run_("away")
        self.assertEqual(presence.load("game", "ada")["note"], "Out of usage")
        self.run_("back")
        self.assertEqual((self.files(), self.branch()), (before, "agent/leaf"))


if __name__ == "__main__":
    unittest.main()
