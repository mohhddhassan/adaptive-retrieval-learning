import time

from runner import Inconclusive


def parts(lab):
    lab.sql("""CREATE TABLE events (d Date, id UInt64)
ENGINE = MergeTree PARTITION BY toYYYYMM(d) ORDER BY id""")
    lab.sql("SYSTEM STOP MERGES events")
    try:
        for months in (1, 2, 12):
            before = lab.count("events")
            lab.sql(f"""INSERT INTO events SETTINGS async_insert=0
SELECT addMonths(toDate('2026-01-01'), number), number FROM numbers({months})""")
            lab.parts("events")
            lab.expect("parts created", lab.count("events") - before, months)
            lab.expect("months", lab.sql("SELECT uniqExact(toYYYYMM(d)) FROM events"), str(months))
    finally:
        lab.sql("SYSTEM START MERGES events")


def ordering(lab):
    lab.sql("""CREATE TABLE scans (depot UInt32, scan_time DateTime)
ENGINE = MergeTree ORDER BY (depot, scan_time)""")
    lab.sql("""INSERT INTO scans VALUES (8,'2026-01-01 09:00:00'),(7,'2026-01-01 10:00:00'),
(7,'2026-01-01 08:00:00'),(8,'2026-01-01 07:00:00')""")
    lab.expect("single part", lab.count("scans"), 1)
    lab.expect("stored sequence", lab.sql("""SELECT depot, toHour(scan_time)
FROM scans ORDER BY _part_offset"""), "7\t8\n7\t10\n8\t7\n8\t9")


def pruning(lab):
    for table, settings in [("baseline", ""), ("fixed_rows", " SETTINGS index_granularity_bytes=0"),
                            ("adaptive", " SETTINGS index_granularity_bytes=1048576")]:
        wide = table == "adaptive"
        n = 32768 if wide else 1000000
        lab.sql(f"""CREATE TABLE {table} (customer_id UInt64, event_time DateTime,
amount UInt32, padding String) ENGINE = MergeTree ORDER BY (customer_id,event_time){settings}""")
        lab.sql(f"""INSERT INTO {table}
SELECT intDiv(number,100), toDateTime('2026-01-01 00:00:00') + (number % 30)*86400,
number % 1000, repeat('x',{512 if wide else 0}) FROM numbers({n})""")
        stats = lab.sql(f"""SELECT sum(rows_in_granule), max(rows_in_granule)
FROM mergeTreeIndex('{lab.db}', '{table}')""")
        total, largest = map(int, stats.split())
        lab.expect("rows", total, n)
        lab.expect("granularity", 0 < largest < 8192 if wide else largest == 8192, True)
    import re
    counts = []
    for predicate in ["customer_id=42", "event_time >= '2026-01-15'", "amount=500"]:
        query = f"""SELECT sum(amount) FROM baseline WHERE {predicate}
SETTINGS use_query_condition_cache=0, use_skip_indexes_on_data_read=0"""
        plan = lab.sql("EXPLAIN indexes = 1 " + query)
        lab.sql(query)
        matches = re.findall(r"Granules:\s*(\d+)/(\d+)", plan)
        if not matches:
            raise Inconclusive("No granule counts in plan")
        counts.append(int(matches[-1][0]))
    lab.expect("leading key prunes more than amount", counts[0] < counts[2], True)


def batching(lab):
    for size in (1, 10, 100):
        table = f"group_{size}"
        lab.sql(f"CREATE TABLE {table} (id UInt64) ENGINE = MergeTree ORDER BY id")
        lab.sql(f"SYSTEM STOP MERGES {table}")
        try:
            for start in range(0, 100, size):
                lab.sql(f"""INSERT INTO {table} SETTINGS async_insert=0
SELECT number FROM numbers({start}, {size})""")
            lab.expect("initial parts", lab.count(table), 100 // size)
            lab.expect("unique rows", lab.sql(f"SELECT uniqExact(id) FROM {table}"), "100")
            lab.parts(table)
        finally:
            lab.sql(f"SYSTEM START MERGES {table}")


def observe_merges(lab, initial, timeout=60):
    """Only count completed merges observed before OPTIMIZE."""
    start = time.monotonic()
    while True:
        sample = lab.sql("""SELECT count(), countIf(level > 0), sum(rows),
    (SELECT count() FROM system.merges WHERE database=currentDatabase() AND table='bulk')
FROM system.parts WHERE database=currentDatabase() AND table='bulk' AND active""")
        active, merged, rows, running = map(int, sample.split())
        elapsed = time.monotonic() - start
        lab.events.append(dict(phase="background", elapsed_seconds=round(elapsed, 3),
                               active_parts=active, merged_parts=merged,
                               rows=rows, running_merges=running))
        # This fixture starts with one row per part.
        lab.expect("rows during merge", rows, initial)
        if active < initial and merged > 0:
            return True
        if elapsed >= timeout:
            return False
        time.sleep(min(2, timeout - elapsed))


def merges(lab):
    lab.sql("CREATE TABLE bulk (p UInt8,id UInt64) ENGINE = MergeTree PARTITION BY p ORDER BY id")
    lab.sql("SYSTEM STOP MERGES bulk")
    batches = 8
    initial = 2 * batches
    try:
        for i in range(batches):
            lab.sql(f"INSERT INTO bulk VALUES (1,{i}),(2,{i})")
        lab.parts("bulk")
        lab.expect("initial parts", lab.count("bulk"), initial)
    finally:
        lab.sql("SYSTEM START MERGES bulk")
    natural = observe_merges(lab, initial)
    lab.parts("bulk")
    lab.events.append(dict(phase="before_optimize", natural_merge_observed=natural))
    lab.sql("OPTIMIZE TABLE bulk FINAL")
    lab.parts("bulk")
    expected = "\n".join(f"{p}\t{batches}\t{sum(range(batches))}" for p in (1, 2))
    lab.expect("per partition", lab.sql("""SELECT p,count(),sum(id) FROM bulk
GROUP BY p ORDER BY p"""), expected)
    lab.expect("merged parts", lab.sql("""SELECT count(), min(level)>0 FROM system.parts
WHERE database=currentDatabase() AND table='bulk' AND active"""), "2\t1")
    if not natural:
        raise Inconclusive("Forced consolidation only. No natural merge observed in polling window.")


def replacement(lab):
    lab.sql("""CREATE TABLE versions (id UInt64, name String, version UInt64)
ENGINE = ReplacingMergeTree(version) ORDER BY id""")
    lab.sql("SYSTEM STOP MERGES versions")
    expected = "101\tAlicia\t7\n102\tBob\t1"
    try:
        for values in ["(101,'Alice',5)", "(101,'Alicia',7)", "(101,'Ally',6)", "(102,'Bob',1)"]:
            lab.sql("INSERT INTO versions VALUES " + values)
        lab.expect("raw rows", lab.sql("SELECT count() FROM versions"), "4")
        lab.expect("query time", lab.sql("SELECT * FROM versions FINAL ORDER BY id"), expected)
    finally:
        lab.sql("SYSTEM START MERGES versions")
    lab.sql("OPTIMIZE TABLE versions FINAL")
    lab.expect("consolidated", lab.sql("SELECT * FROM versions ORDER BY id"), expected)


def update(lab):
    lab.sql("""CREATE TABLE parcels (scan_time DateTime, parcel_id UInt64, city String, depot UInt32)
ENGINE = MergeTree PARTITION BY toYYYYMM(scan_time) ORDER BY (depot,parcel_id)""")
    lab.sql("""INSERT INTO parcels VALUES
('2026-01-01 00:00:00',101,'Delhi',1),('2026-01-02 00:00:00',102,'Pune',2)""")
    lab.sql("ALTER TABLE parcels UPDATE city='Chennai' WHERE parcel_id=101 SETTINGS mutations_sync=1")
    for change in ["depot=10", "scan_time=toDateTime('2026-02-03 00:00:00')"]:
        lab.sql(f"ALTER TABLE parcels UPDATE {change} WHERE parcel_id=101", reject="CANNOT_UPDATE_COLUMN")
    lab.expect("cities", lab.sql("SELECT parcel_id,city FROM parcels ORDER BY parcel_id"),
               "101\tChennai\n102\tPune")
    lab.expect("mutation done", lab.sql("""SELECT countIf(is_done)>0 FROM system.mutations
WHERE database=currentDatabase() AND table='parcels'"""), "1")


def delete(lab):
    for table in ("light", "heavy"):
        lab.sql(f"""CREATE TABLE {table} (customer_id UInt64, id UInt64)
ENGINE = MergeTree ORDER BY id SETTINGS min_bytes_for_wide_part=0, min_rows_for_wide_part=0""")
        lab.sql(f"INSERT INTO {table} SELECT number%1000, number FROM numbers(100000)")
        query = f"SELECT count(),countIf(customer_id=42),sum(id) FROM {table}"
        lab.expect("initial", lab.sql(query), "100000\t100\t4999950000")
        lab.parts(table)
        if table == "light":
            lab.sql("DELETE FROM light WHERE customer_id=42 SETTINGS lightweight_deletes_sync=1")
        else:
            lab.sql("ALTER TABLE heavy DELETE WHERE customer_id=42 SETTINGS mutations_sync=1")
        lab.parts(table)
        lab.expect("visible", lab.sql(query), "99900\t0\t4994995800")
        lab.sql(f"OPTIMIZE TABLE {table} FINAL")
        lab.parts(table)
        lab.expect("after merge", lab.sql(query), "99900\t0\t4994995800")
