# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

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

    def test_desktop_app_links_are_filled_in_safely(self):
        with patch.object(work.os, "name", "nt"), patch.object(work.os, "startfile", create=True) as opened, patch.object(work, "subprocess") as sub:
            for template, text, link, said in (
                    ("claude://code/new?q={text}&folder={folder}", "a&folder=C:/  é", "&folder=C%3A%2Fb", "filled in"),
                    ("app://open?prompt={text}", "hi", "Work%20only%20in%20this%20folder%3A%20C%3A%2Fb", "Choose the project folder"),
                    ("claude://code/new?q={text}&folder={folder}", "x" * 7000, "claude://code/new?q=&folder=C%3A%2Fb", "Paste with")):
                registry = {**REGISTRY, "agents": {"basil": {**REGISTRY["agents"]["basil"], "work_command": template}}}
                self.assertIn(said, work.start(registry, "basil", "game", text))
                found = opened.call_args.args[0]
                self.assertIn(link, found)
                self.assertEqual(found.count("&"), template.count("&"))
                self.assertIn(text, sub.run.call_args.kwargs["input"].decode("utf-16"))
            for bad in ("https://example.com/{text}", "file://C:/x", "cmd /c dir"):
                registry = {**REGISTRY, "agents": {"basil": {**REGISTRY["agents"]["basil"], "work_command": bad}}}
                with self.assertRaises(SessionError):
                    work.start(registry, "basil", "game", "hi")
            self.assertEqual(opened.call_count, 3)


if __name__ == "__main__":
    unittest.main()
