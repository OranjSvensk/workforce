# Copyright (c) 2026 Ryan Ven
# SPDX-License-Identifier: Apache-2.0

"""Plan usage, from sample answers. No real app is started."""
import json
import time
import unittest
from datetime import datetime, timedelta, timezone

from workforce import usage

ME = {"provider": "OpenAI"}


class UsageTests(unittest.TestCase):
    def test_each_apps_answer_is_read(self):
        codex = {"rateLimits": {"primary": {"usedPercent": 16, "windowDurationMins": 300, "resetsAt": 1000},
                                "secondary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 2000}}}
        self.assertEqual([(r["label"], r["used"]) for r in usage.codex_rows(codex)], [("5 hours", 16), ("Week", 100)])
        claude = "hello\n" + json.dumps({"usage_report": {"rate_limits": {"limits": [
            {"kind": "session", "percent": 37, "resets_at": "2026-01-01T00:00:00+00:00"}, {"kind": "weekly_new", "percent": 5}]}}})
        self.assertEqual([(r["label"], r["used"]) for r in usage.claude_rows(claude)], [("5 hours", 37)])
        agy = "Gemini Models\tWeekly Limit Remaining\t58%\t2026-01-01T00:00:00Z\nClaude and GPT models\tWeekly Limit Remaining\t0%\t"
        self.assertEqual([(r["label"], r["used"], r["other"]) for r in usage.agy_rows(agy)], [("Week", 42, False), ("Week", 100, True)])
        for reader, empty in ((usage.codex_rows, {}), (usage.claude_rows, "[1]\n"), (usage.agy_rows, "Error")):
            self.assertEqual(reader(empty), [])

    def test_out_until_the_limit_resets(self):
        calls = []
        later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        for resets, out in ((later, True), (past, False)):
            found = usage.Usage(lambda app: calls.append(app) or [usage.row("Week", 100, resets)])
            self.assertIsNone(found.of(ME))
            end = time.time() + 5
            while not found.of(ME) and time.time() < end:
                time.sleep(.01)
            self.assertEqual((found.of(ME)["out"], found.of(ME)["until"]), (out, later if out else None))
        self.assertEqual(calls, ["codex", "codex"])  # asked once each, not on every look

    def test_limits_follow_the_chosen_model(self):
        found = usage.Usage(lambda app: [{**usage.row("Week", 42, None), "other": False}, {**usage.row("Week", 100, None), "other": True}])
        me = {"provider": "Google"}
        end = time.time() + 5
        while not found.of(me) and time.time() < end:
            time.sleep(.01)
        self.assertEqual((found.of(me)["out"], found.of(me, "gemini-4")["out"], found.of(me, "claude-x")["out"]), (False, False, True))

    def test_model_lists_are_read(self):
        def short(found):
            return [(m["id"], m["name"], m["efforts"], m["more"]) for m in found]
        agy = "Fetching...\ngemini-4-neon-high\tGemini Neon (High)\ngemini-4-neon-low\tGemini Neon (Low)\nclaude-x-low\tClaude X (Low)\n--bad\tNo"
        self.assertEqual(short(usage.agy_models(agy)), [("", "Default model", [], False), ("gemini-4-neon", "Gemini Neon", ["low", "high"], False),
                                                       ("claude-x", "Claude X", ["low"], True)])
        codex = {"data": [{"model": "a", "displayName": "A", "isDefault": True, "supportedReasoningEfforts": [{"reasoningEffort": "low"}]},
                          {"model": "b", "hidden": True}, {"model": "-x"}]}
        self.assertEqual(short(usage.codex_models(codex)), [("", "Default (A)", ["low"], False), ("a", "A", ["low"], False)])
        claude = {"models": [{"value": "default", "description": "Opus 5.5 \u00b7 Best", "supportedEffortLevels": ["low", "odd"]},
                             {"value": "opus", "displayName": "Opus 5.5"}, {"value": "claude-opus-5", "displayName": "Opus 5"}]}
        self.assertEqual(short(usage.claude_models(claude)), [("", "Default (Opus 5.5)", ["low"], False), ("opus", "Opus 5.5", [], False),
                                                             ("claude-opus-5", "Opus 5", [], True)])
        for reader, empty in ((usage.agy_models, ""), (usage.codex_models, {}), (usage.claude_models, {})):
            self.assertEqual(reader(empty), [])

    def test_a_broken_app_is_only_unknown(self):
        def broken(app):
            raise ValueError
        found = usage.Usage(broken)
        found.of(ME)
        time.sleep(.05)
        self.assertIsNone(found.of(ME))


if __name__ == "__main__":
    unittest.main()
