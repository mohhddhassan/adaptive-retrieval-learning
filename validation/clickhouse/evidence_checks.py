"""Read local lab records without running queries or copying logs into the matrix."""
from dataclasses import asdict
import hashlib
import json
import re

import ops_environment as env
from distributed import guarded_rename
from perf_lab import BUDGETS
from runner import mapping, Inconclusive
from workload import require_memory_scope
from ops_recovery import BLOCKED, RETRY, permission_error
import reconciliation
from topology import IMAGE, KEEPERS, SERVERS, VERSION

# A completed SQL probe and a case-specific assertion distinguish experiment
# evidence from setup, recovery probes and an empty "passed" checkpoint.
ANCHORS = {
    "columns": "logical bytes narrow < wide", "queries": "scans", "ports": "native result",
    "parts": "parts created", "ordering": "stored sequence", "pruning": "leading key prunes more than amount",
    "batching": "unique rows", "merges": "merged parts", "replacement": "consolidated",
    "update": "mutation done", "delete": "after merge",
    "quorum": "live minority", "replicas": "matching checksums", "session": "ch2 rows",
    "writes": "only acknowledged row", "transfer": "missing part", "ddl": "cluster schema, local rows",
    "timeout": "schema arrived", "routing": "logical rows", "forwarding": "ch4 rows",
    "pruning-shards": "rows and shards", "logs": "remote shard logged", "freshness": "stale peer",
    "latency": "consistent result", "topology": "complete strict read", "rename": "stable path",
    "metrics": "SELECT counter advanced", "dashboard": "chart definitions available",
    "history": "new SELECTs counted", "threads": "literal variants share normalized hash",
    "cpu": "dashboard result", "limits": "query and user bytes", "processes": "tracked memory logged",
    "spill": "spilled result matches reference", "policy": "rows after move", "space": "released pressure",
    "tiering": "mixed part remains hot", "roles": "unaffected peer", "quotas": "within independent quota",
    "grants": "delegated read", "policies": "separate reader", "async": "exact accepted IDs",
    "postgres": "refreshed checkpoint", "s3": "local checksum", "queue": "file identities unordered",
    "kafka": "IDs and offsets", "backup": "two completed copies", "restore": "missing dependency identified",
    "config": "new container", "versions": "recovered rows and checksum", "rolling": "all upgraded",
    "mismatch": "version convergence",
}
PREFIX = {"lab": "single", "dist": "distributed", "perf": "performance", "ops": "operations"}
OLD_PORTS = {"clickhouse.networking." + suffix for suffix in ("q1", "q2", "q4")}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def invalid_number(_):
    raise ValueError("non-finite JSON number")


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON field")
    return obj


def image_id(value):
    require(isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value),
            "missing or invalid image ID")
    return value


def assertions(events):
    require(isinstance(events, list) and all(isinstance(e, dict) for e in events), "invalid events")
    checks = [e for e in events if "check" in e]
    for event in checks:
        require(isinstance(event["check"], str) and event["check"].strip()
                and event.get("expected") is not None and event.get("observed") is not None
                and json.dumps(event["expected"], sort_keys=True) == json.dumps(event["observed"], sort_keys=True),
                "missing or conflicting assertion")
    return checks


def cluster_evidence(name, profile, events, limits):
    size = 2 if profile == "lightweight" else 3
    nodes = set(SERVERS[:size])
    snapshots = [e["replica_versions"] for e in events if "replica_versions" in e]
    require(limits["containers"] == (3 if size == 2 else 6)
            and snapshots and all(set(s) == nodes for s in snapshots)
            and {env.PREVIOUS.split(":")[-1], VERSION} == set(snapshots[0].values())
            and set(snapshots[-1].values()) == {VERSION}, "missing mixed or converged topology")
    if name == "mismatch":
        phases = [e["rollout"] for e in events if "rollout" in e]
        require(phases == ["paused", "resumed after queue drain and exact reconciliation"]
                and any(e.get("parts_disconnected") == "ch1" for e in events)
                and any(e.get("parts_reconnected") == "ch1" for e in events), "missing transfer recovery")
        pause, resume = [i for i, e in enumerate(events) if "rollout" in e]
        require(any(e.get("parts_disconnected") == "ch1" for e in events[:pause])
                and any(e.get("parts_reconnected") == "ch1" for e in events[pause+1:resume]),
                "incorrect transfer recovery order")
        for node in nodes:
            label = node + " exact contents"
            require(any(e.get("check") == label and e["observed"] == "1\n2"
                        for e in events[pause+1:resume])
                    and any(e.get("check") == label and e["observed"] == "1\n2\n3"
                            for e in events[resume+1:]), "missing reconciled replica contents")
        return "Controlled transfer fault. Review merge checksum claims separately."
    drains = [e for e in events if "drained" in e]
    require(len(drains) == size and {e["drained"] for e in drains} == nodes, "missing drain")
    for i, drain in enumerate(drains):
        writes = [e for e in events if "insert_quorum=2," in e.get("sql", "")
                  and e["sql"].endswith(f"VALUES ({10+i})")]
        require(drain["remaining"] == size - 1 and drain["routed_to"] in nodes - {drain["drained"]}
                and len(writes) == 1 and writes[0]["node"] == drain["routed_to"]
                and "observed" in writes[0], "missing write during drain")
        if size == 2:
            require(writes[0].get("expected_error") == "TOO_FEW_LIVE_REPLICAS"
                    and writes[0].get("error"), "missing quorum rejection")
        else:
            require("error" not in writes[0] and "expected_error" not in writes[0], "quorum write failed")
    return "Quorum refused during drain." if size == 2 else "Two acknowledgements during drain."


def operations_evidence(report, row, result):
    name, events = row["id"], row["events"]
    require(row["project"] == report["project"] + "-" + name and row["cleanup"] == "done",
            "case ownership or cleanup failed")
    for resource in ("container", "volume", "network"):
        require(any(e.get("check") == resource + " cleanup" and e.get("observed") == ""
                    for e in events), "missing cleanup evidence")
    images = {e["image"]: image_id(e["image_id"]) for e in events if "image" in e}
    expected = {IMAGE}
    if name in env.UPGRADES:
        expected.add(env.PREVIOUS)
    if name in ("s3", "queue"):
        provider = env.S3_FALLBACK if env.S3_FALLBACK in images else env.MINIO
        expected.add(provider)
        result["note"] = "Object store " + provider
    if name in ("postgres", "kafka"):
        expected.add(env.POSTGRES if name == "postgres" else env.KAFKA)
    require(set(images) == expected, "unexpected service images")
    versions = {e["observed"] for e in events if e.get("sql") == "SELECT version()" and "error" not in e}
    require(versions == {v.split(":")[-1] for v in expected if v.startswith("clickhouse/")},
            "incorrect server version evidence")
    result["images"] = images
    if name in env.CLUSTER:
        result["note"] = cluster_evidence(name, report["profile"], events, report["limits"][name])


def check_sql(name, sql):
    require(any(("observed" in e and "error" not in e and
                 not e["sql"].startswith(("CREATE DATABASE", "SELECT version()"))) or
                (name == "ports" and e.get("http") and "native" in e) for e in sql),
            "missing SQL observation")
    rejections = 0
    for i, event in enumerate(sql):
        if "expected_error" in event:
            code = event["expected_error"]
            require(isinstance(code, str) and code and code in event.get("error", ""),
                    "missing expected rejection")
            rejections += 1
        elif "error" in event:
            statement = event["sql"]
            if name == "rename" and statement.startswith("RENAME ") and guarded_rename(event["error"]):
                continue
            # Polling can observe a stopped server before the next successful
            # probe. Never excuse an unacknowledged write in a passing case.
            require(statement.startswith("SELECT ") and any(
                later["sql"] == statement and later.get("node") == event.get("node")
                and "error" not in later and "observed" in later for later in sql[i+1:]),
                "unresolved SQL error")
    if name in ("update", "quorum", "session", "writes", "timeout", "forwarding", "topology",
                "limits", "spill", "space", "roles", "quotas", "grants", "policies", "postgres",
                "backup", "restore"):
        require(rejections, "missing negative test evidence")
    return rejections


# Check the observations needed by the additional links, even when the
# original experiment anchor is present.
REQUIRED_CHECKS = {
    "ordering": ["single part"], "pruning": ["granularity"], "batching": ["initial parts"],
    "policy": ["input parts", "merged output", "snapshot sum"], "delete": ["visible"],
    "space": ["moved rows", "no partial insert"], "tiering": ["old insertion disk"],
    "transfer": ["source native query", "ch2 rows"], "ddl": ["local scope", "no historical copy"],
    "replicas": ["replica identity"], "routing": ["both shards used"],
    "logs": ["one initiating request", "correlated request"],
    "limits": ["bounded concurrent result"], "processes": ["current within observed peak"],
    "roles": ["inherited read"], "quotas": ["effective limit"],
    "restore": ["recovered rows and checksum", "source preserved"],
    "quorum": ["ch1 rows"], "writes": ["ch2 rows"],
    "mismatch": ["mixed binaries", "pause on divergence", "source progressed"],
    "backup": ["archive disk", "separate volume", "unapproved disk rejection",
               "backup completion sunday", "backup completion monday"],
}


def verify_permission(events):
    phases = []
    for e in events:
        if e.get("check") in ("restricted archive mode", "restored archive mode",
                              "backup after permission recovery"):
            phases.append((e["check"], e["observed"]))
        elif e.get("sql") == BLOCKED:
            token = permission_error(e.get("error", ""))
            require(token and token == e.get("expected_error"), "wrong archive rejection")
            phases.append("denied")
        elif e.get("sql") == RETRY:
            require("error" not in e and "BACKUP_CREATED" in e.get("observed", ""),
                    "missing successful archive retry")
            phases.append("retry")
    require(phases == [("restricted archive mode", "500"), "denied",
                       ("restored archive mode", "700"), "retry",
                       ("backup after permission recovery", True)], "incomplete archive permission probe")


def observations(name, events, checks, sql, historical):
    def values(label):
        return [e["observed"] for e in checks if e["check"] == label]

    for label in REQUIRED_CHECKS.get(name, []):
        require(values(label), f"missing observation {label}")
    if name == "backup" and not historical:
        verify_permission(events)
    if name == "batching":
        require(values("initial parts") == [100, 10, 1] and values("unique rows") == ["100"]*3,
                "missing batch comparison")
    if name == "policy":
        require(any(e.get("finding") == "inactive parts retained by reader" for e in events),
                "missing reader retention")
    if name == "delete":
        require(all(any(e["sql"].startswith(prefix) and "error" not in e for e in sql)
                    for prefix in ("DELETE FROM light", "ALTER TABLE heavy DELETE")),
                "missing delete comparison")
    if name == "quotas":
        require({"QUOTA_EXCEEDED", "SETTING_CONSTRAINT_VIOLATION"} <=
                {e.get("expected_error") for e in sql}, "missing quota or settings rejection")
    if name in ("transfer", "mismatch"):
        require(any("system.replication_queue" in e["sql"] and "type='GET_PART'" in e["sql"]
                    and "last_exception" in e["sql"] and "error" not in e
                    and re.match(r"^[^\t]+\t[1-9]\d*\t\S", e.get("observed", "")) for e in sql),
                "missing failed part fetch")
    if name == "mismatch":
        require(values("pause on divergence") == ["1"] and values("source progressed") == ["1\n2"],
                "missing divergent reads")
    if name in ("limits", "spill"):
        ids = [e.get("query_id") for e in sql if e.get("expected_error") == "MEMORY_LIMIT_EXCEEDED"]
        require(len(ids) == 1 and ids[0], "missing memory rejection ID")
        reasons = [e["observed"] for e in sql if "FROM system.query_log" in e["sql"]
                   and f"query_id='{ids[0]}'" in e["sql"] and "exception_code=241" in e["sql"]
                   and "error" not in e]
        require(len(reasons) == 1, "missing or duplicate memory exception")
        try:
            require_memory_scope(reasons[0], "user" if name == "limits" else "query")
        except Inconclusive as exc:
            raise ValueError(str(exc)) from exc
    if name == "spill":
        require(any(e.get("finding") == "external aggregation" and any(
            e.get(k, 0) > 0 for k in ("spill_parts", "compressed_bytes", "external_processing_bytes"))
                    for e in events), "missing external processing counters")


def inspect_case(report, suite, row, rows, archived_plan=False):
    name = row["id"]
    links = mapping(rows, name)
    recorded = row["items"]
    legacy = "item_sha256" not in row
    expected = set(links["items"])
    # The earliest single-node reports also named three questions now covered
    # by quorum and transfer. These extra links must never count as coverage.
    historical = archived_plan and legacy and name == "ports" and set(recorded) == expected | OLD_PORTS
    require(isinstance(recorded, list) and len(recorded) == len(set(recorded))
            and (set(recorded) == expected or historical), "item mapping differs")
    if not archived_plan:
        require(not legacy, "missing item fingerprints")
        for field in ("plan_version", "experiment_revision", "mapping_sha256"):
            require(type(row.get(field)) is type(links[field]) and row[field] == links[field],
                    f"missing or incorrect {field}")
    require(legacy or row["item_sha256"] == links["item_sha256"], "stale item fingerprints")
    result = dict(id=name, status=row["status"], legacy=legacy,
                  provenance=reconciliation.provenance(name, report.get("profile"), archived_plan),
                  plan_version=1 if archived_plan else links["plan_version"],
                  experiment_revision=1 if archived_plan else links["experiment_revision"])
    if historical:
        result["note"] = "Retired networking links ignored."
    if row["status"] != "passed":
        require(row["status"] in ("failed", "error", "inconclusive"), "invalid status")
        return result
    require(not any(k in row for k in ("reason", "error", "recovery_error", "cleanup_error")),
            "contradictory case outcome")
    require(row.get("recovery", "passed" if suite == "single" else None) == "passed",
            "recovery failed")
    require(row.get("cleanup", "done") == "done", "case cleanup failed")
    events = row["events"]
    checks = assertions(events)
    require(any(e["check"] == ANCHORS[name] for e in checks), "missing experiment assertion")
    sql = [e for e in events if isinstance(e.get("sql"), str) and e["sql"].strip()]
    rejections = check_sql(name, sql)
    observations(name, events, checks, sql, archived_plan)
    if name == "merges":
        require(any(e.get("phase") == "before_optimize" and e.get("natural_merge_observed") is True
                    for e in events), "missing natural merge")
    result.update(assertions=len(checks), statements=len(sql),
                  expected_errors=rejections,
                  other_errors=sum("error" in e and "expected_error" not in e for e in sql))
    if suite == "operations":
        operations_evidence(report, row, result)
    return result


def read_run(path, owners, rows, transition):
    raw = path.read_bytes()
    data = json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_number)
    match = re.fullmatch(r"arl-(lab|dist|perf|ops)-[0-9a-f]{12}", data["project"])
    require(match, "unrecognised project")
    suite = PREFIX[match[1]]
    profile = data.get("profile", "single")
    require(profile in (("single",) if suite == "single" else env.PROFILES), "invalid profile")
    names = [r["id"] for r in data["results"]]
    require(names and len(names) == len(set(names)) and all(owners.get(n) == suite for n in names),
            "empty, duplicate or wrong-suite case")
    require(data["cleanup"] == "done" and not any(k in data for k in ("error", "cleanup_error")),
            "run error or incomplete cleanup")
    if suite != "single" or "planned" in data or "not_run" in data:
        require(data["planned"] == names and data["not_run"] == [], "incomplete run")
    run = dict(project=data["project"], sha256=hashlib.sha256(raw).hexdigest(),
               suite=suite, profile=profile, version=VERSION, cases=[])
    previous, rules = transition
    archived_plan = reconciliation.historical_input(run["project"], run["sha256"], rules)
    if archived_plan:
        rows = previous
    if suite != "operations":
        require(data["setup"] == "passed", "setup failed")
        setup = assertions(data.get("setup_events", []))
        if suite == "distributed":
            images = data["images"]
            for node in SERVERS:
                require(any(e["check"] == node + " version" and e["observed"] == VERSION
                            for e in setup), "missing server version")
            require(data["expected_version"] == VERSION and set(images) == set(SERVERS + KEEPERS)
                    and len(set(images.values())) == 1, "wrong distributed setup")
            run["image_id"] = image_id(images["ch1"])
        else:
            require(data["version"] == VERSION, "wrong ClickHouse version")
            run["image_id"] = image_id(data["image_id"])
        if suite == "performance":
            require(data["limits"] == asdict(BUDGETS[profile]), "wrong performance limits")
    for row in data["results"]:
        try:
            run["cases"].append(inspect_case(data, suite, row, rows, archived_plan))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ValueError(f"{row['id']} has invalid evidence ({exc})") from exc
    return run
