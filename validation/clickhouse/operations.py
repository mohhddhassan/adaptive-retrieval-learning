"""Sequential operations runner. All cases are opt-in, including individual retries."""
from contextlib import contextmanager
import json
import time
import uuid

import ops_access as access
import ops_integrations as integrations
import ops_recovery as recovery
import ops_upgrades as upgrades
from ops_environment import UPGRADES, budget
from ops_lab import OpsLab, preflight
from runner import Inconclusive, ROOT, write
from topology import IMAGE

GROUPS = {
    "access": {"roles": access.roles, "quotas": access.quotas, "grants": access.grants,
               "policies": access.policies, "async": access.asynchronous},
    "postgres": {"postgres": integrations.postgres},
    "object-storage": {"s3": integrations.s3, "queue": integrations.queue},
    "streaming": {"kafka": integrations.kafka},
    "recovery": {"backup": recovery.backup, "restore": recovery.restore},
    "upgrades": {"config": recovery.config, "versions": recovery.versions,
                 "rolling": upgrades.rolling, "mismatch": upgrades.mismatch},
}
CASES = {name: test for group in GROUPS.values() for name, test in group.items()}


@contextmanager
def exclusive(parent):
    import fcntl
    parent.mkdir(parents=True, exist_ok=True)
    with (parent / ".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("An operations run is already active in this checkout") from None
        yield


def save(report, target, passwords):
    text = json.dumps(report)
    for password in passwords:
        text = text.replace(password, "[redacted]")
    safe = json.loads(text)
    safe["not_run"] = safe["planned"][len(safe["results"]):]
    lines = ["# Operations results", "", safe["project"] + " | " + safe["profile"], "",
             "| Group | Case | Status | Recovery | Cleanup | Seconds |",
             "| --- | --- | --- | --- | --- | ---: |"]
    for r in safe["results"]:
        lines.append(f"| {r['group']} | {r['id']} | {r['status']} | {r['recovery']} | "
                     f"{r['cleanup']} | {r.get('seconds', '')} |")
    lines += ["", "Not run: " + (", ".join(safe["not_run"]) or "none"), "",
              "Cleanup: " + safe["cleanup"], "", safe.get("error", "")]
    for r in safe["results"]:
        for k in ("reason", "recovery_error", "cleanup_error"):
            if k in r:
                lines += ["", f"## {r['id']} {k}", "", r[k]]
    # Replace complete files so a partial write cannot truncate the last checkpoint.
    staging = target / ".checkpoint"
    staging.mkdir(exist_ok=True)
    write(safe, staging)
    (staging / "summary.md").write_text("\n".join(lines) + "\n")
    for name in ("results.json", "results.md", "summary.md"):
        (staging / name).replace(target / name)


def run_case(lab, test, row, platform):
    start = time.monotonic()
    attempted = started = False
    try:
        images = {service["image"] for service in lab.services.values()}
        if lab.case in UPGRADES:
            images.add(IMAGE)
        for image in sorted(images):
            lab.prepare_image(image, platform)
        attempted = True
        lab.start()
        started = True
        test(lab)
        row["status"] = "passed"
    except BaseException as exc:
        row["reason"] = str(exc) or type(exc).__name__
        if isinstance(exc, AssertionError):
            row["status"] = "failed"
        elif isinstance(exc, Inconclusive):
            row["status"] = "inconclusive"
        if not isinstance(exc, Exception):
            raise
    finally:
        try:
            if started:
                row["recovery"] = "failed"
                try:
                    lab.db = "default"
                    lab.sample(lab.healthy())
                    row["recovery"] = "passed"
                except Exception as exc:
                    row.update(status="error", recovery_error=str(exc))
        finally:
            if attempted:
                row["cleanup"] = "failed"
                try:
                    lab.cleanup()
                    row["cleanup"] = "done"
                except Exception as exc:
                    row.update(status="error", cleanup_error=str(exc))
            row["seconds"] = round(time.monotonic() - start, 3)


def operations_suite(cases, rows, profile, root=ROOT):
    parent = root / "reports" / "operations"
    project = "arl-ops-" + uuid.uuid4().hex[:12]
    with exclusive(parent):
        target = parent / project
        target.mkdir()
        print("Project", project, "Profile", profile, "Evidence", target, flush=True)
        labs = {}
        for name in cases:
            directory = target / name
            directory.mkdir()
            labs[name] = OpsLab(directory, name, profile, project + "-" + name)
        passwords = [lab.password for lab in labs.values()]
        limits = {k: budget(v.config) for k, v in labs.items()}
        report = dict(project=project, profile=profile, limits=limits, planned=list(cases),
                      results=[], cleanup="not started")
        try:
            report["preflight"] = preflight(target, list(limits.values()), profile)
            for name, test in cases.items():
                lab = labs[name]
                group = next(g for g, members in GROUPS.items() if name in members)
                print("Running", group, name, flush=True)
                row = dict(id=name, group=group, project=lab.project, status="error",
                           recovery="not started", cleanup="not started", events=lab.events,
                           items=[r["id"] for r in rows if name in r["experiments"]])
                report["results"].append(row)
                report["cleanup"] = "pending"
                try:
                    run_case(lab, test, row, report["preflight"]["platform"])
                finally:
                    report["cleanup"] = row["cleanup"]
                    save(report, target, passwords)
                print(name, row["status"], "Recovery", row["recovery"], "Cleanup", row["cleanup"], flush=True)
                if row["recovery"] != "passed" or row["cleanup"] != "done":
                    break
        except BaseException as exc:
            report["error"] = str(exc) or type(exc).__name__
            save(report, target, passwords)
            if not isinstance(exc, Exception):
                raise
            raise SystemExit(f"Operations stopped. Inspect {target / 'summary.md'}") from None
        if len(report["results"]) != len(cases) or any(
                r["status"] != "passed" or r["cleanup"] != "done" or r["recovery"] != "passed"
                for r in report["results"]):
            raise SystemExit(f"Inspect {target / 'summary.md'}")
        print(f"{len(cases)} operations experiments passed. Cleanup done.")
