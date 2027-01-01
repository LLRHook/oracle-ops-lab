"""Check the single-node lab's monitoring wiring without rendering or running it."""

import re
import sys
import tomllib
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
PROM = Path("monitoring/prometheus")
INVENTORY = Path("ansible/inventory/group_vars/all.yml")
METRICS = Path("ansible/roles/monitoring/templates/custom-metrics.toml.j2")


class LabLoader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """Do not silently discard earlier keys in edited YAML."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"duplicate YAML key near line {node.start_mark.line + 1}")
        return mapping


def load(root, path):
    try:
        text = (root / path).read_text(encoding="utf-8")
        # The template's only Jinja expression is in a TOML comment.
        data = tomllib.loads(text) if path == METRICS else yaml.load(text, Loader=LabLoader)
        if not isinstance(data, dict):
            raise ValueError("expected a mapping")
        return data
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def entries(obj, key):
    rows = obj.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"{key}: expected a list of mappings")
    return rows


def check_scrapes(config, inventory, errors):
    jobs = entries(config, "scrape_configs")
    instances = set()
    hosts = set()
    for name, var in (("node", "node_exporter_port"), ("oracle", "oracledb_exporter_port")):
        matches = [job for job in jobs if job.get("job_name") == name]
        if len(matches) != 1:
            errors.append(f"{name}: expected exactly one scrape job")
            continue
        groups = entries(matches[0], "static_configs")
        if len(groups) != 1:
            errors.append(f"{name}: expected one static target group")
            continue
        group = groups[0]
        targets = group.get("targets")
        port = inventory.get(var)
        if type(port) is not int or not 1 <= port <= 65535:
            errors.append(f"{var}: expected a port in 1..65535")
        elif (
            not isinstance(targets, list)
            or len(targets) != 1
            or not isinstance(targets[0], str)
            or not re.fullmatch(rf"[^:/\s]+:{port}", targets[0])
        ):
            errors.append(f"{name}: expected one host:{port} target matching {var}")
        else:
            hosts.add(targets[0].split(":")[0])
        instance = group.get("labels", {}).get("instance")
        if not isinstance(instance, str) or not instance.strip():
            errors.append(f"{name}: missing static instance label")
        else:
            instances.add(instance)
    if len(hosts) > 1:
        errors.append("node and oracle must target the same lab host")
    if len(instances) > 1:
        errors.append("node and oracle must share instance for the HugePagesNotInUse join")
    if inventory.get("node_exporter_port") == inventory.get("oracledb_exporter_port"):
        errors.append("node and oracle require distinct exporter ports")


def check_rules(root, rules, metrics, errors):
    published = {
        f"oracledb_{metric['context']}_{field}"
        for metric in entries(metrics, "metric")
        for field in metric["metricsdesc"].keys()
    }
    runbooks = {
        f"docs/runbooks/{p.name}"
        for p in (root / "docs/runbooks").glob("*.md")
        if p.is_file()
    }
    alerts = {}
    for group in entries(rules, "groups"):
        for rule in entries(group, "rules"):
            name = rule["alert"]
            if not isinstance(name, str) or not name.strip():
                raise ValueError("alerts.yml: expected a nonempty alert name")
            if name in alerts:
                errors.append(f"{name}: duplicate alert")
            severity = rule.get("labels", {}).get("severity")
            if severity not in ("warning", "critical"):
                errors.append(f"{name}: expected warning or critical severity")
            book = rule.get("annotations", {}).get("runbook")
            if book not in runbooks and not (name == "NotInArchivelogMode" and book is None):
                errors.append(f"{name}: missing or unknown runbook {book!r}")
            alerts[name] = severity, book
            # Only bare custom metric names in the lab's expressions. Leave PromQL to promtool.
            if not isinstance(rule.get("expr"), str) or not rule["expr"].strip():
                errors.append(f"{name}: missing expression")
                continue
            expr = re.sub(r'"(?:\\.|[^"\\])*"', "", rule["expr"])
            for metric in sorted(set(re.findall(r"\boracledb_ops_\w+", expr)) - published):
                errors.append(f"{name}: {metric} missing from {METRICS.name}")
    if not alerts:
        errors.append("alerts.yml: no alerts")
    return alerts


def check_tests(tests, alerts, errors):
    covered = {name: set() for name in alerts}
    for case in entries(tests, "tests"):
        for check in entries(case, "alert_rule_test"):
            name = check["alertname"]
            if name not in alerts:
                errors.append(f"{name}: test refers to an unknown alert")
                continue
            if not check.get("eval_time"):
                errors.append(f"{name}: missing eval_time")
            expected = entries(check, "exp_alerts")
            covered[name].add("firing" if expected else "quiet")
            severity, book = alerts[name]
            for alert in expected:
                if alert.get("exp_labels", {}).get("severity") != severity:
                    errors.append(f"{name}: expected severity differs from rule")
                if alert.get("exp_annotations", {}).get("runbook") != book:
                    errors.append(f"{name}: expected runbook differs from rule")
    for name, states in covered.items():
        for missing in sorted({"firing", "quiet"} - states):
            errors.append(f"{name}: missing {missing} expectation in alerts_test.yml")


def main(root=ROOT):
    errors = []
    try:
        config = load(root, PROM / "prometheus.yml")
        tests = load(root, PROM / "tests/alerts_test.yml")
        if config.get("rule_files") != ["alerts.yml"]:
            errors.append("prometheus.yml: expected rule_files [alerts.yml]")
        if tests.get("rule_files") != ["../alerts.yml"]:
            errors.append("alerts_test.yml: expected rule_files [../alerts.yml]")
        check_scrapes(config, load(root, INVENTORY), errors)
        alerts = check_rules(root, load(root, PROM / "alerts.yml"), load(root, METRICS), errors)
        check_tests(tests, alerts, errors)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        errors.append(f"invalid monitoring input ({type(exc).__name__}): {exc}")

    if errors:
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(f"PASS: scrape wiring, custom metric names and runbook links. "
          f"All {len(alerts)} alerts have firing and quiet expectations (static check only).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
