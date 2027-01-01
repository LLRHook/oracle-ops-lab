"""Exercise the offline command against a miniature, synthetic checkout."""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml

from scripts import check_monitoring as checker


CONFIG = checker.PROM / "prometheus.yml"
RULES = checker.PROM / "alerts.yml"
TESTS = checker.PROM / "tests/alerts_test.yml"
BOOK = Path("docs/runbooks/example.md")


class MonitoringTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.write(BOOK, "# Example")
        self.write(checker.INVENTORY, "node_exporter_port: 1111\noracledb_exporter_port: 2222")
        self.write(checker.METRICS, """
            # {{ ansible_managed }}
            [[metric]]
            context = "ops_example"
            metricsdesc = { ready = "Example" }
        """)
        self.write(CONFIG, """
            rule_files: [alerts.yml]
            scrape_configs:
              - job_name: node
                static_configs:
                  - targets: ["lab.invalid:1111"]
                    labels: {instance: test}
              - job_name: oracle
                static_configs:
                  - targets: ["lab.invalid:2222"]
                    labels: {instance: test}
        """)
        self.write(RULES, """
            groups:
              - name: demo
                rules:
                  - alert: Example
                    expr: oracledb_ops_example_ready == 0
                    labels: {severity: warning}
                    annotations: {runbook: docs/runbooks/example.md}
        """)
        self.write(TESTS, """
            rule_files: [../alerts.yml]
            tests:
              - alert_rule_test:
                  - alertname: Example
                    eval_time: 1m
                    exp_alerts: []
                  - alertname: Example
                    eval_time: 2m
                    exp_alerts:
                      - exp_labels: {severity: warning}
                        exp_annotations: {runbook: docs/runbooks/example.md}
        """)

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def replace(self, path, old, new):
        text = (self.root / path).read_text(encoding="utf-8")
        self.assertIn(old, text)
        self.write(path, text.replace(old, new, 1))

    def check(self, status, *messages):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = checker.main(self.root)
        self.assertEqual(result, status, output.getvalue())
        for message in messages:
            self.assertIn(message, output.getvalue())

    def test_valid_custom_ports(self):
        self.check(0, "PASS")

    def test_port_and_join_drift_reported_together(self):
        self.replace(CONFIG, ":1111", ":9191")
        self.replace(CONFIG, "instance: test", "instance: other")
        self.check(1, "node_exporter_port", "HugePagesNotInUse")

    def test_different_hosts(self):
        self.replace(CONFIG, "lab.invalid", "other.invalid")
        self.check(1, "same lab host")

    def test_missing_instance(self):
        self.replace(CONFIG, "instance: test", "other: test")
        self.check(1, "node: missing static instance")

    def test_port_collision_even_when_targets_match(self):
        self.replace(CONFIG, ":2222", ":1111")
        self.replace(checker.INVENTORY, "2222", "1111")
        self.check(1, "distinct exporter ports")

    def test_duplicate_job_and_missing_job(self):
        self.replace(CONFIG, "job_name: node", "job_name: oracle")
        self.check(1, "oracle: expected exactly one", "node: expected exactly one")

    def test_rule_file_drift(self):
        self.replace(CONFIG, "alerts.yml", "other.yml")
        self.replace(TESTS, "../alerts.yml", "alerts.yml")
        self.check(1, "prometheus.yml:", "alerts_test.yml:")

    def test_renamed_metric(self):
        self.replace(checker.METRICS, "ready", "renamed")
        self.check(1, "Example: oracledb_ops_example_ready missing")

    def test_missing_runbook_and_stale_expectations(self):
        self.replace(RULES, "example.md", "missing.md")
        self.replace(TESTS, "warning", "critical")
        self.check(1, "unknown runbook", "expected runbook", "expected severity")

    def test_unknown_alert_does_not_count_as_quiet(self):
        self.replace(TESTS, "alertname: Example", "alertname: Typo")
        self.check(1, "unknown alert", "Example: missing quiet")

    def test_no_firing_case(self):
        data = yaml.safe_load((self.root / TESTS).read_text(encoding="utf-8"))
        data["tests"][0]["alert_rule_test"].pop()
        self.write(TESTS, yaml.safe_dump(data))
        self.check(1, "Example: missing firing")

    def test_duplicate_rule(self):
        data = yaml.safe_load((self.root / RULES).read_text(encoding="utf-8"))
        data["groups"] *= 2
        self.write(RULES, yaml.safe_dump(data))
        self.check(1, "Example: duplicate alert")

    def test_null_expectation_is_not_a_quiet_case(self):
        self.replace(TESTS, "exp_alerts: []", "exp_alerts: null")
        self.check(1, "exp_alerts: expected a list")

    def test_duplicate_key(self):
        self.replace(CONFIG, "job_name: node", "job_name: node\n                job_name: node")
        self.check(1, "prometheus.yml", "duplicate YAML key")

    def test_malformed_template(self):
        self.write(checker.METRICS, "[[metric")
        self.check(1, "custom-metrics.toml.j2")

    def test_unsafe_yaml_tag_is_rejected(self):
        self.write(CONFIG, "!!python/tuple [example]")
        self.check(1, "prometheus.yml", "constructor")
