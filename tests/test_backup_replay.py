"""Keep the offline exercise in sync with the Prometheus tests."""

import json
import re
import unittest

from scripts.check_monitoring import PROM, ROOT, load


def minutes(text):
    hours, mins = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?", text).groups()
    return int(hours or 0) * 60 + int(mins or 0)


class BackupReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        page = (ROOT / "docs/backup-replay.html").read_text(encoding="utf-8")
        cls.data = json.loads(page.split('<script id="quiz" type="application/json">')[1].split("</script>")[0])
        suite = load(ROOT, PROM / "tests/alerts_test.yml")
        cls.case, = [case for case in suite["tests"] if case.get("name") == "Partial loss and recovery"]
        cls.rules = {rule["alert"]: rule for group in load(ROOT, PROM / "alerts.yml")["groups"]
                     for rule in group["rules"]}
        cls.checks = {(check["alertname"], minutes(check["eval_time"])): check["exp_alerts"]
                      for check in cls.case["alert_rule_test"]}

    def test_seven_decisions_and_full_timeline(self):
        events = self.data["events"]
        self.assertEqual([e["minute"] for e in events], [5, 184, 185, 186, 1564, 1565, 1566])
        for event in events:
            self.assertIn(event["answer"], range(len(event["choices"])))
            self.assertTrue(event["why"].strip())

    def test_missing_intervals_match_series(self):
        self.assertEqual(self.case["interval"], "1m")
        expected = {"archive": "archivelog", "data": "level1"}
        for record in self.data["targets"]:
            series = [row for row in self.case["input_series"]
                      if 'sid="FREE"' in row["series"] and f'instance="{record["host"]}"' in row["series"]]
            lost, = [row for row in series if "stale" in row["values"]]
            self.assertIn(f'level="{expected[record["missing"]]}"', lost["series"])
            last, gaps, returned, extra = map(int, re.fullmatch(
                r"0\+60x(\d+) stale _x(\d+) (\d+)\+60x(\d+)", lost["values"]
            ).groups())
            self.assertEqual(last + 1, record["loss"])
            self.assertEqual(last + 2 + gaps, record["back"])
            self.assertEqual(returned, 60 * record["back"])
            self.assertGreaterEqual(extra + record["back"], self.data["events"][-1]["minute"])
            self.assertTrue(any(row["values"] == "0+60x1570" for row in series))

    def test_each_prediction_matches_a_promtool_expectation(self):
        self.assertEqual(len(self.data["targets"]), 2)
        for item in self.data["targets"]:
            name = item["alert"]
            self.assertEqual(minutes(self.rules[name]["for"]), item["wait"])
            for event in self.data["events"]:
                minute = event["minute"]
                with self.subTest(alert=name, minute=minute):
                    firing = self.checks[name, minute]
                    if item["loss"] + item["wait"] <= minute < item["back"]:
                        self.assertEqual([row["exp_labels"] for row in firing], [
                            dict(instance=item["host"], sid="FREE", job="node", severity="warning")
                        ])
                    else:
                        self.assertEqual(firing, [])

    def test_total_loss_stays_distinct(self):
        all_lost = "BackupMetricMissing"
        self.assertEqual(minutes(self.rules[all_lost]["for"]), 30)
        for item in self.data["targets"]:
            start = item["loss"] + item["wait"]
            self.assertEqual(self.checks[all_lost, start], [])
            self.assertEqual(item["back"], start + 1)
