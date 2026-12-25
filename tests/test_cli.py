# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The command line's own checks, before any GitHub access."""
import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from workforce import autonomy, cli, owner_consent, status
from workforce.session import SessionError


def run(*args):
    with redirect_stdout(io.StringIO()) as out:
        code = cli.main(list(args))
    return code, out.getvalue()


class CliTests(unittest.TestCase):
    def test_secrets_are_blocked_before_a_preview(self):
        secret = "ghp_" + "a" * 30
        with patch.object(cli, "create_issue") as create:
            for args in (("--title", secret), ("--title", "ok", "--body", secret), ("--title", "ok", "--label", secret)):
                code, out = run("issue", "ada", "orchard", *args)
                self.assertEqual(code, 1)
                self.assertIn("Possible secret", out)
                self.assertNotIn(secret, out)
            create.assert_not_called()

    def test_unknown_errors_hide_their_details(self):
        with patch.object(cli, "read_status", side_effect=ValueError("private detail")):
            self.assertEqual(run("ci", "ada", "orchard"), (1, "[workforce] Operation failed: ValueError\n"))

    def test_execute_is_refused_while_paused(self):
        with patch.object(autonomy, "running", side_effect=SessionError("Workforce paused")), patch.object(cli, "push_branch") as push:
            self.assertEqual(run("push", "ada", "orchard", "--execute")[0], 1)
            push.assert_not_called()

    def test_unknown_project_is_refused(self):
        self.assertEqual(run("ci", "ada", "nope")[0], 1)

    def test_owner_approval_needs_windows(self):
        with patch.object(owner_consent.os, "name", "posix"):
            self.assertFalse(owner_consent.verify("anything"))


class ExtrasTests(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.extra = SimpleNamespace(
            COMMANDS=("hello",), prepare=lambda args: self.seen.append(args.command),
            register=lambda commands: autonomy.common(commands.add_parser("hello")),
            run=lambda args: print("hello from", args.agent) or 3)

    def main(self, *args):
        with redirect_stdout(io.StringIO()) as out:
            return cli.main(list(args), extras=(self.extra,)), out.getvalue()

    def test_extra_adds_a_command_and_sees_the_others(self):
        self.assertEqual(self.main("hello", "ada", "orchard"), (3, "hello from ada\n"))
        with patch.object(cli, "read_status", return_value=0):
            self.main("ci", "ada", "orchard")
        self.assertEqual(self.seen, ["hello", "ci"])

    def test_extra_can_refuse_a_command(self):
        def refuse(args):
            raise SessionError("Not here.")
        self.extra.prepare = refuse
        with patch.object(cli, "read_status") as read:
            self.assertEqual(self.main("ci", "ada", "orchard"), (1, "[workforce] Not here.\n"))
            read.assert_not_called()


class LabelTests(unittest.TestCase):
    def test_new_labels_need_the_owner_unless_the_project_allows_them(self):
        for allowed, asked in ((None, 1), (False, 1), ("yes", 1), (True, 0)):
            with patch.object(autonomy, "project_config", return_value={"allow_new_labels": allowed}), \
                    patch.object(autonomy, "running"), patch.object(autonomy, "registered"), \
                    patch.object(autonomy, "owner") as owner, patch.object(cli, "read_label_file"), \
                    patch.object(cli, "create_labels", return_value=0):
                self.assertEqual(run("labels", "ada", "orchard", "--file", "x", "--execute")[0], 0)
                self.assertEqual(owner.call_count, asked, allowed)


class StatusTests(unittest.TestCase):
    def test_read_uses_a_read_only_token_and_revokes_it(self):
        config = ({"repositories": ["orchard"]}, None)
        with patch.object(status, "verified_app_config", return_value=config), patch.object(status, "audit") as audit, \
                patch.object(status, "create_token", return_value="tok") as token, \
                patch.object(status, "branch_ci_status", return_value={"ci": {}}), \
                patch.object(status, "api_request") as api, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.read_status("ada", "orchard"), 0)
        self.assertEqual(set(token.call_args.args[3].values()), {"read"})
        api.assert_called_once_with("DELETE", "/installation/token", "tok")
        self.assertEqual([call.args[3] for call in audit.call_args_list], ["started", "success"])
        self.assertEqual(json.loads(out.getvalue()), {"ci": {}})


if __name__ == "__main__":
    unittest.main()
