"""Consolidate explicitly selected local results. Never approve or edit course content."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import tempfile

import yaml

from evidence_checks import ANCHORS, read_run, require
from ops_environment import CLUSTER, PROFILES
import validate
import reconciliation

ROOT = Path(__file__).resolve().parent


def plan():
    coverage = yaml.safe_load((ROOT / "coverage.yaml").read_text())
    entries = validate.course_entries(validate.COURSE)
    hashes = {key: validate.fingerprint(value) for key, value in entries.items()}
    rows = validate.audit(hashes, coverage)
    stale = [r["id"] for r in rows if r["status"] == "stale"]
    require(not stale, f"stale course items {stale}")
    owners = {}
    for suite, cases in (("single", validate.TESTS), ("distributed", validate.EXPERIMENTS),
                         ("performance", validate.PERFORMANCE), ("operations", validate.operations.CASES)):
        for name in cases:
            require(name not in owners, f"duplicate runner for {name}")
            owners[name] = suite
    require({e["id"] for e in coverage["experiments"]} == owners.keys() == ANCHORS.keys(),
            "coverage, experiment registry and evidence checks disagree")
    for experiment in coverage["experiments"]:
        name = experiment["id"]
        lab = owners[name]
        if lab == "operations":
            group = next(key for key, cases in validate.operations.GROUPS.items() if name in cases)
            lab = ("single" if group == "access" else
                   "recovery" if group in ("upgrades", "recovery") else "integration")
        require(experiment["lab"] == lab, f"unexpected lab for {name}")
    for row in rows:
        item = entries[row["id"]]
        sources = item.get("source_urls", [item.get("source_url")])
        require(isinstance(sources, list) and sources and all(
            isinstance(url, str) and url.startswith(("https://", "http://")) for url in sources),
            f"missing sources for {row['id']}")
        sources = list(dict.fromkeys(sources + row.get("supporting_sources", [])))
        row.update(kind=item.get("type", "lesson"), sources=sources)
    reconciliation.verify_transition(rows, entries)
    return rows, owners


def collect(paths, owners, rows):
    transition = reconciliation.transition()
    runs = {}
    for path in paths:
        try:
            run = read_run(path, owners, rows, transition)
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            raise ValueError(f"{path.name} cannot be used ({exc})") from exc
        key = run["project"]
        require(key not in runs or run == runs[key], f"conflicting copies of {key}")
        runs[key] = run
    return [runs[key] for key in sorted(runs)]


def consolidate(rows, owners, runs):
    attempts = defaultdict(list)
    for run in runs:
        for case in run["cases"]:
            attempts[case["id"]].append(dict(project=run["project"], profile=run["profile"],
                                              status=case["status"],
                                              provenance=case.get("provenance", "current")))
    experiments = {}
    for name, suite in sorted(owners.items()):
        history = attempts[name]
        passed = sorted({x["profile"] for x in history
                         if x["status"] == "passed" and x["provenance"] != "archived"})
        missing = sorted(set(PROFILES) - set(passed)) if name in CLUSTER else []
        unsuccessful = any(x["status"] != "passed" for x in history)
        if unsuccessful:
            state = "conflict" if passed else "unsuccessful"
        elif not passed:
            state = "missing"
        else:
            state = "partial" if missing else "collected"
        experiments[name] = dict(suite=suite, evidence=state, passed_profiles=passed,
                                 missing_profiles=missing, attempts=history)

    items = []
    for row in rows:
        names = row["experiments"]
        remaining = [n for n in names if experiments[n]["evidence"] != "collected"]
        if not names:
            state = "reference"
        elif any(experiments[n]["evidence"] in ("conflict", "unsuccessful") for n in names):
            state = "blocked"
        elif not remaining:
            state = "collected"
        elif any(experiments[n]["passed_profiles"] for n in names):
            state = "partial"
        else:
            state = "missing"
        optional = {n: experiments[n]["evidence"] for n in row.get("supplementary", [])}
        items.append(dict(row, evidence=state, remaining=remaining, supplementary_status=optional))

    summary = dict(
        plan_version=reconciliation.VERSION,
        provenance=dict(Counter(a["provenance"] for group in attempts.values() for a in group)),
        supplementary_links=sum(len(i["supplementary_status"]) for i in items),
        reviewed=sum(i["reviewed"] for i in items),
        transitions=dict(Counter(i["transition"] for i in items)),
        experiments=len(experiments),
        with_pass=sum(bool(e["passed_profiles"]) for e in experiments.values()),
        outstanding=[n for n, e in experiments.items() if e["evidence"] != "collected"],
        legacy_cases=sum(c["legacy"] for r in runs for c in r["cases"]),
        items=dict(Counter(item["evidence"] for item in items)),
        sources=len({url for item in items for url in item["sources"]}),
        links=sum(len(i["experiments"]) for i in items),
    )
    return dict(summary=summary, runs=runs, experiments=experiments, items=items)


def headline(report):
    s = report["summary"]
    complete = s["experiments"] - len(s["outstanding"])
    return (f"{complete}/{s['experiments']} experiments complete. "
            f"{s['with_pass']}/{s['experiments']} experiments have passing records. "
            f"{len(s['outstanding'])} missing, incomplete or disputed. "
            f"{s['items'].get('collected', 0)}/{len(report['items'])} items have all required lab records. "
            f"{s['items'].get('reference', 0)} reference only.")


def markdown(report):
    s = report["summary"]
    lines = ["# Curriculum evidence", "", headline(report), "",
             f"Plan v{s['plan_version']} includes {s['sources']} source URLs, {s['links']} required "
             f"and {s['supplementary_links']} supplementary links. {s['reviewed']} items marked reviewed.",
             "Archived observations remain visible and receive no credit. Supplementary links are context only.",
             "Review flags come from the course. Lab coverage reflects only the selected files.", ""]
    if s["legacy_cases"]:
        lines += [f"{s['legacy_cases']} older case records lack item hashes. Check the course revision manually.", ""]
    lines += ["## Selected runs", "", "| Project | Profile | Server target | Passed | SHA-256 of input |",
              "| --- | --- | --- | ---: | --- |"]
    for run in report["runs"]:
        passed = sum(c["status"] == "passed" for c in run["cases"])
        lines.append(f"| {run['project']} | {run['profile']} | {run['version']} | "
                     f"{passed}/{len(run['cases'])} | `{run['sha256']}` |")
    lines += ["", "## Experiments", "", "| Experiment | Evidence | Missing profiles | Attempts |",
              "| --- | --- | --- | --- |"]
    for name, e in report["experiments"].items():
        attempts = ", ".join(a["project"] + " " + a["status"] + " (" + a["provenance"] + ")" for a in e["attempts"])
        lines.append(f"| {name} | {e['evidence']} | {', '.join(e['missing_profiles'])} | {attempts} |")
    lines += ["", "## Scope and observations", ""]
    for run in report["runs"]:
        for case in run["cases"]:
            if "note" in case:
                lines.append(f"- {run['project']} / {case['id']}. {case['note']}")
            if case.get("other_errors"):
                lines.append(f"- {run['project']} / {case['id']}. Inspect {case['other_errors']} "
                             "SQL error events outside declared rejections, including readiness retries.")
    for item in report["items"]:
        if item["scope_note"]:
            lines.append(f"- {item['id']}. {item['scope_note']}")
    lines += ["", "## Review matrix", "",
              "| Item | Type | Reviewed | Transition | Evidence | Required experiments | Supplementary | Outstanding | Sources |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for item in report["items"]:
        links = " ".join(f"[{i}](<{url}>)" for i, url in enumerate(item["sources"], 1))
        optional = ", ".join(f"{n} ({state})" for n, state in item["supplementary_status"].items())
        reviewed = "yes" if item["reviewed"] else "no"
        lines.append(f"| {item['id']} | {item['kind']} | {reviewed} | {item['transition']} | {item['evidence']} | "
                     f"{', '.join(item['experiments'])} | {optional} | {', '.join(item['remaining'])} | {links} |")
    return "\n".join(lines) + "\n"


def save(report, target):
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as temp:
        directory = Path(temp)
        (directory / "verification.json").write_text(json.dumps(report, indent=2) + "\n")
        (directory / "verification.md").write_text(markdown(report))
        for path in directory.iterdir():
            path.replace(target / path.name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="*", help="Selected results.json files from one or more labs")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-plan", action="store_true", help="Check the offline inventory only, no output files")
    mode.add_argument("--require-complete", action="store_true", help="Fail if any lab evidence is outstanding")
    args = parser.parse_args(argv)
    if (args.check_plan and args.files) or (not args.check_plan and not args.files):
        parser.error("Supply results files or use --check-plan alone")
    try:
        rows, owners = plan()
        if args.check_plan:
            print(f"Offline plan checked for {len(rows)} items, {len(owners)} experiments and "
                  f"{sum(len(r['experiments']) for r in rows)} required links, "
                  f"{sum(len(r.get('supplementary', [])) for r in rows)} supplementary. "
                  f"{sum(r['reviewed'] for r in rows)}/{len(rows)} reviewed. No live results evaluated.")
            return
        target = ROOT / "reports"
        outputs = {(target / f"verification.{ext}").resolve() for ext in ("md", "json")}
        require(not any(path.resolve() in outputs for path in args.files), "output selected as input")
        report = consolidate(rows, owners, collect(args.files, owners, rows))
        save(report, target)
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        raise SystemExit(f"Evidence check failed. Previous reports are not current. {exc}") from None
    print(headline(report))
    print(f"{report['summary']['reviewed']}/{len(rows)} course items marked reviewed.")
    counts = report["summary"]["provenance"]
    print("Case records. " + ", ".join(f"{counts.get(k, 0)} {k}" for k in ("reused", "archived", "current")))
    if report["summary"]["outstanding"]:
        print("Outstanding experiments. " + ", ".join(report["summary"]["outstanding"]))
    print("Inspect reports/verification.md and reports/verification.json. No review flags changed.")
    if report["summary"]["legacy_cases"]:
        print("Older records lack item hashes. Confirm their course revision during review.")
    states = {e["evidence"] for e in report["experiments"].values()}
    if states & {"conflict", "unsuccessful"} or (args.require_complete and report["summary"]["outstanding"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
