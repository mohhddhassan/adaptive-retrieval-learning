"""Bounded performance experiments for one local ClickHouse server."""
from concurrent.futures import ThreadPoolExecutor
import re
import time

from cluster import poll
from perf_lab import GIB, MIB, summary
from runner import Inconclusive

SLOW = """SELECT sum(number + sleepEachRow(0.04)) FROM numbers(100)
SETTINGS max_threads=1, max_block_size=10"""
COUNTER = "SELECT value FROM system.events WHERE event='SelectQuery'"
LIVE = "SELECT value FROM system.metrics WHERE metric='Query'"


def metrics(lab):
    reply = lab.http("ping")
    lab.expect("ping response", reply.endswith("Ok."), True)
    baseline = int(lab.sql(LIVE))
    start = int(lab.sql(COUNTER))
    begin = time.monotonic()
    tokens = [lab.token("worker" + str(i)) for i in range(lab.budget.clients)]
    ids = ", ".join(f"'{key}'" for key in tokens)
    active = f"SELECT count() FROM system.processes WHERE query_id IN ({ids})"
    with ThreadPoolExecutor(max_workers=len(tokens)) as pool:
        work = [pool.submit(lab.sql, SLOW, query_id=key) for key in tokens]
        poll("concurrent queries", lambda: int(lab.sql(active)) == len(tokens), 6)
        during = int(lab.sql(LIVE))
        if during < len(tokens):
            raise Inconclusive("Live sample missed concurrent work")
        for job in work:
            lab.expect("worker sum", job.result(), "4950")
    lab.expect("workers finished", lab.sql(active), "0")
    after = int(lab.sql(LIVE))
    delta = int(lab.sql(COUNTER)) - start
    elapsed = time.monotonic() - begin
    lab.expect("SELECT counter advanced", delta >= len(tokens), True)
    sample = lab.sql("""SELECT metric, value FROM system.asynchronous_metrics
WHERE metric IN ('MemoryResident','OSMemoryAvailable','OSMemoryTotal') ORDER BY metric""")
    if not sample:
        raise Inconclusive("No periodic OS metric was available")
    lab.events.append(dict(finding="query gauges", before=baseline, during=during, after=after,
                           select_delta=delta, selects_per_second=round(delta / elapsed, 2),
                           includes_observer_queries=True))


def dashboard(lab):
    page = lab.http("dashboard").lower()
    lab.expect("dashboard HTML", "<html" in page and "dashboard" in page, True)
    charts = int(lab.sql("""SELECT count() FROM system.dashboards
WHERE notEmpty(title) AND notEmpty(dashboard) AND notEmpty(trimBoth(query))"""))
    lab.expect("chart definitions available", charts > 0, True)
    lab.sql("SELECT dashboard, title, query FROM system.dashboards ORDER BY dashboard, title LIMIT 3")
    lab.events.append(dict(finding="dashboard", nonempty_charts=charts))


def history(lab):
    lab.sql("""SELECT name, type, default_kind FROM system.columns WHERE database='system'
AND table='metric_log' AND name IN ('metrics','CurrentMetric_Query')""")
    start = int(lab.sql("SELECT toUnixTimestamp(now())"))
    # Generate activity even when this is the first case in an isolated run.
    lab.sql(SLOW, query_id=lab.token("spike"))
    for _ in range(12):
        lab.sql("SELECT 1")
    lab.sql("SYSTEM FLUSH LOGS")
    end = int(lab.sql("SELECT toUnixTimestamp(now())")) - 1
    window = f"WHERE toUnixTimestamp(event_time) BETWEEN {start} AND {end}"
    logs = [f"SELECT count(), max(CurrentMetric_Query) FROM system.metric_log {window}",
            f"SELECT count() FROM system.asynchronous_metric_log {window}"]
    previous = [lab.sql(q) for q in logs]
    if any(int(v) == 0 for v in previous[0].split()) or int(previous[1]) == 0:
        raise Inconclusive("Missing metric history before restart")
    counter = int(lab.sql(COUNTER))
    lab.compose("restart", "single")
    lab.health()
    reset = int(lab.sql(COUNTER))
    lab.expect("startup counter reset", reset < counter, True)
    for query, before in zip(logs, previous):
        lab.expect("retained pre-restart samples", lab.sql(query), before)
    lab.sql("SELECT 1")
    lab.expect("new SELECTs counted", int(lab.sql(COUNTER)) > reset, True)
    lab.events.append(dict(finding="retained metrics", interval_epoch=[start, end],
                           samples=previous, selects_before=counter, selects_after=reset))


def transactions(lab):
    lab.sql("""CREATE TABLE transactions (id UInt64, category UInt8, amount UInt32, day Date)
ENGINE=MergeTree ORDER BY id""")
    lab.sql(f"""INSERT INTO transactions SELECT number, number % 32, cityHash64(number) % 100000,
toDate('2026-01-01') + toUInt32(number % 28) FROM numbers({lab.budget.rows})
SETTINGS max_insert_threads=1, max_threads=1""")
    lab.expect("fixture rows", int(lab.sql("SELECT count() FROM transactions")), lab.budget.rows)


def threads(lab):
    transactions(lab)
    lab.sql("SELECT name, value FROM system.settings WHERE name='max_threads'")
    templates = {"lookup": "SELECT id FROM transactions LIMIT 10",
                 "scan": "SELECT category, sum(amount), count() FROM transactions GROUP BY category ORDER BY category"}
    expected = None
    windows = {}
    for kind, template in templates.items():
        for cap in (1, lab.budget.cpus):
            label = f"{kind}-{cap}"
            query = f"{template} SETTINGS max_threads={cap}"
            lab.sql("EXPLAIN PIPELINE " + query)
            lab.sql(query)
            windows[label] = []
            for i in range(5):
                key = f"{label}-{i}"
                windows[label].append(key)
                out = lab.sql(query, query_id=lab.token(key))
                if kind == "lookup":
                    lab.expect("limited distinct IDs", len(set(out.splitlines())), 10)
                else:
                    if expected is None:
                        expected = out
                        lab.expect("grouped rows", sum(int(s.split()[2]) for s in out.splitlines()),
                                   lab.budget.rows)
                    lab.expect("same aggregates", out, expected)
    for day in ("01", "02"):
        lab.sql(f"SELECT sum(amount) FROM transactions WHERE day=toDate('2026-01-{day}')",
                query_id=lab.token("literal-" + day))
    rows = lab.records([k for keys in windows.values() for k in keys] + ["literal-01", "literal-02"])
    for label, keys in windows.items():
        lab.events.append(dict(window=label, **summary([rows[k] for k in keys])))
    first = rows["literal-01"]["hash"]
    lab.expect("nonzero normalized hash", first != 0, True)
    lab.expect("literal variants share normalized hash", rows["literal-02"]["hash"], first)


def overlaps(a, b):
    return a["start"] < b["finish"] and b["start"] < a["finish"]


def cpu(lab):
    transactions(lab)
    # All concurrent streams share a time window. Use server times
    # to detect overlap and keep the client launch overhead out of latency.
    reference = {}
    for name, competitors, cap in (("baseline", 0, 1),
                                   ("contention", lab.budget.clients - 1, lab.budget.cpus),
                                   ("controlled", lab.budget.clients - 1, 1),
                                   ("recovery", 0, 1)):
        front = "SELECT sum(sipHash64(id, amount)) FROM transactions SETTINGS max_threads=1"
        repeat = 12 if lab.budget.cpus == 2 else 3
        other = f"""SELECT sum(cityHash64(id, amount, iteration)) FROM transactions
ARRAY JOIN range({repeat}) AS iteration SETTINGS max_threads={cap}, max_block_size=8192"""
        if not reference:
            reference["dashboard"] = lab.sql(front)
            reference["background"] = lab.sql(other)

        def run(client):
            role = "background" if client else "dashboard"
            key = f"{name}-{i}-{client}"
            value = lab.sql(other if client else front, query_id=lab.token(key))
            lab.expect(role + " result", value, reference[role])
            return key

        keys = []
        with ThreadPoolExecutor(max_workers=1 + competitors) as pool:
            for i in range(20):
                keys.append(list(pool.map(run, range(1 + competitors))))
        rows = lab.records([key for group in keys for key in group])
        active = [rows[group[0]] for group in keys]
        lab.events.append(dict(window=name, **summary(active)))
        if competitors:
            background = [rows[key] for group in keys for key in group[1:]]
            lab.events.append(dict(window=name + "-background", **summary(background)))
            matched = sum(any(overlaps(rows[g[0]], rows[k]) for k in g[1:]) for g in keys)
            lab.events.append(dict(finding="overlapping dashboard requests", scenario=name,
                                   count=matched, competitor_threads=cap))
            if not matched or not sum(r["cpu"] for r in background):
                raise Inconclusive("Missing overlap or CPU evidence for " + name)


def require_memory_scope(reason, expected):
    """Classify only the exception header from the matching query's code 241 row."""
    if not reason.strip():
        raise Inconclusive(f"No code 241 query_log evidence for the {expected} limit")
    # The spill log projection includes type and code before the exception.
    header = re.match(
        r"^(?:Exception(?:WhileProcessing|BeforeStart)\t241\t)?"
        r"(?:Code: 241\.\s*)?(?:DB::Exception:\s*)?"
        r"(?:(user|query) memory limit exceeded\b|memory limit \(for (user|query)\))",
        reason.strip(), re.IGNORECASE)
    if not header:
        raise Inconclusive(f"Unrecognized memory error for the {expected} limit in query_log")
    actual = (header[1] or header[2]).lower()
    if actual != expected:
        raise Inconclusive(f"Expected the {expected} memory limit, observed the {actual} limit")


def limits(lab):
    server = int(lab.sql("""SELECT value FROM system.server_settings
WHERE name='max_server_memory_usage'"""))
    lab.expect("configured server bytes", server, lab.budget.ram_gib * GIB * 2 // 3)
    lab.sql("""SELECT name, value FROM system.server_settings WHERE name IN
('max_server_memory_usage','max_server_memory_usage_to_ram_ratio') ORDER BY name""")
    read = """SELECT getSetting('max_memory_usage'), getSetting('max_memory_usage_for_user')
SETTINGS max_memory_usage=134217728, max_memory_usage_for_user=201326592"""
    lab.expect("query and user bytes", lab.sql(read), f"{128*MIB}\t{192*MIB}")
    # Two simultaneous requests use the same user settings. The observer is
    # separate from the workload. Headroom is illustrative, never a reservation.
    keys = [lab.token("limit-a"), lab.token("limit-b")]
    slow = SLOW + ", max_memory_usage=134217728, max_memory_usage_for_user=201326592"
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(lab.sql, slow, query_id=key) for key in keys]
        sample = f"""SELECT count(), sum(memory_usage), uniqExact(user)
FROM system.processes WHERE query_id IN ('{keys[0]}','{keys[1]}')"""
        def snapshot():
            n, used, users = map(int, lab.sql(sample).split())
            return (used,) if n == 2 and users == 1 and used > 0 else None
        used, = poll("two tracked requests under one user", snapshot, 6)
        for job in jobs:
            lab.expect("bounded concurrent result", job.result(), "4950")
    lab.events.append(dict(finding="single-server limits", tracked_workload_bytes=used,
                           remaining_user_bytes_upper_bound=max(0, 192*MIB-used),
                           server_ceiling=server, distributed_scope="reference review"))
    # The same allocation is below the query ceiling but above a reduced user budget.
    query = """SELECT sum(cityHash64(repeat(toString(number + 10), 524288)))
FROM numbers(32) SETTINGS max_threads=1, max_block_size=32, max_memory_usage=134217728,
max_memory_usage_for_user="""
    lab.sql(query + str(192*MIB))
    lab.sql(query + str(12*MIB), reject="MEMORY_LIMIT_EXCEEDED", query_id=lab.token("user-limit"))
    lab.sql("SYSTEM FLUSH LOGS")
    error = lab.sql(f"""SELECT exception FROM system.query_log WHERE query_id='{lab.token("user-limit")}'
AND exception_code=241 ORDER BY event_time_microseconds DESC LIMIT 1""")
    require_memory_scope(error, "user")


def processes(lab):
    key = lab.token("live")
    query = """SELECT sum(n) FROM (SELECT number AS n, count() AS c FROM numbers(327680)
WHERE sleepEachRow(0.000015)=0 GROUP BY number) SETTINGS max_threads=1, max_block_size=8192"""
    state = f"SELECT memory_usage, peak_memory_usage FROM system.processes WHERE query_id='{key}'"
    samples = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(lab.sql, query, query_id=key)
        while not job.done():
            raw = lab.sql(state)
            if raw:
                current, peak = map(int, raw.split())
                lab.expect("current within observed peak", current <= peak, True)
                samples.append((current, peak))
            time.sleep(.2)
        lab.expect("aggregation result", job.result(), str(327680 * 327679 // 2))
    if len(samples) < 2 or max(p for _, p in samples) <= 0:
        raise Inconclusive("Insufficient live memory samples")
    lab.expect("finished query left process list", lab.sql(state), "")
    record = lab.records(["live"])["live"]
    lab.expect("tracked memory logged", record["memory"] > 0, True)
    lab.events.append(dict(finding="memory over time", current_and_peak=samples,
                           observed_peak=max(p for _, p in samples), logged_bytes=record["memory"]))


def spill(lab):
    b = lab.budget
    groups = min(2_000_000, b.rows)
    # String keys keep a single-level integer optimization from hiding the spill.
    query = f"""SELECT count(), sum(total), sum(cityHash64(k, total)) FROM
(SELECT concat(toString(number % {groups}), repeat('x',64)) AS k, sum(number) AS total
FROM numbers({b.rows}) GROUP BY k)
SETTINGS max_threads=1, max_block_size=8192, group_by_two_level_threshold=1000,
aggregation_memory_efficient_merge_threads=1, max_bytes_ratio_before_external_group_by=0,
max_temporary_data_on_disk_size_for_query={b.ram_gib * 256 * MIB}"""
    def attempt(name, memory, threshold, reject=None):
        return lab.sql(query + f", max_memory_usage={memory*MIB}, max_bytes_before_external_group_by={threshold*MIB}",
                       query_id=lab.token(name), reject=reject, timeout=180)

    baseline = attempt("reference", b.ram_gib * 256, 0)
    lab.expect("groups and sum", list(map(int, baseline.split()[:2])),
               [groups, b.rows * (b.rows - 1) // 2])
    attempt("restricted", b.query_mib, 0, "MEMORY_LIMIT_EXCEEDED")
    lab.sql("SYSTEM FLUSH LOGS")
    reason = lab.sql(f"""SELECT type, exception_code, exception FROM system.query_log
WHERE query_id='{lab.token("restricted")}' AND exception_code=241
ORDER BY event_time_microseconds DESC LIMIT 1""")
    require_memory_scope(reason, "query")
    lab.expect("spilled result matches reference", attempt("external", b.query_mib, b.spill_mib), baseline)
    rows = lab.records(["reference", "external"])
    for name, record in rows.items():
        lab.events.append(dict(window=name, **summary([record])))
    record = rows["external"]
    if any(rows["reference"][k] for k in ("spill_parts", "spill_bytes", "external_bytes")):
        raise Inconclusive("Reference aggregation also used external processing")
    if not (record["spill_parts"] or record["spill_bytes"] or record["external_bytes"]):
        raise Inconclusive("No external aggregation writes recorded")
    lab.events.append(dict(finding="external aggregation", exception_code=241,
                           spill_parts=record["spill_parts"], compressed_bytes=record["spill_bytes"],
                           external_processing_bytes=record["external_bytes"]))
