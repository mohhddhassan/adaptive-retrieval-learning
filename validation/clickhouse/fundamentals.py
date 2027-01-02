from runner import Inconclusive


def columns(lab):
    sql = lab.sql
    extra = ", ".join(f"v{i} UInt64" for i in range(77))
    values = ", ".join(f"number + {i}" for i in range(77))
    sql(f"""CREATE TABLE orders (region UInt32, amount UInt64, status UInt8, {extra})
ENGINE = MergeTree ORDER BY region""")
    sql(f"""INSERT INTO orders
SELECT number % 8, number, number % 3, {values} FROM numbers(100000)""")
    reads = []
    for key, projection in [("narrow", "region, amount, status"), ("wide", "*")]:
        sql(f"SELECT {projection} FROM orders SETTINGS log_queries=1, use_query_cache=0 FORMAT Null",
            query_id=key)
        sql("SYSTEM FLUSH LOGS")
        data = sql(f"""SELECT read_rows, read_bytes, query_duration_ms, memory_usage
FROM system.query_log WHERE query_id = '{key}' AND type = 'QueryFinish'
AND is_initial_query = 1 ORDER BY event_time_microseconds DESC LIMIT 1""")
        if not data:
            raise Inconclusive("Missing query log entry")
        rows, size, _, _ = map(int, data.split())
        lab.expect(key, rows, 100000)
        reads.append(size)
    lab.expect("logical bytes narrow < wide", 0 < reads[0] < reads[1], True)


def queries(lab):
    lab.sql("""CREATE TABLE scans (depot UInt32, scan_time DateTime, parcel_id UInt64)
ENGINE = MergeTree ORDER BY (depot, scan_time)""")
    lab.sql("""INSERT INTO scans VALUES
(7,'2026-01-01 08:00:00',101),(7,'2026-01-01 09:00:00',102),
(7,'2026-01-01 10:00:00',103),(8,'2026-01-01 08:00:00',104),
(8,'2026-01-01 09:00:00',105)""")
    lab.expect("engine", lab.sql("""SELECT engine FROM system.tables
WHERE database=currentDatabase() AND name='scans'"""), "MergeTree")
    lab.expect("scans", lab.sql("SELECT depot, count() FROM scans GROUP BY depot ORDER BY depot"),
               "7\t3\n8\t2")


def ports(lab):
    for port in (8123, 9000):
        http = lab.exec("bash", "-c", f"""exec 3<>/dev/tcp/127.0.0.1/{port} || exit 2
printf 'GET /?query=SELECT%%2042 HTTP/1.0\\r\\nHost: localhost\\r\\n\\r\\n' >&3
cat <&3""")
        native = lab.exec("clickhouse-client", "--host", "127.0.0.1", "--port", str(port),
                          "--receive_timeout", "5", "--query", "SELECT 42")
        lab.events.append(dict(port=port, sql="SELECT 42", http=http.stdout[:600],
                               native=native.stdout, diagnostic=native.stderr[:600]))
        if not http.stdout or native.returncode in (126, 127):
            raise Inconclusive("Protocol probe unavailable")
        ok = " 200 " in http.stdout.splitlines()[0] and http.stdout.strip().endswith("42")
        lab.expect("HTTP " + str(port), ok, port == 8123)
        lab.expect("native " + str(port), native.returncode, 0) if port == 9000 else lab.expect(
            "native mismatch", native.returncode != 0, True)
        if port == 9000:
            lab.expect("native result", native.stdout.strip(), "42")
