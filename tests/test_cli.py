"""The command line's own checks, before any GitHub access."""
import io
import json
import unittest
from contextlib import redirect_stdout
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
