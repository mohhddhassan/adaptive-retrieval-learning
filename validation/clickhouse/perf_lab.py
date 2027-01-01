"""One disposable performance server with separate, bounded test disks."""
from dataclasses import asdict, dataclass
import json
import math
import re
import shlex
import shutil
import statistics
import time
import uuid
from xml.etree import ElementTree as ET

import yaml

from cluster import CommandError, checked, invoke, poll
from runner import Inconclusive, Lab, ROOT, write
from topology import IMAGE, VERSION

MIB = 1 << 20
GIB = 1 << 30


@dataclass(frozen=True)
class Budget:
    ram_gib: int
    cpus: int
    rows: int
    clients: int
    hot_mib: int
    cold_mib: int
    query_mib: int
    spill_mib: int
    recommended_free_gib: int


BUDGETS = {
    "lightweight": Budget(3, 2, 1_000_000, 2, 128, 256, 64, 24, 10),
    "standard": Budget(6, 4, 10_000_000, 4, 256, 512, 128, 48, 15),
}


def render(directory, budget):
    root = ET.Element("clickhouse")
    for key, value in {
        "max_server_memory_usage": budget.ram_gib * GIB * 2 // 3,
        "mark_cache_size": 64 * MIB, "uncompressed_cache_size": 16 * MIB,
    }.items():
        ET.SubElement(root, key).text = str(value)
    for log in ("query_log", "metric_log", "asynchronous_metric_log", "part_log"):
        section = ET.SubElement(root, log)
        ET.SubElement(section, "flush_interval_milliseconds").text = "1000"
    storage = ET.SubElement(root, "storage_configuration")
    disks = ET.SubElement(storage, "disks")
    for name in ("hot", "cold"):
        disk = ET.SubElement(disks, name)
        ET.SubElement(disk, "path").text = f"/arl-{name}/"
    policies = ET.SubElement(storage, "policies")
    for name in ("hot_cold", "limited", "deferred"):
        policy = ET.SubElement(policies, name)
        volumes = ET.SubElement(policy, "volumes")
        for disk in ("hot", "cold"):
            volume = ET.SubElement(volumes, disk)
            ET.SubElement(volume, "disk").text = disk
            if disk == "cold":
                if name == "limited":
                    ET.SubElement(volume, "max_data_part_size_bytes").text = str(MIB)
                ET.SubElement(volume, "perform_ttl_move_on_insert").text = (
                    "0" if name == "deferred" else "1")
        ET.SubElement(policy, "move_factor").text = "0.10"
    ET.indent(root)
    config = directory / "performance.xml"
    ET.ElementTree(root).write(config, encoding="utf-8")
    config.chmod(0o644)
    service = dict(
        image=IMAGE, cpus=budget.cpus, mem_limit=f"{budget.ram_gib}g",
        networks=["lab"], volumes=["store:/var/lib/clickhouse", "logs:/var/log/clickhouse-server",
                                  "./performance.xml:/etc/clickhouse-server/config.d/zzz-arl.xml:ro"],
        tmpfs=[f"/arl-hot:size={budget.hot_mib}m,mode=1777",
               f"/arl-cold:size={budget.cold_mib}m,mode=1777"],
        healthcheck=dict(test=["CMD", "clickhouse-client", "--query", "SELECT 1"],
                         interval="3s", timeout="5s", retries=35),
        logging={"driver": "json-file", "options": {"max-size": "5m", "max-file": "2"}})
    path = directory / "compose.yaml"
    path.write_text(yaml.safe_dump(dict(services={"single": service},
                                       networks={"lab": {"internal": True}},
                                       volumes={"store": {}, "logs": {}}), sort_keys=False))
    return path


def check_mount(name, mib, mounts, stats):
    path = "/arl-" + name
    entries = [line for line in mounts.splitlines()
               if len(line.split()) > 5 and line.split()[4] == path]
    kind, block, total, free = stats.split()
    if (len(entries) != 1 or " - tmpfs " not in entries[0] or kind != "tmpfs"
            or int(block) * int(total) != mib * MIB or not 0 <= int(free) <= int(total)):
        raise RuntimeError(f"Refusing disk experiment on unverified mount {path}")
    return int(free) * int(block)


def summary(records):
    durations = sorted(r["ms"] for r in records)
    span = max(r["finish"] for r in records) - min(r["start"] for r in records)
    return dict(samples=len(records), median_ms=statistics.median(durations),
                p95_ms=durations[math.ceil(0.95 * len(records)) - 1],
                cpu_us=sum(r["cpu"] for r in records),
                rows=sum(r["rows"] for r in records), bytes=sum(r["bytes"] for r in records),
                peak_query_bytes=max(r["memory"] for r in records),
                peak_threads=max(r["threads"] for r in records),
                window_qps=round(len(records) * 1_000_000 / span, 3) if span > 0 else None)


class PerformanceLab(Lab):
    def __init__(self, profile, root=ROOT):
        self.budget = BUDGETS[profile]
        self.project = "arl-perf-" + uuid.uuid4().hex[:12]
        self.target = root / "reports" / "performance" / self.project
        self.target.mkdir(parents=True)
        config = render(self.target, self.budget)
        self.base = ["docker", "compose", "-p", self.project, "-f", str(config)]
        self.events, self.db = [], "default"

    def compose(self, *args, timeout=120):
        self.events.append(dict(compose=list(args)))
        return checked(*self.base, *args, timeout=timeout)

    def command(self, *args, timeout=30):
        return checked(*self.base, "exec", "-T", "single", *args, timeout=timeout)

    def sql(self, query, *, reject=None, query_id=None, timeout=90):
        args = ["clickhouse-client", "--format", "TSVRaw", "--database", self.db,
                "--async_insert=0", "--log_queries=1", "--log_profile_events=1",
                "--max_threads=2", "--use_query_cache=0"]
        event = {"sql": query}
        if query_id:
            args.extend(["--query_id", query_id])
            event["query_id"] = query_id
        self.events.append(event)
        result = invoke(*self.base, "exec", "-T", "single", *args, "--query", query, timeout=timeout)
        event["observed"] = result.stdout.strip()
        if result.returncode:
            event["error"] = result.stderr[:2400]
            codes = re.findall(r"\(([A-Z][A-Z_0-9]+)\)", result.stderr)
            if (reject and "Received exception from server" in result.stderr
                    and codes and codes[0] == reject):
                event["expected_error"] = reject
                return reject
            raise CommandError(event["error"])
        if reject:
            raise AssertionError(f"Expected {reject}, query succeeded")
        return event["observed"]

    def token(self, name):
        return f"{self.project}-{self.db}-{name}"

    def http(self, path):
        request = f"GET /{path} HTTP/1.0\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        response = self.command("timeout", "10", "bash", "-c",
                                'exec 3<>/dev/tcp/127.0.0.1/8123 || exit 2; printf "%s" "$1" >&3; cat <&3',
                                "http", request)
        self.events.append(dict(path="/" + path, response=response[:500]))
        self.expect(path + " HTTP status", response.splitlines()[0].split()[1], "200")
        return response

    def disks(self):
        mounts = self.command("cat", "/proc/self/mountinfo")
        capacities = {}
        for name, mib in (("hot", self.budget.hot_mib), ("cold", self.budget.cold_mib)):
            stats = self.command("stat", "-f", "-c", "%T %S %b %a", "/arl-" + name)
            capacities[name] = check_mount(name, mib, mounts, stats)
        self.events.append(dict(tmpfs_free_bytes=capacities))
        layout = self.sql("""SELECT name, path, total_space FROM system.disks
WHERE name IN ('hot', 'cold') ORDER BY name""")
        self.expect("bounded disks", layout, f"cold\t/arl-cold/\t{self.budget.cold_mib*MIB}\n"
                    f"hot\t/arl-hot/\t{self.budget.hot_mib*MIB}")
        return capacities

    def stats(self):
        sample = checked("docker", "stats", "--no-stream", "--format", "{{json .}}", self.cid)
        self.events.append(dict(container=json.loads(sample)))

    def health(self):
        poll("ClickHouse startup", lambda: self.sql("SELECT version()") == VERSION, 75)
        self.disks()

    def records(self, names):
        ids = {self.token(n): n for n in names}
        self.sql("SYSTEM FLUSH LOGS")
        quoted = ", ".join(f"'{k}'" for k in ids)
        rows = self.sql(f"""SELECT query_id, query_duration_ms, read_rows, read_bytes, memory_usage,
peak_threads_usage, ProfileEvents['UserTimeMicroseconds'] + ProfileEvents['SystemTimeMicroseconds'],
toUnixTimestamp64Micro(query_start_time_microseconds), toUnixTimestamp64Micro(event_time_microseconds),
normalized_query_hash, ProfileEvents['ExternalAggregationWritePart'],
ProfileEvents['ExternalAggregationCompressedBytes'], ProfileEvents['ExternalProcessingCompressedBytesTotal']
FROM system.query_log WHERE type='QueryFinish' AND is_initial_query=1
AND query_id IN ({quoted}) ORDER BY query_id""")
        parsed = {}
        for line in rows.splitlines():
            token, *values = line.split("\t")
            if token not in ids or ids[token] in parsed:
                raise AssertionError("Unexpected or duplicate query log entry")
            fields = ("ms", "rows", "bytes", "memory", "threads", "cpu", "start", "finish",
                      "hash", "spill_parts", "spill_bytes", "external_bytes")
            parsed[ids[token]] = dict(zip(fields, map(int, values), strict=True))
        if len(parsed) != len(ids):
            raise Inconclusive("Missing completed query IDs in system.query_log")
        return parsed


def save(report, target):
    write(report, target)
    lines = ["# Performance summary", "", f"Run {report['project']} ({report['profile']})", "",
             "| Experiment | Status | Seconds | Recovery |",
             "| --- | --- | ---: | --- |"]
    for row in report["results"]:
        lines.append(f"| {row['id']} | {row['status']} | {row['seconds']} | {row['recovery']} |")
    lines += ["", "## Workload windows", "",
              "| Case | Window | N | Median ms | P95 ms | CPU us | Rows | Bytes | Peak bytes | Threads | QPS |",
              "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for row in report["results"]:
        for event in row["events"]:
            if "window" in event:
                cells = [row["id"], event["window"]] + [event[k] for k in (
                    "samples", "median_ms", "p95_ms", "cpu_us", "rows", "bytes",
                    "peak_query_bytes", "peak_threads", "window_qps")]
                lines.append("| " + " | ".join(map(str, cells)) + " |")
    lines += ["", "QPS uses the first start through last finish, including gaps between clients.",
              "CPU is summed. Peak memory and thread counts are per-query maxima.", ""]
    for row in report["results"]:
        lines += ["## " + row["id"], "", row.get("reason", ""), row.get("recovery_error", "")]
        for event in row["events"]:
            if any(key in event for key in ("finding", "container", "expected_error")):
                lines += ["", "```json", json.dumps(event, indent=2), "```"]
    lines += ["", "Cleanup " + report.get("cleanup", "pending"), ""]
    (target / "summary.md").write_text("\n".join(lines))


def run_case(lab, name, test, rows):
    lab.events = []
    row = dict(id=name, events=lab.events, status="error", recovery="pending",
               items=[r["id"] for r in rows if name in r["experiments"]])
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
        lab.db = "default"
        try:
            lab.health()
            lab.stats()
            row["recovery"] = "passed"
        except Exception as exc:
            row.update(status="error", recovery="failed", recovery_error=str(exc))
        row["seconds"] = round(time.monotonic() - start, 3)
    return row


def performance_suite(tests, rows, profile, keep):
    if not shutil.which("docker"):
        raise SystemExit("Docker CLI unavailable. Use a local Docker Engine with Compose v2.")
    lab = PerformanceLab(profile)
    free = shutil.disk_usage(lab.target).free
    report = dict(project=lab.project, profile=profile, limits=asdict(lab.budget),
                  host_free_bytes=free, setup="error", setup_events=lab.events,
                  planned=list(tests), results=[])
    print("Project", lab.project, "Profile", profile, "Evidence", lab.target, flush=True)
    if free < lab.budget.recommended_free_gib * GIB:
        print("Low host disk space. Recommended free GiB:", lab.budget.recommended_free_gib, flush=True)
    started = False
    try:
        lab.compose("config", "--quiet")
        started = True
        lab.compose("up", "-d", "--wait", "--wait-timeout", "135", timeout=360)
        lab.cid = lab.compose("ps", "-q", "single")
        details = json.loads(checked("docker", "inspect", "--format", "{{json .HostConfig}}", lab.cid))
        lab.expect("memory limit", details["Memory"], lab.budget.ram_gib * GIB)
        lab.expect("CPU limit", details["NanoCpus"], lab.budget.cpus * 10**9)
        report["image_id"] = checked("docker", "inspect", "--format", "{{.Image}}", lab.cid)
        report["version"] = lab.sql("SELECT version()")
        lab.expect("pinned version", report["version"], VERSION)
        lab.health()
        lab.stats()
        report["setup"] = "passed"
        for name, test in tests.items():
            print("Running", name, flush=True)
            row = run_case(lab, name, test, rows)
            report["results"].append(row)
            print(name, row["status"], row.get("reason", ""), row.get("recovery_error", ""), flush=True)
            save(report, lab.target)
            if row["recovery"] != "passed":
                break
    except BaseException as exc:
        report["error"] = repr(exc)
        raise
    finally:
        lab.events = report["cleanup_events"] = []
        report["not_run"] = list(tests)[len(report["results"]):]
        report["cleanup"] = "not started"
        try:
            if started and (report["setup"] != "passed" or any(
                    r["status"] != "passed" for r in report["results"])):
                try:
                    log = invoke(*lab.base, "logs", "--no-color", "--tail", "50", timeout=20)
                    (lab.target / "server.log").write_text(log.stdout + log.stderr)
                except Exception as exc:
                    report["log_error"] = str(exc)
            if started and keep:
                report["cleanup"] = "kept"
                print("Cleanup", shlex.join([*lab.base, "down", "--volumes"]))
            elif started:
                report["cleanup"] = "failed"
                lab.compose("down", "--volumes", timeout=180)
                report["cleanup"] = "done"
        finally:
            save(report, lab.target)
    if report["not_run"] or any(r["status"] != "passed" for r in report["results"]):
        raise SystemExit(f"Inspect {lab.target / 'results.md'}")
    print(f"{len(tests)} performance experiments passed. Cleanup {report['cleanup']}.")
