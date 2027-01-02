"""Disposable Compose suite. Keep observations separate from assertions."""
import json
import subprocess
import time
import uuid
from pathlib import Path

import yaml

import reconciliation

ROOT = Path(__file__).resolve().parent


class Inconclusive(Exception):
    pass


class Lab:
    def __init__(self):
        self.project = "arl-lab-" + uuid.uuid4().hex[:12]
        self.base = ["docker", "compose", "-f", str(ROOT / "compose.yaml"),
                     "-p", self.project, "--profile", "single"]
        self.events = []

    def call(self, *args, timeout=180):
        return subprocess.check_output(self.base + list(args), text=True,
                                       timeout=timeout).strip()

    def exec(self, *args):
        # Inline INSERT data is complete in --query. Give the client EOF even
        # when the parent process was started in an interactive terminal.
        return subprocess.run(self.base + ["exec", "-T", "single", *args],
                              stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=45)

    def sql(self, query, *, reject=None, query_id=None):
        query = query.strip()
        event = {"sql": query}
        self.events.append(event)
        args = ["clickhouse-client", "--format", "TSVRaw", "--async_insert=0", "--database", self.db]
        if query_id:
            args.extend(["--query_id", query_id])
            event["query_id"] = query_id
        result = self.exec(*args, "--query", query)
        event["observed"] = result.stdout.strip()
        if result.returncode:
            event["error"] = result.stderr[:1500]
            if reject and reject in result.stderr:
                event["expected_error"] = reject
                return
            raise RuntimeError(result.stderr[:1000])
        if reject:
            raise AssertionError("Expected rejection " + reject)
        return event["observed"]

    def expect(self, label, actual, expected):
        self.events.append(dict(check=label, observed=actual, expected=expected))
        if actual != expected:
            raise AssertionError(f"{label}: {actual!r} != {expected!r}")

    def parts(self, table):
        return self.sql(f"""SELECT partition, name, rows, level, active
FROM system.parts WHERE database = currentDatabase() AND table = '{table}'
ORDER BY partition, name""")

    def count(self, table):
        return int(self.sql(f"""SELECT count() FROM system.parts
WHERE database = currentDatabase() AND table = '{table}' AND active"""))


def mapping(rows, name):
    """Bind a result to the audited course items before the experiment runs."""
    hashes = {r["id"]: r["sha256"] for r in rows if name in r["experiments"]}
    optional = sorted(r["id"] for r in rows if name in r.get("supplementary", []))
    binding = dict(experiment=name, required=sorted(hashes), supplementary=optional)
    return dict(items=list(hashes), item_sha256=hashes, plan_version=reconciliation.VERSION,
                experiment_revision=2 if name == "backup" else 1,
                mapping_sha256=reconciliation.canonical(binding))


def write(report, target=None):
    if target is None:
        target = ROOT / "reports"
    lines = ["# ClickHouse experiment evidence", "", str(report["project"]), "",
             "```json", json.dumps({k: v for k, v in report.items() if k != "results"},
                                   indent=2), "```", ""]
    for row in report["results"]:
        lines += ["## " + row["id"] + " | " + row["status"], "",
                  ", ".join(row["items"]), "", row.get("reason", ""), ""]
        if "recovery" in row:
            lines += ["Recovery " + row["recovery"], row.get("recovery_error", ""), ""]
        for event in row["events"]:
            if "sql" in event:
                if "node" in event:
                    lines += ["**" + event["node"] + "**", ""]
                lines += ["```sql", event["sql"], "```"]
            lines += ["```text", json.dumps({k: v for k, v in event.items() if k != "sql"}),
                      "```", ""]
    (target / "results.md").write_text("\n".join(lines))
    (target / "results.json").write_text(json.dumps(report, indent=2) + "\n")


def suite(tests, rows, keep):
    lab = Lab()
    report = dict(project=lab.project, results=[], setup="error")
    print("Project", lab.project, flush=True)
    try:
        lab.call("config", "--quiet")
        lab.call("up", "-d", "--wait", "--wait-timeout", "120", "single", timeout=300)
        lab.db = "default"
        report["version"] = lab.sql("SELECT version()")
        report["image_id"] = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.Image}}", lab.call("ps", "-q", "single")],
            text=True, timeout=15).strip()
        image = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["single"]["image"]
        lab.expect("version", report["version"], image.split(":")[-1])
        report["setup"] = "passed"
        for test in tests:
            name = test.__name__
            lab.events = []
            row = dict(id=name, status="error", events=lab.events,
                       **mapping(rows, name))
            report["results"].append(row)
            start = time.monotonic()
            try:
                lab.db = "default"
                lab.sql("CREATE DATABASE lab_" + name)
                lab.db = "lab_" + name
                test(lab)
                row["status"] = "passed"
            except Exception as exc:
                row["reason"] = str(exc)
                if isinstance(exc, AssertionError):
                    row["status"] = "failed"
                elif isinstance(exc, Inconclusive):
                    row["status"] = "inconclusive"
            finally:
                row["seconds"] = round(time.monotonic() - start, 3)
                print(name, row["status"], row.get("reason", ""), flush=True)
                write(report)
    except Exception as exc:
        report["error"] = str(exc)
        raise
    finally:
        report["cleanup"] = "kept" if keep else "failed"
        try:
            if keep:
                print("Cleanup:", *lab.base, "down --volumes")
            else:
                lab.call("down", "--volumes")
                report["cleanup"] = "done"
        finally:
            write(report)
    if any(r["status"] != "passed" for r in report["results"]):
        raise SystemExit("Inspect reports/results.md")
