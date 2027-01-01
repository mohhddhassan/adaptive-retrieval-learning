"""Rolling replacement and mixed-version replication stop criteria."""
from contextlib import contextmanager

from cluster import poll
from ops_lab import engine
from topology import VERSION

STATE = """SELECT is_readonly, is_session_expired, active_replicas, queue_size
FROM system.replicas WHERE database='lab_ops' AND table='events'"""
ROWS = "SELECT id FROM events ORDER BY id"


def ready(lab, node, size, caught_up=False):
    def probe():
        fields = lab.sql(STATE, node=node).split()
        return fields == ["0", "0", str(size), "0"] if caught_up else fields[:3] == ["0", "0", str(size)]
    poll(node + " replica health", probe, 100)


def initialize(lab):
    for node in lab.nodes:
        lab.sql("""CREATE TABLE events (id UInt64)
ENGINE=ReplicatedMergeTree('/arl/ops/events','{replica}') ORDER BY id""", node=node)
    for node in lab.nodes:
        ready(lab, node, len(lab.nodes))
    quorum_write(lab, "ch1", 1)
    converge(lab, [1])


def quorum_write(lab, writer, value, blocked=False):
    lab.sql(f"""INSERT INTO events SETTINGS insert_quorum=2, insert_quorum_timeout=15000,
insert_keeper_max_retries=0 VALUES ({value})""", node=writer,
            reject=("TOO_FEW_LIVE_REPLICAS",) if blocked else ())


def converge(lab, ids):
    for node in lab.nodes:
        lab.sql("SYSTEM DROP DNS CACHE", node=node)
    for node in lab.nodes:
        ready(lab, node, len(lab.nodes))
        lab.sql("SYSTEM SYNC REPLICA events", node=node, timeout=100)
        ready(lab, node, len(lab.nodes), True)
        lab.expect(node + " exact contents", lab.sql(ROWS, node=node), "\n".join(map(str, sorted(ids))))


def versions(lab):
    observed = {node: lab.sql("SELECT version()", node=node) for node in lab.nodes}
    lab.events.append(dict(replica_versions=observed))
    return set(observed.values())


def rolling(lab):
    initialize(lab)
    ids = [1]
    for i, node in enumerate(lab.nodes):
        others = [n for n in lab.nodes if n != node]
        writer = others[0]
        lab.events.append(dict(drained=node, routed_to=writer, remaining=len(others)))
        lab.compose("stop", "-t", "30", node)
        try:
            for n in others:
                ready(lab, n, len(others))
                lab.expect("routed read", lab.sql(ROWS, node=n), "\n".join(map(str, sorted(ids))))
            value = 10+i
            quorum_write(lab, writer, value, blocked=len(others) < 2)
            if len(others) >= 2:
                ids.append(value)
            else:
                # A separate single-ack write seeds catch-up. It does not satisfy quorum two.
                lab.sql(f"INSERT INTO events SETTINGS insert_quorum=0 VALUES ({100+i})", node=writer)
                ids.append(100+i)
        finally:
            lab.replace(node)
        converge(lab, ids)
        quorum_write(lab, node, 20+i)
        ids.append(20+i)
        converge(lab, ids)
        lab.expect("observed version count", len(versions(lab)), 1 if i+1 == len(lab.nodes) else 2)
    lab.expect("all upgraded", versions(lab) == {VERSION}, True)


@contextmanager
def disconnect_parts(lab):
    network = lab.project + "_parts"
    label = '{{index .Labels "com.docker.compose.project"}}'
    owner = engine("network", "inspect", "--format", label, network)
    lab.expect("part network belongs to lab", owner, lab.project)
    cid = lab.identify("ch1")
    engine("network", "disconnect", network, cid)
    try:
        lab.events.append(dict(parts_disconnected="ch1"))
        yield
    finally:
        engine("network", "connect", "--alias", "ch1-parts", network, cid)
        lab.events.append(dict(parts_reconnected="ch1"))


def log_review(lab, phase):
    # Preserve observed diagnostics. Do not manufacture a checksum mismatch.
    for node in lab.nodes:
        lines = lab.tool(node, "bash", "-ec",
            "file=/var/log/clickhouse-server/clickhouse-server.log; test -r \"$file\"; "
            "tail -n 4000 \"$file\" | grep -Ei 'MergeFromLogEntryTask|CHECKSUM_DOESNT_MATCH|"
            "ReplicatedMergeTree|GET_PART' | tail -n 12")
        lab.events.append(dict(phase=phase, node=node,
                               checksum_in_sample="CHECKSUM_DOESNT_MATCH" in lines))


def mismatch(lab):
    initialize(lab)
    lab.replace("ch1")
    converge(lab, [1])
    lab.expect("mixed binaries", len(versions(lab)), 2)
    with disconnect_parts(lab):
        lab.sql("SYSTEM DROP DNS CACHE")
        lab.sql("INSERT INTO events SETTINGS insert_quorum=0 VALUES (2)", node="ch2")
        poll("mixed-version fetch error", lambda: lab.sql("""SELECT new_part_name, num_tries, last_exception
FROM system.replication_queue WHERE database='lab_ops' AND table='events' AND type='GET_PART'
AND num_tries>0 AND notEmpty(last_exception) LIMIT 1"""), 90)
        lab.expect("pause on divergence", lab.sql(ROWS), "1")
        lab.expect("source progressed", lab.sql(ROWS, node="ch2"), "1\n2")
        lab.events.append(dict(rollout="paused", reason="fetch error and divergent reads"))
        log_review(lab, "mixed")
    converge(lab, [1, 2])
    lab.events.append(dict(rollout="resumed after queue drain and exact reconciliation"))
    for node in lab.nodes[1:]:
        lab.replace(node)
        converge(lab, [1, 2])
    lab.expect("version convergence", versions(lab) == {VERSION}, True)
    quorum_write(lab, "ch1", 3)
    converge(lab, [1, 2, 3])
    log_review(lab, "converged")
