"""Distributed Architecture experiments. Run only in the disposable ARL cluster."""
from concurrent.futures import ThreadPoolExecutor
import math
import statistics
import subprocess
import time

from cluster import CommandError, poll
from runner import Inconclusive
from topology import KEEPERS, SERVERS

PAIR = SERVERS[:2]
NETWORK_ERRORS = ("ALL_CONNECTION_TRIES_FAILED", "NETWORK_ERROR", "DNS_ERROR",
                  "SOCKET_TIMEOUT", "NO_REMOTE_SHARD_AVAILABLE", "NO_AVAILABLE_REPLICA")
READ_ONLY = ("TABLE_IS_READ_ONLY", "KEEPER_EXCEPTION", "NO_ZOOKEEPER", "NO_ACTIVE_REPLICAS")
STATE = """SELECT is_readonly, is_session_expired, active_replicas, queue_size
FROM system.replicas WHERE database=currentDatabase() AND table='events'"""
LOCAL_STATE = """SELECT is_readonly, is_session_expired FROM system.replicas
WHERE database=currentDatabase() AND table='events'"""
COUNTS = "SELECT count(), sum(id) FROM events"
QUEUE = """SELECT sum(data_files), sum(error_count), sum(broken_data_files)
FROM system.distribution_queue WHERE database=currentDatabase() AND table='routed'"""


def ready(lab, node, active=2):
    poll(f"{node} writable with {active} replicas",
         lambda: lab.query(node, STATE).split()[:3] == ["0", "0", str(active)], 90)


def replicated(lab, nodes=PAIR):
    for node in nodes:
        lab.query(node, f"""CREATE TABLE events (id UInt64)
ENGINE = ReplicatedMergeTree('/arl/{lab.db}/{{shard}}/events', '{{replica}}') ORDER BY id""")
    for node in nodes:
        ready(lab, node)


def synced(lab, node, expected, table="events"):
    lab.query(node, f"SYSTEM SYNC REPLICA {table}", timeout=95)
    lab.expect(node + " rows", lab.query(node, f"SELECT id FROM {table} ORDER BY id"),
               "\n".join(map(str, expected)))


def routed(lab, key="id"):
    replicated(lab, SERVERS)
    lab.query("ch1", f"""CREATE TABLE routed (id UInt64)
ENGINE = Distributed(arl_cluster, {lab.db}, events, {key})""")


def insert(lab, ids, foreground=1, **kwargs):
    values = ",".join(f"({i})" for i in ids)
    return lab.query("ch1", f"""INSERT INTO routed SETTINGS distributed_foreground_insert={foreground},
skip_unavailable_shards=0 VALUES {values}""", **kwargs)


def rejected_write(lab, node, value):
    """Exercise a single attempt during the outage, before coordination recovers."""
    token = f"{lab.project}-{lab.db}-rejected"
    lab.query(node, """SELECT name, value FROM system.settings
WHERE name IN ('insert_keeper_max_retries', 'insert_keeper_retry_initial_backoff_ms',
               'insert_keeper_retry_max_backoff_ms') ORDER BY name""")
    sql = f"INSERT INTO events SETTINGS insert_keeper_max_retries=0 VALUES ({value})"
    started = time.monotonic()
    try:
        lab.query(node, sql, reject=READ_ONLY, query_id=token)
    except subprocess.TimeoutExpired as exc:
        # A disconnected Compose client does not establish the outcome of a write.
        lab.events.append(dict(query_id=token, client_timeout_seconds=exc.timeout))
        raise
    finally:
        lab.events.append(dict(query_id=token, elapsed_seconds=round(time.monotonic() - started, 3)))


def quorum(lab):
    replicated(lab)
    for i, node in enumerate(KEEPERS):
        lab.expect("Keeper client listener", lab.probe("ch1", node, 9181, "ruok"), "imok")
        lab.probe(KEEPERS[i - 1], node, 9234)
    with lab.offline("keeper3"):
        poll("majority after one loss", lambda: lab.roles(KEEPERS[:2]))
        ready(lab, "ch1")
        lab.query("ch1", "INSERT INTO events VALUES (1)")
        synced(lab, "ch2", [1])
        with lab.offline("keeper2"):
            poll("loss of coordination", lambda: lab.query("ch1", LOCAL_STATE).startswith("1\t"), 90)
            lab.expect("live minority", lab.probe("ch1", "keeper1", 9181, "ruok"), "imok")
            lab.probe("ch1", "keeper1", 9181, "stat")
            rejected_write(lab, "ch1", 2)
        poll("quorum restored", lambda: lab.roles(KEEPERS[:2]), 90)
        ready(lab, "ch1")
        lab.query("ch1", "INSERT INTO events VALUES (3)")
    for node in PAIR:
        synced(lab, node, [1, 3])


def replicas(lab):
    replicated(lab, SERVERS)
    for i, node in enumerate(SERVERS):
        identity = lab.query(node, """SELECT zookeeper_path, replica_name FROM system.replicas
WHERE database=currentDatabase() AND table='events'""")
        lab.expect("replica identity", identity, f"/arl/{lab.db}/{1 + i // 2}/events\t{node}")
    lab.query("ch1", "INSERT INTO events VALUES (7),(11),(21)")
    for i, node in enumerate(SERVERS):
        synced(lab, node, [7, 11, 21] if i < 2 else [])
    checksum = "SELECT sum(cityHash64(id)) FROM events"
    lab.expect("matching checksums", lab.query("ch1", checksum), lab.query("ch2", checksum))


def session(lab):
    replicated(lab)
    with lab.isolate_receiver("coord"):
        poll("expired read-only session",
             lambda: lab.query("ch2", LOCAL_STATE).split() == ["1", "1"], 100)
        rejected_write(lab, "ch2", 1)
        lab.query("ch1", "INSERT INTO events VALUES (2)")
    ready(lab, "ch2")
    synced(lab, "ch2", [2])
    lab.query("ch2", "INSERT INTO events VALUES (3)")
    for node in PAIR:
        synced(lab, node, [2, 3])


def writes(lab):
    replicated(lab)
    with lab.offline("ch2"):
        ready(lab, "ch1", 1)
        lab.query("ch1", "INSERT INTO events SETTINGS insert_quorum=0 VALUES (1)")
        lab.query("ch1", """INSERT INTO events SETTINGS insert_quorum=2,
insert_quorum_timeout=4000 VALUES (2)""",
                  reject=("TOO_FEW_LIVE_REPLICAS", "UNSATISFIED_QUORUM_FOR_PREVIOUS_WRITE",
                          "UNKNOWN_STATUS_OF_INSERT", "TIMEOUT_EXCEEDED"))
        lab.expect("only acknowledged row", lab.query("ch1", COUNTS), "1\t1")
    ready(lab, "ch1")
    synced(lab, "ch2", [1])
    lab.query("ch1", "INSERT INTO events SETTINGS insert_quorum=2, insert_quorum_timeout=15000 VALUES (3)")
    for node in PAIR:
        synced(lab, node, [1, 3])


def transfer(lab):
    replicated(lab)
    lab.probe("ch2", "ch1-parts", 9009)
    with lab.isolate_receiver("parts"):
        try:
            lab.probe("ch2", "ch1-parts", 9009)
        except CommandError:
            pass
        else:
            raise AssertionError("Part transfer listener is still reachable")
        lab.probe("ch2", "ch1-sql", 9000)
        lab.expect("source native query", lab.query("ch2",
                   "SELECT dummy FROM remote('ch1-sql:9000', 'system', 'one')"), "0")
        ready(lab, "ch2")
        lab.query("ch1", "INSERT INTO events VALUES (42)")
        poll("failed GET_PART", lambda: lab.query("ch2", """SELECT source_replica, num_tries, last_exception
FROM system.replication_queue WHERE database=currentDatabase() AND table='events'
AND type='GET_PART' AND num_tries>0 AND notEmpty(last_exception) LIMIT 1"""))
        lab.expect("missing part", lab.query("ch2", COUNTS), "0\t0")
    lab.probe("ch2", "ch1-parts", 9009)
    synced(lab, "ch2", [42])
    poll("empty replication queue", lambda: lab.query("ch2", STATE).endswith("\t0"))


def ddl(lab):
    lab.query("ch1", "CREATE TABLE local_only (id UInt64) ENGINE=MergeTree ORDER BY id")
    lab.query("ch1", "INSERT INTO local_only VALUES (9)")
    for node in SERVERS:
        lab.expect("local scope", lab.query(node, "EXISTS TABLE local_only"), str(int(node == "ch1")))
    lab.query("ch1", f"""CREATE TABLE {lab.db}.shared ON CLUSTER arl_cluster
(id UInt64) ENGINE=MergeTree ORDER BY id""")
    for node in SERVERS:
        lab.expect("no historical copy", lab.query(node, "SELECT count() FROM shared"), "0")
    lab.query("ch1", "INSERT INTO shared SELECT * FROM local_only")
    lab.query("ch1", f"ALTER TABLE {lab.db}.shared ON CLUSTER arl_cluster ADD COLUMN tag UInt8 DEFAULT 7")
    for node in SERVERS:
        lab.expect("cluster schema, local rows", lab.query(node, "SELECT id, tag FROM shared"),
                   "9\t7" if node == "ch1" else "")


def timeout(lab):
    pending = f"""SELECT host, status, exception_code FROM system.distributed_ddl_queue
WHERE position(query, '{lab.db}') > 0 AND position(query, 'delayed') > 0 ORDER BY host"""
    with lab.offline("ch4"):
        lab.query("ch1", f"""CREATE TABLE {lab.db}.delayed ON CLUSTER arl_cluster
(id UInt64) ENGINE=MergeTree ORDER BY id""", ddl_timeout=3,
                  reject=("TIMEOUT_EXCEEDED",))
        poll("unfinished DDL on ch4", lambda: any(
            row.startswith("ch4-sql\tInactive") for row in lab.query("ch1", pending).splitlines()))
    poll("delayed creation", lambda: lab.query("ch4", "EXISTS TABLE delayed") == "1", 90)
    for node in SERVERS:
        lab.expect("schema arrived", lab.query(node, "EXISTS TABLE delayed"), "1")
    poll("four successful DDL entries", lambda: lab.query("ch1", pending).count("Finished\t0") == 4)


def routing(lab):
    routed(lab, "cityHash64(id)")
    expected = [[], []]
    for line in lab.query("ch1", """SELECT number, cityHash64(number) % 2
FROM numbers(32) ORDER BY number""").splitlines():
        value, shard = map(int, line.split())
        expected[shard].append(value)
    lab.expect("both shards used", all(expected), True)
    insert(lab, range(32))
    for i, node in enumerate(SERVERS):
        synced(lab, node, expected[i // 2])
    lab.expect("logical rows", lab.query("ch1", "SELECT count(), uniqExact(id), sum(id) FROM routed"),
               "32\t32\t496")


def forwarding(lab):
    routed(lab)
    with lab.offline("ch3", "ch4"):
        insert(lab, [1], foreground=0)
        poll("on-disk queue", lambda: int(lab.query("ch1", QUEUE).split()[0]) > 0)
        insert(lab, [3], reject=NETWORK_ERRORS)
    ready(lab, "ch3")
    lab.query("ch1", "SYSTEM FLUSH DISTRIBUTED routed", timeout=90)
    poll("drained queue", lambda: lab.query("ch1", QUEUE).split()[::2] == ["0", "0"])
    insert(lab, [5])
    for node in SERVERS[2:]:
        synced(lab, node, [1, 5])


def pruning_shards(lab):
    routed(lab)
    insert(lab, [42])
    synced(lab, "ch2", [42])
    lab.query("ch3", "INSERT INTO events VALUES (42)")
    synced(lab, "ch4", [42])
    for enabled, expected in [(0, "2\t2"), (1, "1\t1")]:
        result = lab.query("ch1", f"""SELECT count(), uniqExact(_shard_num) FROM routed
WHERE id=42 SETTINGS optimize_skip_unused_shards={enabled}, skip_unavailable_shards=0""")
        lab.expect("rows and shards", result, expected)


def logs(lab):
    routed(lab)
    insert(lab, [0, 1, 2, 3])
    synced(lab, "ch2", [0, 2])
    synced(lab, "ch4", [1, 3])
    token = lab.project + "-trace"
    lab.expect("traced sum", lab.query("ch1", """SELECT sum(id) FROM routed
SETTINGS prefer_localhost_replica=0, max_parallel_replicas=1""", query_id=token), "6")
    initial, children = [], []
    for i, node in enumerate(SERVERS):
        lab.query(node, "SYSTEM FLUSH LOGS")
        rows = lab.query(node, f"""SELECT query_id, initial_query_id, is_initial_query, read_rows,
read_bytes, query_duration_ms, memory_usage FROM system.query_log
WHERE type='QueryFinish' AND initial_query_id='{token}'""")
        for row in rows.splitlines():
            query_id, parent, root, *_ = row.split("\t")
            lab.expect("correlated request", parent, token)
            if root == "1":
                initial.append((node, query_id))
            else:
                children.append(1 + i // 2)
    lab.expect("one initiating request", initial, [("ch1", token)])
    lab.expect("remote shard logged", 2 in children, True)


def freshness(lab):
    replicated(lab)
    with lab.pause("ch2", "REPLICATION QUEUES events"):
        lab.query("ch1", "INSERT INTO events VALUES (19)")
        response = lab.probe("ch1", "ch2-sql", 8123, "GET /ping HTTP/1.0\r\nHost: ch2-sql\r\nConnection: close\r\n\r\n")
        lab.expect("HTTP ping", " 200 " in response.splitlines()[0] and response.endswith("Ok."), True)
        lab.expect("source", lab.query("ch1", COUNTS), "1\t19")
        lab.expect("stale peer", lab.query("ch2", COUNTS), "0\t0")
        lab.query("ch2", STATE)
    synced(lab, "ch2", [19])


def latency(lab):
    routed(lab)
    lab.query("ch1", """INSERT INTO routed SELECT number FROM numbers(65536)
SETTINGS distributed_foreground_insert=1""")
    for node in SERVERS:
        lab.query(node, "SYSTEM SYNC REPLICA events")
        lab.expect("local data", lab.query(node, "SELECT count() FROM events"), "32768")
    query = """SELECT count(), sum(cityHash64(id, iteration)) FROM routed
ARRAY JOIN range(32) AS iteration SETTINGS use_query_cache=0,
max_parallel_replicas=1, skip_unavailable_shards=0, log_queries=1"""
    expected = lab.query("ch1", query)
    lab.expect("complete baseline", expected.split()[0], str(65536 * 32))

    def window(label, clients=1):
        prefix = f"{lab.project}-{label}-"
        # Separate client streams share the initiator. Measure query time on
        # the server so small queries do not just measure Compose startup.
        def stream(client):
            for i in range(20):
                actual = lab.query("ch1", query, query_id=f"{prefix}{client}-{i}")
                lab.expect("consistent result", actual, expected)

        with ThreadPoolExecutor(max_workers=clients) as pool:
            list(pool.map(stream, range(clients)))
        lab.query("ch1", "SYSTEM FLUSH LOGS")
        data = lab.query("ch1", f"""SELECT query_id, query_duration_ms,
toUnixTimestamp64Micro(query_start_time_microseconds), toUnixTimestamp64Micro(event_time_microseconds)
FROM system.query_log WHERE type='QueryFinish' AND is_initial_query=1
AND startsWith(query_id, '{prefix}') ORDER BY query_id""")
        records = {}
        for line in data.splitlines():
            key, duration, start, end = line.split()
            records[key] = (int(duration), int(start), int(end))
        wanted = {f"{prefix}{c}-{i}" for c in range(clients) for i in range(20)}
        if set(records) != wanted:
            raise Inconclusive("Incomplete latency window in system.query_log")
        times = sorted(item[0] for item in records.values())
        lab.events.append(dict(window=label, clients=clients, samples=len(times),
                               median_ms=statistics.median(times),
                               p95_ms=times[math.ceil(.95 * len(times)) - 1]))
        if clients > 1 and not any(a[1] < b[2] and b[1] < a[2]
                                   for key, a in records.items() for other, b in records.items()
                                   if key < other):
            raise Inconclusive("No overlap observed between concurrent requests")

    window("baseline")
    window("concurrent", 2)
    with lab.offline("ch3"):
        window("degraded")
    ready(lab, "ch4")
    window("recovered")


def topology(lab):
    routed(lab)
    insert(lab, range(8))
    for i, node in enumerate(SERVERS):
        synced(lab, node, list(range(i // 2, 8, 2)))

    def complete():
        lab.expect("complete strict read", lab.query("ch1", """SELECT count(), uniqExact(id), sum(id)
FROM routed SETTINGS skip_unavailable_shards=0, max_parallel_replicas=1"""), "8\t8\t28")

    complete()
    with lab.offline("ch2"):
        complete()
        with lab.offline("ch4"):
            complete()
    ready(lab, "ch1")
    ready(lab, "ch3")
    with lab.offline("ch3", "ch4"):
        lab.query("ch1", "SELECT sum(id) FROM routed SETTINGS skip_unavailable_shards=0",
                  reject=NETWORK_ERRORS)
    ready(lab, "ch3")
    complete()


def rename(lab):
    for name, suffix in (("stable", "fixed"), ("derived", "{table}")):
        path = (f"/arl/{lab.db}/{{shard}}/{suffix}" if name == "stable"
                else "/arl/{database}/{shard}/{table}")
        for node in PAIR:
            lab.query(node, f"""CREATE TABLE {name} (id UInt64)
ENGINE=ReplicatedMergeTree('{path}', '{{replica}}') ORDER BY id""")
        lab.query("ch1", f"INSERT INTO {name} VALUES (1)")
        synced(lab, "ch2", [1], name)
        info = """SELECT zookeeper_path, replica_name, is_readonly FROM system.replicas
WHERE database=currentDatabase() AND table='{}'"""
        old = lab.query("ch1", info.format(name))
        lab.expect("original path", old, f"/arl/{lab.db}/1/{'fixed' if name == 'stable' else name}\tch1\t0")
        new = name + "_new"
        try:
            lab.query("ch1", f"RENAME TABLE {name} TO {new}")
        except CommandError as exc:
            # Some builds prevent a rename that would invalidate a macro path.
            if name != "derived" or not guarded_rename(str(exc)):
                raise
            lab.events.append(dict(rename="server rejected unsafe rename"))
            lab.expect("unchanged after refusal", lab.query("ch1", info.format(name)), old)
            lab.query("ch1", f"INSERT INTO {name} VALUES (2)")
            synced(lab, "ch2", [1, 2], name)
            continue
        lab.query("ch1", f"SHOW CREATE TABLE {new}")
        if name == "stable":
            lab.expect("stable path", lab.query("ch1", info.format(new)), old)
            lab.query("ch1", f"INSERT INTO {new} VALUES (2)")
            synced(lab, "ch2", [1, 2], name)
        else:
            # Reload metadata to expose name expansion on builds that defer it.
            lab.query("ch1", f"DETACH TABLE {new} SYNC")
            lab.query("ch1", f"ATTACH TABLE {new}")
            state = lab.query("ch1", info.format(new))
            if state.endswith("\t1"):
                lab.expect("expanded path after rename", state, f"/arl/{lab.db}/1/{new}\tch1\t1")
                lab.expect("preserved local row", lab.query("ch1", f"SELECT id FROM {new}"), "1")
                lab.query("ch1", f"INSERT INTO {new} VALUES (2)", reject=READ_ONLY)
                lab.events.append(dict(rename="read-only after reattach"))
            else:
                lab.query("ch1", f"INSERT INTO {new} VALUES (2)")
                if state != old:
                    raise Inconclusive("Writable table changed its coordination path")
                synced(lab, "ch2", [1, 2], name)
                lab.events.append(dict(rename="server preserved original path"))


def guarded_rename(message):
    text = message.lower()
    return "received exception from server" in text and "rename" in text and any(
        word in text for word in ("macro", "zookeeper", "keeper path", "path in keeper"))


EXPERIMENTS = {
    fn.__name__.replace("_", "-"): fn for fn in (
        quorum, replicas, session, writes, transfer, ddl, timeout, routing, forwarding,
        pruning_shards, logs, freshness, latency, topology, rename)
}
