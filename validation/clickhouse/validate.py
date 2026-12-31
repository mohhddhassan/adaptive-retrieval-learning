"""Audit the mapping independently of Docker. Never write to the course."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import uuid

import yaml

ROOT = Path(__file__).resolve().parent
COURSE = ROOT.parents[1] / "courses/clickhouse"


def fingerprint(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def inventory(course):
    curriculum = yaml.safe_load((course / "curriculum.yaml").read_text())
    leaves = [leaf["id"] for s in curriculum["sessions"] for t in s["topics"]
              for leaf in t.get("subtopics", [t])]
    expected = {"clickhouse." + leaf for leaf in leaves}
    paths = sorted((course / "content").glob("*.yaml"))
    if len(expected) != len(leaves) or expected != {p.stem for p in paths}:
        raise ValueError("Curriculum and content files disagree")
    items = {}
    for path in paths:
        doc = yaml.safe_load(path.read_text())
        if path.stem != doc["concept"]:
            raise ValueError(f"Wrong concept in {path}")
        entries = [(q["id"], q) for q in doc["questions"]]
        if "learn" in doc:
            entries.append(("lesson", doc["learn"]))
        for suffix, value in entries:
            key = path.stem + "." + suffix
            if key in items:
                raise ValueError(f"Duplicate course item {key}")
            items[key] = fingerprint(value)
    return items


def audit(items, plan):
    experiments = {}
    for exp in plan["experiments"]:
        name = exp["id"]
        if name in experiments or not exp["check"].strip() or exp["lab"] not in (
                "single", "distributed", "integration", "recovery"):
            raise ValueError(f"Invalid experiment {name}")
        experiments[name] = exp
    seen, used = set(), set()
    rows = []
    for item in plan["items"]:
        key = item["id"]
        if key in seen or key not in items:
            raise ValueError(f"Duplicate or unknown mapping {key}")
        seen.add(key)
        ids = item["experiments"]
        if not isinstance(ids, list) or set(ids) - experiments.keys():
            raise ValueError(f"Unknown experiment for {key}")
        used.update(ids)
        if item["method"] not in ("reference", "automated", "experimental") or (
                bool(ids) != (item["method"] != "reference")):
            raise ValueError(f"Invalid method for {key}")
        rows.append({**item, "status": "pending" if items[key] == item["sha256"] else "stale"})
    missing = items.keys() - seen
    unused = experiments.keys() - used
    if missing or unused:
        raise ValueError(f"Missing mappings {sorted(missing)}, unused experiments {sorted(unused)}")
    return rows


def smoke(run=subprocess.check_output):
    project = "arl-lab-" + uuid.uuid4().hex[:12]
    base = ["docker", "compose", "-f", str(ROOT / "compose.yaml"),
            "-p", project, "--profile", "single"]

    def call(*args):
        return run(base + list(args), text=True, timeout=300).strip()

    image = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["single"]["image"]
    call("config", "--quiet")
    try:
        call("up", "-d", "--wait", "--wait-timeout", "120", "single")
        result = call("exec", "-T", "single", "clickhouse-client", "--query",
                      "SELECT version(), sum(number) FROM numbers(10) FORMAT TSV")
        version, total = result.split("\t")
        if version != image.split(":")[-1] or total != "45":
            raise ValueError(f"Unexpected smoke result {result!r}")
        container = call("ps", "-q", "single")
        digest = run(["docker", "inspect", "--format", "{{.Image}}", container],
                     text=True, timeout=20).strip()
        return dict(status="passed", version=version, image_id=digest, sum=int(total))
    finally:
        call("down", "--volumes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    target = ROOT / "reports"
    target.mkdir(exist_ok=True)
    for ext in ("json", "md"):
        (target / ("coverage." + ext)).unlink(missing_ok=True)
    plan = yaml.safe_load((ROOT / "coverage.yaml").read_text())
    rows = audit(inventory(COURSE), plan)
    stale = sum(r["status"] == "stale" for r in rows)
    lessons = sum(r["id"].endswith(".lesson") for r in rows)
    summary = (f"{len(rows)-lessons} questions, {lessons} lessons, "
               f"{len(plan['experiments'])} planned experiments, {stale} stale")
    print(summary, flush=True)
    lab = {"status": "not run"}
    try:
        if args.smoke and not stale:
            lab = {"status": "failed"}
            lab = smoke()
            print(lab)
    finally:
        report = {"summary": summary, "smoke": lab, "items": rows}
        (target / "coverage.json").write_text(json.dumps(report, indent=2) + "\n")
        lines = ["# Course validation", "", summary, "", "Smoke test " + lab["status"],
                 "", "Every item requires documentation and human review.", "",
                 "| ID | Method | Planned checks | Status |", "| --- | --- | --- |"]
        for row in rows:
            lines.append("| {} | {} | {} | {} |".format(
                row["id"], row["method"], ", ".join(row["experiments"]), row["status"]))
        (target / "coverage.md").write_text("\n".join(lines) + "\n")
    if stale:
        raise SystemExit("Changed content requires a new review. See reports/coverage.md.")


if __name__ == "__main__":
    main()
