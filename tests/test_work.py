"""Opening an agent's app, without opening one."""
import unittest
from unittest.mock import patch

from workforce import work
from workforce.session import SessionError

REGISTRY = {"work_intro": "Read RULES.md first.", "agents": {"ada": {"name": "Ada Birch", "provider": "OpenAI", "work_command": ["codex", "app", "{folder}"]},
                                                          "basil": {"name": "Basil Elm", "provider": "Anthropic"}, "dill": {"name": "Dill", "provider": "Local"}},
            "projects": {"game": {"roles": {"ada": "Artist."}, "workspaces": {"ada": "C:/a b", "basil": "C:/b", "dill": "C:/d"}}}}


class WorkTests(unittest.TestCase):
    def test_opens_in_the_agents_folder_with_the_request_copied(self):
        with patch.object(work.os, "name", "nt"), patch.object(work.shutil, "which", side_effect=lambda name: name), \
                patch.object(work, "subprocess") as sub:
            work.start(REGISTRY, "ada", "game", "Paint the café & more")
            self.assertEqual((sub.Popen.call_args.args[0], sub.Popen.call_args.kwargs["cwd"]), (["codex", "app", "C:/a b"], "C:/a b"))
            copied = sub.run.call_args.kwargs["input"].decode("utf-16")
            work.start(REGISTRY, "basil", "game", "Hi")
            self.assertEqual(sub.Popen.call_args.args[0], ["claude"])
            for agent, text in (("ada", " "), ("dill", "Hi")):
                with self.assertRaises(SessionError):
                    work.start(REGISTRY, agent, "game", text)
        self.assertEqual(copied, "You are Ada Birch, working on game. Your role: Artist.\n\nRead RULES.md first.\n\nPaint the café & more")


if __name__ == "__main__":
    unittest.main()
