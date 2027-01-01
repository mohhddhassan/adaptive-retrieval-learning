"""Synthetic integrations. All endpoints resolve inside the current Compose project."""
import re

from cluster import poll
from ops_environment import S3_FALLBACK


def postgres(lab):
    def pg(statement):
        return lab.tool("pg", "psql", "-U", "lab", "-d", "lab", "-XAt",
                        "-v", "ON_ERROR_STOP=1", "-c", statement)

    def online():
        # The entrypoint's bootstrap server does not listen on TCP.
        return lab.tool("pg", "pg_isready", "-h", "127.0.0.1", "-U", "lab") != ""

    poll("PostgreSQL ready", online, 80)
    pg("CREATE TABLE products (id integer PRIMARY KEY, title text NOT NULL)")
    pg("INSERT INTO products VALUES (1, 'pen'), (2, 'book')")
    lab.sql(f"""CREATE TABLE remote_products (id Int32, title String)
ENGINE=PostgreSQL('pg:5432','lab','products','lab','{lab.password}')""")
    lab.sql("INSERT INTO remote_products VALUES (3,'ink')")
    lab.expect("remote write visible", pg("SELECT title FROM products WHERE id=3"), "ink")
    lab.sql("CREATE TABLE sales (id Int32, qty UInt32) ENGINE=MergeTree ORDER BY id")
    lab.sql("INSERT INTO sales VALUES (1,4),(2,5),(3,6)")
    lab.sql("CREATE TABLE snapshot (id Int32, title String) ENGINE=MergeTree ORDER BY id")
    lab.sql("INSERT INTO snapshot SELECT * FROM remote_products")
    report = """SELECT s.id, p.title, s.qty FROM sales AS s
INNER JOIN {} AS p ON s.id=p.id ORDER BY s.id"""
    remote, local = (report.format(t) for t in ("remote_products", "snapshot"))
    initial = "1\tpen\t4\n2\tbook\t5\n3\tink\t6"
    lab.expect("remote checkpoint", lab.sql(remote), initial)
    lab.expect("local checkpoint", lab.sql(local), initial)
    pg("UPDATE products SET title='pencil' WHERE id=1")
    updated = initial.replace("pen", "pencil")
    lab.expect("source updated", lab.sql(remote), updated)
    lab.expect("copy unchanged", lab.sql(local), initial)
    with lab.stopped("pg"):
        lab.expect("offline copy", lab.sql(local), initial)
        lab.sql(remote, reject=("POSTGRESQL_CONNECTION_FAILURE", "POSTGRESQL_ERROR",
                                "PQXX_EXCEPTION", "NO_CONNECTION_TO_POSTGRES",
                                "EXTERNAL_SERVER_IS_NOT_RESPONDING", "NETWORK_ERROR",
                                "CANNOT_CONNECT_TO_SERVER", "BROKEN_CONNECTION", "DNS_ERROR", "STD_EXCEPTION"),
                timeout=90)
        # expect() appends its own event. Keep both checks on the original SQL response.
        rejection = lab.events[-1]
        detail = rejection["error"]
        if rejection["expected_error"] == "STD_EXCEPTION":
            lab.expect("PostgreSQL driver failure", "pqxx::broken_connection" in detail, True)
        lab.expect("source connectivity error", bool(re.search(
            r"connect|resolve|closed|broken|refused|translate host", detail, re.I)), True)
    poll("PostgreSQL resumed", online, 80)
    poll("remote read recovered", lambda: lab.sql(remote) == updated, 75)
    lab.sql("TRUNCATE TABLE snapshot")
    lab.sql("INSERT INTO snapshot SELECT * FROM remote_products")
    lab.expect("refreshed checkpoint", lab.sql(local), updated)


def bucket(lab):
    if lab.services["objects"]["image"] != S3_FALLBACK:
        poll("object store", lambda: lab.tool("objects", "mc", "mb", "--ignore-existing",
                                             "lab/events") is not None, 90)
    # A signed round trip checks the actual bucket from ClickHouse. Keep the
    # idempotent readiness key outside the queue's Parquet input pattern.
    probe = location(lab, "ready.csv", "CSV")

    def ready():
        lab.sql(f"INSERT INTO FUNCTION s3({probe}) SELECT toUInt64(7) AS id "
                "SETTINGS s3_truncate_on_insert=1", timeout=25)
        return lab.sql(f"SELECT id FROM s3({probe}, 'id UInt64')", timeout=25) == "7"

    poll("signed object round trip", ready, 100)


def location(lab, key, fmt="Parquet"):
    port = 8333 if lab.services["objects"]["image"] == S3_FALLBACK else 9000
    return f"'http://objects:{port}/events/{key}', 'arlreader', '{lab.password}', '{fmt}'"


def put(lab, key, select):
    lab.sql(f"INSERT INTO FUNCTION s3({location(lab, key)}) {select} SETTINGS s3_truncate_on_insert=1")


def s3(lab):
    bucket(lab)
    put(lab, "sales.parquet", "SELECT number AS id, number * 3 AS amount FROM numbers(10000)")
    remote = f"s3({location(lab, 'sales.parquet')})"
    lab.expect("Parquet preview", lab.sql(f"SELECT * FROM {remote} ORDER BY id LIMIT 3"),
               "0\t0\n1\t3\n2\t6")
    lab.sql("CREATE TABLE local_sales (id UInt64, amount UInt64) ENGINE=MergeTree ORDER BY id")
    lab.sql(f"INSERT INTO local_sales SELECT id, amount FROM {remote}")
    totals = "SELECT count(), uniqExact(id), sum(amount), sum(cityHash64(id,amount)) FROM "
    observed = lab.sql(totals + remote)
    lab.expect("remote totals", observed.split()[:3], ["10000", "10000", "149985000"])
    lab.expect("local checksum", lab.sql(totals + "local_sales"), observed)


def queue(lab):
    bucket(lab)
    modes = ("ordered", "unordered")
    for mode in modes:
        lab.sql(f"""CREATE TABLE sink_{mode} (id UInt64, source String)
ENGINE=MergeTree ORDER BY (source,id)""")
        lab.sql(f"""CREATE TABLE input_{mode} (id UInt64)
ENGINE=S3Queue({location(lab, '*.parquet')})
SETTINGS mode='{mode}', keeper_path='/arl/{mode}', after_processing='keep',
processing_threads_num=1, polling_min_timeout_ms=100, polling_max_timeout_ms=1000""")
        lab.sql(f"""CREATE MATERIALIZED VIEW mv_{mode} TO sink_{mode}
AS SELECT id, _file AS source FROM input_{mode}""")

    def contents(mode):
        return lab.sql(f"SELECT source, id FROM sink_{mode} ORDER BY source, id")

    def expected(keys):
        return "\n".join(f"events_{k:03d}.parquet\t{k}" for k in keys)

    def send(k, value):
        put(lab, f"events_{k:03d}.parquet", f"SELECT toUInt64({value}) AS id")

    for k in (1, 3):
        send(k, k)
        for mode in modes:
            poll(f"{mode} observed {k}", lambda: contents(mode) == expected([1] if k == 1 else [1,3]), 70)
    send(2, 2)
    poll("late arrival", lambda: contents("unordered") == expected([1,2,3]), 70)
    # Reuse a previously processed key with a distinguishable payload.
    send(3, 303)
    lab.compose("restart", "ch1")
    lab.healthy()
    send(4, 4)
    for mode, keys in (("ordered", [1,3,4]), ("unordered", [1,2,3,4])):
        poll("post-restart watermark " + mode, lambda: contents(mode) == expected(keys), 90)
        lab.expect("file identities " + mode, contents(mode), expected(keys))
    lab.expect("overwritten object exists", lab.sql(
        f"SELECT id FROM s3({location(lab, 'events_003.parquet')})"), "303")


def offsets(text):
    # Require exactly one partition and known committed, end and lag values.
    rows = [x.split() for x in text.splitlines() if x.split()[:3] == ["arl", "events", "0"]]
    if len(rows) == 1 and len(rows[0]) >= 6 and all(x.isdigit() for x in rows[0][3:6]):
        return tuple(map(int, rows[0][3:6]))
    return None


def kafka(lab):
    endpoint = ("--bootstrap-server", "broker:9092")
    heap = ("env", "KAFKA_HEAP_OPTS=-Xms32m -Xmx128m")

    def cli(tool, *args):
        return lab.tool("broker", *heap, "/opt/kafka/bin/kafka-" + tool + ".sh",
                        *endpoint, *args, timeout=45)

    poll("Kafka broker", lambda: cli("topics", "--list") is not None, 120)
    cli("topics", "--create", "--topic", "events", "--partitions", "1", "--replication-factor", "1")
    lab.sql("""CREATE TABLE delivered (id UInt64, part UInt64, pos UInt64)
ENGINE=MergeTree ORDER BY (part,pos)""")

    def attach():
        lab.sql("""CREATE TABLE stream (id UInt64) ENGINE=Kafka
SETTINGS kafka_broker_list='broker:9092', kafka_topic_list='events', kafka_group_name='arl',
kafka_format='TabSeparated', kafka_num_consumers=1, kafka_flush_interval_ms=500""")
        lab.sql("""CREATE MATERIALIZED VIEW consume TO delivered AS
SELECT id, _partition AS part, _offset AS pos FROM stream""")

    def detach():
        lab.sql("DROP TABLE consume SYNC")
        lab.sql("DROP TABLE stream SYNC")

    def produce(first, last):
        lab.tool("broker", *heap, "bash", "-ec",
                 'set -o pipefail; for ((i=$1;i<$2;i++)); do echo "$i"; done | '
                 '/opt/kafka/bin/kafka-console-producer.sh --bootstrap-server broker:9092 '
                 '--topic events --producer-property acks=all',
                 "produce", str(first), str(last), timeout=75)

    def checkpoint(committed, end):
        poll("Kafka offset and lag", lambda: offsets(cli(
            "consumer-groups", "--group", "arl", "--describe")) == (committed, end, end-committed), 100)

    def reconcile(n, copies):
        rows = lab.sql("""SELECT count(), uniqExact(id), uniqExact(pos), min(id), max(id),
countIf(part!=0 OR pos!=id) FROM delivered""")
        lab.expect("IDs and offsets", rows.split(), list(map(str, [n*copies, n, n, 0, n-1, 0])))
        lab.expect("copies per event", lab.sql(f"""SELECT count() FROM
(SELECT id FROM delivered GROUP BY id HAVING count() != {copies})"""), "0")

    attach()
    produce(0, 6000)
    checkpoint(6000, 6000)
    reconcile(6000, 1)
    detach()
    produce(6000, 10000)
    checkpoint(6000, 10000)
    reconcile(6000, 1)
    attach()
    checkpoint(10000, 10000)
    reconcile(10000, 1)
    detach()
    poll("inactive consumer group", lambda: "Empty" in cli(
        "consumer-groups", "--group", "arl", "--describe", "--state"), 90)
    cli("consumer-groups", "--group", "arl", "--reset-offsets", "--to-earliest",
        "--topic", "events", "--execute")
    checkpoint(0, 10000)
    attach()
    checkpoint(10000, 10000)
    reconcile(10000, 2)
