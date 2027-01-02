"""Audit the mapping independently of Docker. Never write to the course."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import uuid

import yaml
import reconciliation
import fundamentals
import storage
from runner import suite
from distributed import EXPERIMENTS
from cluster import distributed_suite
from topology import PROFILES
from perf_lab import BUDGETS, performance_suite
import operations
import workload
import perf_storage

PERFORMANCE = {fn.__name__: fn for fn in (
    workload.metrics, workload.dashboard, workload.history, workload.threads,
    workload.cpu, workload.limits, workload.processes, workload.spill,
    perf_storage.policy, perf_storage.space, perf_storage.tiering)}


GROUPS = {
    "fundamentals": [fundamentals.columns, fundamentals.queries, fundamentals.ports],
    "storage": [storage.parts, storage.ordering, storage.pruning, storage.batching,
                storage.merges, storage.replacement, storage.update, storage.delete],
}
TESTS = {test.__name__: test for group in GROUPS.values() for test in group}


ROOT = Path(__file__).resolve().parent
COURSE = ROOT.parents[1] / "courses/clickhouse"


def fingerprint(data):
    return reconciliation.canonical({k: v for k, v in data.items() if k != "reviewed"})


def course_entries(course):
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
            items[key] = value
    return items


def inventory(course):
    return {key: fingerprint(value) for key, value in course_entries(course).items()}


def audit(items, plan):
    experiments = {}
    for exp in plan["experiments"]:
        name = exp["id"]
        if name in experiments or not exp["check"].strip() or exp["lab"] not in (
                "single", "distributed", "integration", "recovery", "performance"):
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
        if not isinstance(ids, list) or len(set(ids)) != len(ids) or set(ids) - experiments.keys():
            raise ValueError(f"Duplicate or unknown experiment for {key}")
        optional = item.get("supplementary", [])
        urls = item.get("supporting_sources", [])
        if (not isinstance(optional, list) or len(set(optional)) != len(optional)
                or set(optional) - experiments.keys() or set(optional).intersection(ids)):
            raise ValueError(f"Invalid supplementary links for {key}")
        if (not isinstance(urls, list) or len(set(urls)) != len(urls) or not all(
                isinstance(u, str) and u.startswith("https://clickhouse.com/docs/") for u in urls)):
            raise ValueError(f"Invalid supporting sources for {key}")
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke", action="store_true")
    suites = ["all", *GROUPS, "distributed", "performance", "operations", *operations.GROUPS]
    mode.add_argument("--run", nargs="?", const="all", choices=suites,
                      help="Default and all run the original single-node suite. Select other labs explicitly.")
    mode.add_argument("--experiment", choices=sorted({**TESTS, **EXPERIMENTS, **PERFORMANCE, **operations.CASES}))
    parser.add_argument("--profile", choices=sorted(set(PROFILES) & set(BUDGETS)),
                        help="Distributed, performance or operations limits (default lightweight)")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    distributed = args.run == "distributed" or args.experiment in EXPERIMENTS
    performance = args.run == "performance" or args.experiment in PERFORMANCE
    ops = (args.run == "operations" or args.run in operations.GROUPS
           or args.experiment in operations.CASES)
    if ops and args.keep:
        parser.error("Operations requires teardown between cases. Omit --keep.")
    if args.profile and not (distributed or performance or ops):
        parser.error("--profile requires a distributed, performance or operations run or experiment")
    if args.keep and not (args.run or args.experiment):
        parser.error("--keep requires --run or --experiment")
    target = ROOT / "reports"
    target.mkdir(exist_ok=True)
    for ext in ("json", "md"):
        (target / ("coverage." + ext)).unlink(missing_ok=True)
    if (args.run or args.experiment) and not (distributed or performance or ops):
        for ext in ("json", "md"):
            (target / ("results." + ext)).unlink(missing_ok=True)
    plan = yaml.safe_load((ROOT / "coverage.yaml").read_text())
    rows = audit(inventory(COURSE), plan)
    stale = sum(r["status"] == "stale" for r in rows)
    if rows and not stale:
        reconciliation.verify_transition(rows, course_entries(COURSE))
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
                 "", "Course review is independent of lab completion.", "",
                 "| ID | Method | Required | Supplementary | Status |", "| --- | --- | --- | --- | --- |"]
        for row in rows:
            lines.append("| {} | {} | {} | {} | {} |".format(
                row["id"], row["method"], ", ".join(row["experiments"]),
                ", ".join(row.get("supplementary", [])), row["status"]))
        (target / "coverage.md").write_text("\n".join(lines) + "\n")
    if stale:
        raise SystemExit("Changed content requires a new review. See reports/coverage.md.")

    if ops:
        expected = {t["id"] for t in plan["experiments"]} - (
            TESTS.keys() | EXPERIMENTS.keys() | PERFORMANCE.keys())
        if expected != operations.CASES.keys():
            raise ValueError("Operations experiments and coverage plan disagree")
        selected = ({args.experiment: operations.CASES[args.experiment]} if args.experiment
                    else operations.GROUPS.get(args.run, operations.CASES))
        operations.operations_suite(selected, rows, args.profile or "lightweight")
    elif distributed or performance:
        group, registry, run = (("performance", PERFORMANCE, performance_suite) if performance
                                else ("distributed", EXPERIMENTS, distributed_suite))
        expected = {t["id"] for t in plan["experiments"] if t["lab"] == group}
        if set(registry) != expected:
            raise ValueError(f"{group} experiments and coverage plan disagree")
        cases = {args.experiment: registry[args.experiment]} if args.experiment else registry
        run(cases, rows, args.profile or "lightweight", args.keep)
    elif args.run or args.experiment:
        selected = ([TESTS[args.experiment]] if args.experiment
                    else GROUPS.get(args.run, list(TESTS.values())))
        suite(selected, rows, args.keep)


if __name__ == "__main__":
    main()
