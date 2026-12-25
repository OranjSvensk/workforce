# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Chat, with pretend agents. No real app is started and no message is sent."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from workforce import chat

REGISTRY = {"agents": {"ada": {"name": "Ada Birch", "provider": "Anthropic"}, "basil": {"name": "Basil Elm", "provider": "OpenAI"},
                       "clover": {"name": "Clover Pine", "provider": "Google"}, "dill": {"name": "Dill", "provider": "Local"}},
            "projects": {"game": {"roles": {"ada": "Engineer."}, "workspaces": dict.fromkeys(("ada", "basil", "clover", "dill"), ".")}}}


class CommandTests(unittest.TestCase):
    def test_every_app_is_read_only_and_resumes(self):
        with patch.object(chat.shutil, "which", side_effect=lambda name: name):
            for app, needed in (("claude", ["--restricted", "Read,Grep,Glob", "--strict-mcp-config", "--resume"]),
                                ("codex", ["read-only", "--ignore-user-config", "resume"]), ("agy", ["plan", "--sandbox", "--conversation"])):
                command, stdin = chat.command_for(app, "w", "T1", "--hello & del", "m-1", "high")
                self.assertTrue("high" in command or 'model_reasoning_effort="high"' in command)
                self.assertEqual(command[command.index("--model") + 1], "m-1")
                self.assertTrue(set(needed) <= set(command), command)
                self.assertIn("T1", command)
                self.assertFalse([part for part in command if "danger" in part or "skip-perm" in part])
                # Text goes in on standard input, or as one value that can't become an option.
                self.assertTrue(stdin == "--hello & del" or command[-1] == "--print=--hello & del")

    def test_a_refused_action_gets_one_more_try_in_words(self):
        silent = json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": "", "denied_actions": [{"action": "command"}]})
        spoken = json.dumps({"conversation_id": "c", "response": "In words"})
        chats, turn = chat.Chats("unused", lambda: REGISTRY), {}
        for first, expected in ((silent, 2), (spoken, 1), (silent.replace("denied_actions", "other"), 1)):
            chats._running = {"k": turn}
            with patch.object(chats, "_start", side_effect=[(first, 0), (silent, 0)]) as start:
                chats._run(turn, "k", "agy", "w", None, "Hi")
            self.assertEqual(start.call_count, expected)
            if expected == 2:
                self.assertEqual(start.call_args.args[4], "c")
        self.assertIsNone(chat.refused("claude", silent))

    def test_api_keys_and_parent_sessions_are_not_passed_on(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "x", "GEMINI_API_KEY": "x", "CLAUDECODE": "1",
                                     "CLAUDE_CODE_SESSION_ID": "x", "CODEX_HOME": "h"}):
            env = chat.child_env()
        self.assertFalse([k for k in env if "API_KEY" in k or k.startswith("CLAUDE_CODE") or k == "CLAUDECODE"])
        self.assertEqual(env["CODEX_HOME"], "h")
        self.assertIn("PATH", {k.upper() for k in env})

    def test_replies_and_errors_are_read(self):
        def lines(*items):
            return "\n".join(["starting up", *map(json.dumps, items)])
        cases = (("claude", lines({"session_id": "a", "result": " Hi "}), ("Hi", "a", None)),
                 ("claude", lines({"session_id": "a", "is_error": True, "result": "Please run /login"}), (None, "a", "Please run /login")),
                 ("codex", lines({"type": "thread.started", "thread_id": "b"}, {"type": "error", "message": "retrying"},
                                 {"type": "item.completed", "item": {"type": "agent_message", "text": "Yo"}}), ("Yo", "b", None)),
                 ("codex", lines({"type": "turn.failed", "error": {"message": "Usage limit"}}), (None, None, "Usage limit")),
                 ("agy", lines({"conversation_id": "c", "response": "Hey", "status": "SUCCESS"}), ("Hey", "c", None)),
                 ("agy", lines({"conversation_id": "c", "error": "Quota"}), (None, "c", "Quota")), ("claude", "", (None, None, None)))
        for app, output, expected in cases:
            self.assertEqual(chat.read_reply(app, output), expected)


class ChatTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.chats = chat.Chats(folder.name, lambda: REGISTRY, lambda project: [
            {"id": "login-page", "owner": "ada", "state": "active", "note": "Nearly\ndone"},
            {"id": "other", "owner": "basil", "state": "active"}])
        self.addCleanup(self.chats.close)
        self.prompts = []

    def answer(self, *replies):
        replies = iter(replies)

        def run(turn, key, app, workspace, thread, prompt):
            self.prompts.append((thread, prompt))
            return next(replies), 0
        self.enterContext(patch.object(self.chats, "_run", side_effect=run))

    def wait(self, agent="ada"):
        end = time.time() + 10
        while self.chats.view("game", agent)["working"]:
            self.assertLess(time.time(), end)
            time.sleep(.01)
        return self.chats.view("game", agent)["messages"]

    def test_conversation_continues_and_can_start_fresh(self):
        reply = json.dumps({"session_id": "T1", "result": "Hello"})
        self.answer(reply, reply, reply)
        self.assertIsNone(self.chats.send("game", "ada", "Hi"))
        self.assertEqual([(m["who"], m["text"]) for m in self.wait()], [("you", "Hi"), ("agent", "Hello")])
        self.chats.send("game", "ada", "And now?")
        self.wait()
        self.assertEqual(self.prompts[1], ("T1", "And now?"))
        self.assertIn("Engineer.", self.prompts[0][1])
        self.assertIn("- login-page (active): Nearly done", self.prompts[0][1])
        self.assertNotIn("other", self.prompts[0][1])
        self.chats.fresh("game", "ada")
        self.assertEqual(self.wait(), [])
        self.chats.send("game", "ada", "New topic")
        self.wait()
        self.assertIsNone(self.prompts[2][0])

    def test_a_failed_turn_keeps_the_conversation(self):
        self.answer(json.dumps({"session_id": "T1", "result": "Hello"}), "", json.dumps({"session_id": "T1", "result": "Back"}))
        for text in ("one", "two", "three"):
            self.chats.send("game", "ada", text)
            messages = self.wait()
        self.assertEqual(messages[3]["who"], "note")
        self.assertIn("signed in", messages[3]["text"])
        self.assertEqual(self.prompts[2][0], "T1")

    def test_bad_messages_and_unknown_apps_start_nothing(self):
        self.answer()
        for agent, text in (("ada", " "), ("ada", "x" * 8001), ("dill", "hi")):
            self.assertTrue(self.chats.send("game", agent, text))
        self.assertEqual(self.prompts, [])

    def test_stop_ends_the_real_process_and_blocks_a_second_message(self):
        code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"
        with patch.object(chat, "command_for", return_value=([sys.executable, "-c", code], "")):
            self.chats.send("game", "ada", "Hi")
            self.assertIn("still replying", self.chats.send("game", "ada", "Hi again"))
            end = time.time() + 10
            while not self.chats._running[("game", "ada")]["process"] and time.time() < end:
                time.sleep(.01)
            process = self.chats._running[("game", "ada")]["process"]
            self.chats.stop("game", "ada")
            process.wait(10)
        end = time.time() + 10
        while len(messages := self.chats.view("game", "ada")["messages"]) < 2 or messages[-1]["text"] != "Stopped.":
            self.assertLess(time.time(), end)
            time.sleep(.02)

    def test_a_reply_lost_in_a_crash_is_explained(self):
        one = "20260102-000000-abcd"
        self.chats._add("game", "ada", one, "you", "Hi")
        self.chats._choose("game", "ada", current=one)
        with self.chats._file("game", "ada", one).open("a") as file:
            file.write('{"who": "ag')
        self.assertIn("No reply arrived", self.chats.view("game", "ada")["messages"][-1]["text"])

    def test_conversations_can_be_reopened_archived_and_deleted(self):
        self.answer(*[json.dumps({"session_id": name, "result": "ok"}) for name in ("T1", "T2", "T1")])
        for text in ("First topic", "Second topic"):
            self.chats.fresh("game", "ada")
            self.chats.send("game", "ada", text)
            self.wait()
        second, first = self.chats.saved("game", "ada")
        self.assertEqual((first["title"], second["open"], first["count"]), ("First topic", True, 2))
        self.assertIsNone(self.chats.change("game", "ada", "open", first["id"]))
        self.chats.send("game", "ada", "More")
        self.wait()
        self.assertEqual(self.prompts[2], ("T1", "More"))  # carries on with the app's own conversation
        self.chats.change("game", "ada", "archive", first["id"])
        self.assertEqual(self.chats.view("game", "ada")["messages"], [])
        self.assertEqual([c["archived"] for c in self.chats.saved("game", "ada")], [True, False])
        self.chats.change("game", "ada", "restore", first["id"])
        self.chats.change("game", "ada", "delete", first["id"])
        self.assertEqual([c["title"] for c in self.chats.saved("game", "ada")], ["Second topic"])
        for bad in ("../../workforce", "", None, first["id"]):
            self.assertTrue(self.chats.change("game", "ada", "delete", bad))

    def test_model_choice_is_kept_and_checked(self):
        offered = [{"id": "", "efforts": ["low"]}, {"id": "opus", "efforts": ["low", "high"]}, {"id": "neon", "efforts": ["low", "high"], "joined": True}]
        self.assertTrue(self.chats.pick("game", "ada", "--danger", None, offered))
        self.chats.pick("game", "ada", "neon", "high", offered)
        self.assertEqual(self.chats.to_run("game", "ada"), ("neon-high", None))
        self.chats.pick("game", "ada", "neon", None, offered)
        self.assertEqual(self.chats.to_run("game", "ada"), ("neon-low", None))
        self.chats.pick("game", "ada", None, "high", offered)
        self.assertEqual(self.chats.to_run("game", "ada"), (None, None))
        self.assertIsNone(self.chats.pick("game", "ada", "opus", "high", offered))
        self.assertEqual(self.chats.to_run("game", "ada"), ("opus", "high"))
        self.assertEqual(self.chats.view("game", "ada")["effort"], "high")
        self.chats.fresh("game", "ada")
        self.assertEqual(self.chats.model("game", "ada"), "opus")
        self.chats.pick("game", "ada", None, None, offered)
        self.assertIsNone(self.chats.model("game", "ada"))

    def room(self, answers, agents=("ada", "basil"), rounds=2):
        def run(turn, key, app, workspace, thread, prompt):
            self.prompts.append((turn["speaker"], prompt))
            text = answers[len(self.prompts) - 1]
            if app == "claude":
                return json.dumps({"result": text}) if text else "", 0
            return json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}) if text else "", 0
        with patch.object(self.chats, "_run", side_effect=run):
            problem = self.chats.ask_room("game", "What next?", list(agents), rounds)
            return problem, [(m["who"], m["text"]) for m in self.wait(chat.ROOM)]

    def test_room_takes_turns_then_stops(self):
        problem, said = self.room(["Icons", "Search", "Agreed", "PASS."])
        self.assertIsNone(problem)
        self.assertEqual(said, [("you", "What next?"), ("ada", "Icons"), ("basil", "Search"), ("ada", "Agreed")])
        self.assertEqual([who for who, _ in self.prompts], ["ada", "basil", "ada", "basil"])
        self.assertIn("Ada Birch: Icons", self.prompts[1][1])
        self.assertNotIn("PASS", self.prompts[0][1])

    def test_room_skips_an_agent_that_cannot_answer(self):
        _, said = self.room(["Icons", None, "More", "unused"])
        self.assertEqual([who for who, _ in said], ["you", "ada", "note", "ada"])
        self.assertEqual(len(self.prompts), 3)

    def test_room_checks_who_and_how_long(self):
        for agents, rounds in ((["ada"], 2), (["ada", "nobody"], 2), (["ada", "basil"], 9), (["ada", "basil"], "2"), (["ada", "dill"], 1)):
            self.assertTrue(self.room([], agents, rounds)[0])
        self.assertEqual(self.prompts, [])

    def test_chats_from_before_are_kept(self):
        old = self.chats.folder / "game--ada.jsonl"
        old.parent.mkdir(parents=True)
        lines = [{"who": "you", "text": "Old", "at": "1"}, {"who": "fresh", "text": "", "at": "2"},
                 {"who": "you", "text": "Newer", "at": "3"}, {"who": "agent", "text": "Hi", "at": "4", "thread": "T9"}]
        old.write_text("\n".join(map(json.dumps, lines)) + "\n")
        self.assertEqual([c["title"] for c in self.chats.saved("game", "ada")], ["Newer", "Old"])
        self.assertEqual(self.chats._current("game", "ada")[2], "T9")


if __name__ == "__main__":
    unittest.main()
