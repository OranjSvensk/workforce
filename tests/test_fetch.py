# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

import subprocess
import tempfile
import unittest
from pathlib import Path

from workforce.git_fetch import FetchError, plan_fetch, update_cached_branch


def run(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          encoding="utf-8").stdout.strip()


class FetchPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.work = root / "work"
        self.work.mkdir()
        run(self.work, "init", "-q", "-b", "master")
        run(self.work, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
            "--allow-empty", "-m", "base")
        run(self.work, "remote", "add", "origin", "https://github.com/org/test.git")
        self.transport = root / "transport.git"
        run(root, "init", "-q", "--bare", str(self.transport))
        self.base = run(self.work, "rev-parse", "HEAD")

    def commit_in_transport(self, parent, message):
        tree = run(self.work, "rev-parse", "HEAD^{tree}")
        run(self.transport, "fetch", "-q", str(self.work), "HEAD:refs/heads/seed")
        args = ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit-tree", tree, "-m", message]
        if parent:
            args += ["-p", parent]
        sha = run(self.transport, *args)
        run(self.transport, "update-ref", "refs/heads/fetched", sha)
        return sha

    def test_pull_refs(self):
        plan = plan_fetch(self.work, "org/test", "master", 12)
        self.assertEqual(plan.tracking, "refs/remotes/origin/pr/12")
        self.assertEqual(plan.source, "refs/pull/12/head")
        default = plan_fetch(self.work, "org/test", "master")
        self.assertEqual(default.tracking, "refs/remotes/origin/master")
        self.assertEqual(default.source, "refs/heads/master")

    def test_rejects_bad_number(self):
        with self.assertRaises(FetchError):
            plan_fetch(self.work, "org/test", "master", -1)

    def test_pull_cache_may_move_after_force_push(self):
        first = self.commit_in_transport(self.base, "pr v1")
        head, _, _ = update_cached_branch(plan_fetch(self.work, "org/test", "master", 7), self.transport)
        self.assertEqual(head, first)
        rewritten = self.commit_in_transport(self.base, "pr v2")
        head, _, _ = update_cached_branch(plan_fetch(self.work, "org/test", "master", 7), self.transport)
        self.assertEqual(head, rewritten)
        self.assertEqual(run(self.work, "rev-parse", "refs/remotes/origin/pr/7"), rewritten)
        self.assertEqual(run(self.work, "branch", "--list"), "* master")

    def test_default_branch_still_refuses_rewrite(self):
        self.commit_in_transport(self.base, "v1")
        update_cached_branch(plan_fetch(self.work, "org/test", "master"), self.transport)
        self.commit_in_transport(self.base, "v2")
        with self.assertRaises(FetchError):
            update_cached_branch(plan_fetch(self.work, "org/test", "master"), self.transport)


if __name__ == "__main__":
    unittest.main()
