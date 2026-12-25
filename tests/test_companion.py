# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""The companion's page, its buttons and the demo. Nothing here reaches GitHub."""
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from workforce import autonomy, demo, server
from workforce.companion import place
from workforce.companion_data import needs_you, plain_title
from workforce.usage import Usage

NOW = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
REPO, NAMES = "org/orchard", {"ada": "Ada", "basil": "Basil"}


def entry(operation, status="success", minutes=5, **extra):
    at = NOW - timedelta(minutes=minutes)
    return {"timestamp": at.isoformat(), "at": at, "agent": "basil", "repository": REPO,
            "operation": operation, "status": status, **extra}


def needs(entries, tasks=(), saved=None, dismissed=()):
    return needs_you(entries, list(tasks), REPO, saved or {}, NAMES, set(dismissed), NOW)


class NeedsYouTests(unittest.TestCase):
    def test_ready_pr_waits_until_github_says_it_is_finished(self):
        log = [entry("pr-ready", minutes=n, number=n) for n in range(1, 41)]
        self.assertEqual(len(needs(log)), 40)
        for live in ({"merged": True}, {"state": "closed"}, {"draft": True}):
            self.assertEqual(needs(log, saved={str(n): live for n in range(1, 41)}), [])
        self.assertEqual(needs([entry("pr-ready", minutes=60 * 24 * 15, number=7)]), [])

    def test_unconfirmed_write_clears_after_a_success_or_dismissal(self):
        lost = entry("pr.comment", "unconfirmed", number=3)
        item = needs([lost])[0]
        self.assertIn("PR comment on #3 wasn't confirmed", item["title"])
        self.assertEqual(needs([lost, entry("pr.comment", minutes=1, number=3)]), [])
        self.assertEqual(needs([lost], dismissed=[item["id"]]), [])

    def test_blocked_task_shows_its_note(self):
        found = needs([], [{"id": "eng-12-login-page", "owner": "basil", "state": "blocked", "note": "Which colour?"}])
        self.assertEqual((found[0]["title"], found[0]["detail"]), ("Basil is stuck on Login page", "Which colour?"))


class WordingTests(unittest.TestCase):
    def test_task_ids_read_as_plain_titles(self):
        for task, title in (("eng-450-ui-kit", "UI kit"), ("faster-search", "Faster search"), ("eng", "Eng"), ("450", "450"),
                            ("docs_api.notes", "Docs API notes")):
            self.assertEqual(plain_title(task), title)


class PlacementTests(unittest.TestCase):
    AREA = (0, 0, 2560, 1400)

    def test_grows_from_the_nearest_corner(self):
        panel = (340, 500)
        for pill, expected in (((2400, 1340, 2540, 1380), (2200, 880)), ((10, 10, 150, 50), (10, 10)),
                               ((2400, 10, 2540, 50), (2200, 10)), ((10, 1340, 150, 1380), (10, 880))):
            self.assertEqual(place(pill, panel, self.AREA), expected)

    def test_never_ends_up_off_screen(self):
        for box in ((-900, -900, -760, -860), (9000, 9000, 9140, 9040), (1200, 690, 1340, 730)):
            x, y = place(box, (340, 1300), self.AREA)
            self.assertTrue(0 <= x <= 2560 - 340 and 0 <= y <= 1400 - 1300, (box, x, y))

    def test_a_second_screen_on_the_left_works(self):
        self.assertEqual(place((-1900, 1000, -1760, 1040), (340, 500), (-1920, 0, 0, 1040)), (-1900, 540))


class CheckResultTests(unittest.TestCase):
    def test_result(self):
        def run(conclusion, status="completed"):
            return {"status": status, "conclusion": conclusion}
        for runs, expected in (([], "none"), ([run("success"), run("skipped")], "success"), ([run("skipped")], "none"),
                               ([run("success"), run("failure")], "failure"), ([run(None, "queued")], "pending")):
            self.assertEqual(server.check_result({"check_runs": runs}), expected)


class PageTests(unittest.TestCase):
    """Runs the real server over the demo's home folder."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.home = Path(folder.name)
        with patch.object(autonomy, "DB", cls.home / "logs" / "workforce-state.sqlite3"):
            demo.build(cls.home)
        cls.hub = server.Hub(cls.home)
        cls.hub.usage = Usage(lambda app: [])
        cls.httpd = server.make_server(0, cls.hub)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.httpd.server_close)
        cls.addClassCleanup(cls.httpd.shutdown)

    def request(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response, raw

    def post(self, path, body=None):
        response, raw = self.request("POST", path, body or {}, **{"X-Workforce": "1"})
        return response.status, json.loads(raw)

    def view(self):
        return json.loads(self.request("GET", "/api/companion")[1])

    def test_view_combines_git_tasks_log_and_drafts(self):
        found = self.view()
        agents = {agent["id"]: agent for agent in found["agents"]}
        self.assertEqual((agents["ada"]["branch"], agents["ada"]["changed_files"]), ("agent/leaf-icons", 1))
        self.assertEqual((agents["basil"]["unpushed"], agents["basil"]["symbol"]), (1, "ash"))
        self.assertEqual([task["id"] for task in agents["basil"]["tasks"]], ["faster-search"])
        self.assertEqual({item["kind"] for item in found["needs_you"]}, {"draft", "blocked", "pr", "log"})
        self.assertTrue(found["owner"]["enabled"])

    def test_page_only_loads_its_own_files(self):
        for path in server.PAGES:
            response, raw = self.request("GET", path)
            self.assertEqual(response.status, 200)
            self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
            self.assertNotIn(b"innerHTML", raw)
        self.assertEqual(self.request("GET", "/web/../server.py")[0].status, 404)

    def test_other_websites_are_refused(self):
        self.assertEqual(self.request("GET", "/api/companion", Host="evil.example")[0].status, 403)
        with patch.object(self.hub, "run") as run:
            for headers in ({}, {"X-Workforce": "1", "Origin": "https://evil.example"}):
                self.assertEqual(self.request("POST", "/api/companion/pause", {}, **headers)[0].status, 403)
            run.assert_not_called()

    def test_resume_works_while_paused_and_reports_a_refusal(self):
        marker = self.home / "logs" / "PAUSED"
        marker.touch()
        self.addCleanup(marker.unlink)
        self.assertTrue(self.view()["paused"])
        self.assertEqual(self.post("/api/companion/owner/post", {"digest": "a" * 64})[1]["error"], "Workforce is paused.")
        with patch.object(self.hub, "run", return_value=(False, "[workforce] Windows Hello was declined.")) as run:
            self.assertEqual(self.post("/api/companion/resume"), (409, {"error": "Windows Hello was declined."}))
        self.assertEqual(run.call_args.args, ("resume",))

    def test_check_saves_results_and_reports_failures(self):
        self.addCleanup(self.hub.save, dict.clear)
        ci = {"check_runs": [{"status": "completed", "conclusion": "success"}]}
        answers = {"ci": (True, "[OK] Signed in\n" + json.dumps({"ci": ci})), "pr": (False, "[workforce] Not allowed.")}
        with patch.object(self.hub, "run", side_effect=lambda kind, *_: answers[kind]):
            self.assertEqual(self.post("/api/companion/check"), (200, {"checked": 1, "failed": 1, "reason": "Not allowed."}))
        self.assertEqual(self.view()["default_branch"]["result"], "success")

    def test_dismiss_only_accepts_log_items(self):
        self.addCleanup(self.hub.save, dict.clear)
        item = next(i for i in self.view()["needs_you"] if i["kind"] == "log")
        self.assertEqual(self.post("/api/companion/dismiss", {"id": "pr:14"})[0], 400)
        self.assertEqual(self.post("/api/companion/dismiss", {"id": item["id"]})[0], 200)
        self.assertNotIn(item["id"], [i["id"] for i in self.view()["needs_you"]])

    def test_away_free_and_give_over_http(self):
        agent = "/api/companion/agent"
        self.assertEqual(self.request("POST", agent + "/away", {"agent": "ada"})[0].status, 403)
        with patch.object(self.hub, "run", return_value=(True, "Marked as away.")) as run:
            self.assertEqual(self.post(agent + "/away", {"agent": "ada"}), (200, {"text": "Marked as away."}))
            self.assertEqual(run.call_args.args, ("away", "ada", "orchard"))
            self.post(agent + "/free-preview", {"agent": "ada"})
            self.assertNotIn("--execute", run.call_args.args)
            self.post(agent + "/give", {"agent": "ada", "to": "basil"})
            self.assertEqual(run.call_args.args[:6], ("handoff", "ada", "orchard", "leaf-icons", "--to", "basil"))
            for path, body in (("/give", {"agent": "ada"}), ("/merge", {"agent": "ada"}), ("/free", {"agent": "x"})):
                self.assertEqual(self.post(agent + path, body)[0], 404)

    def test_away_shows_until_the_agent_works_again(self):
        now = datetime.now(timezone.utc)
        for since, branch, away in ((now, None, True), (now - timedelta(hours=1), None, False), (now - timedelta(hours=1), "agent/x", True)):
            with patch.object(self.hub, "away", return_value={"ada": {"since": since.isoformat(), "branch": branch}}):
                found = next(a for a in self.view()["agents"] if a["id"] == "ada")
            self.assertEqual((bool(found["away"]), found["active"]), (away, not away))

    def test_the_newest_backup_is_shown_and_only_that_can_be_opened(self):
        root = self.home / "backups"
        for name in ("ada-old", "ada-new", "adam-x"):
            (root / name).mkdir(parents=True, exist_ok=True)
        os.utime(root / "ada-old", (1, 1))
        registry = {**self.hub.registry(), "backup_folder": str(root)}
        with patch.object(self.hub, "registry", return_value=registry), patch.object(server.os, "startfile", create=True) as opened:
            shown = {a["id"]: a["backup"] for a in self.view()["agents"]}
            self.assertEqual((shown["ada"]["path"], shown["basil"]), (str(root / "ada-new"), None))
            self.assertEqual(self.post("/api/companion/agent/open-backup", {"agent": "ada", "path": "C:/"})[0], 200)
            opened.assert_called_once_with(root / "ada-new")
            self.assertEqual(self.post("/api/companion/agent/open-backup", {"agent": "basil"})[0], 409)

    def test_an_agent_out_of_usage_is_not_working(self):
        with patch.object(self.hub.usage, "of", return_value={"rows": [], "out": True, "until": None}):
            self.assertEqual({a["active"] for a in self.view()["agents"]}, {False})

    def test_the_companions_own_checks_are_not_work(self):
        path, now = self.home / "logs" / "audit.jsonl", datetime.now(timezone.utc).isoformat()
        good = path.read_text(encoding="utf-8")
        self.addCleanup(path.write_text, good, encoding="utf-8")
        path.write_text("\n".join(json.dumps({"timestamp": now, "agent": "clover", "repository": "example/orchard", "operation": o,
                                              "status": "success"}) for o in ("branch_ci.read", "pull_request.read")), encoding="utf-8")
        self.assertFalse(next(a for a in self.view()["agents"] if a["id"] == "clover")["active"])

    def test_chat_over_http(self):
        def run(turn, key, app, workspace, thread, prompt):
            return json.dumps({"session_id": "T", "result": "Hello"}), 0
        chat = "/api/companion/chat"
        with patch.object(self.hub.chats, "_run", side_effect=run) as started:
            self.assertEqual(self.request("POST", chat + "/send", {"agent": "ada", "text": "Hi"})[0].status, 403)
            self.assertEqual(self.post(chat + "/send", {"agent": "../x", "text": "Hi"})[0], 404)
            self.assertEqual(self.post(chat + "/close", {"agent": "ada"})[0], 404)
            started.assert_not_called()
            self.assertEqual(self.post(chat + "/send", {"agent": "ada", "text": "Hi"})[0], 200)
            for _ in range(200):
                found = json.loads(self.request("GET", chat + "?agent=ada")[1])
                if not found["working"]:
                    break
                time.sleep(.01)
        self.assertEqual([m["text"] for m in found["messages"]], ["Hi", "Hello"])

        def unread():
            return next(a["new_reply"] for a in self.view()["agents"] if a["id"] == "ada")
        self.assertTrue(unread())
        self.post(chat + "/seen", {"agent": "ada"})
        self.assertFalse(unread())
        marker = self.home / "logs" / "PAUSED"
        marker.touch()
        self.addCleanup(marker.unlink)
        self.assertEqual(self.post(chat + "/send", {"agent": "ada", "text": "Hi"})[0], 409)

    def test_broken_registry_gives_a_clear_answer(self):
        path = self.home / "workforce.json"
        good = path.read_text(encoding="utf-8")
        self.addCleanup(path.write_text, good, encoding="utf-8")
        path.write_text("{oops", encoding="utf-8")
        response, raw = self.request("GET", "/api/companion")
        self.assertEqual((response.status, "workforce.json" in json.loads(raw)["error"]), (500, True))


if __name__ == "__main__":
    unittest.main()
