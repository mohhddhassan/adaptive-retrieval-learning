"""Storage diagnostics confined to disposable volumes and verified tmpfs mounts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import time

from cluster import poll
from perf_lab import MIB
from runner import Inconclusive


def placement(lab, table):
    return lab.sql(f"""SELECT disk_name, sum(rows) FROM system.parts WHERE active
AND database=currentDatabase() AND table='{table}' GROUP BY disk_name ORDER BY disk_name""")


def moves(lab):
    lab.sql("SELECT table, part_name FROM system.moves WHERE database=currentDatabase()")
    lab.sql("SYSTEM FLUSH LOGS")
    lab.sql("""SELECT table, part_name, disk_name, event_type FROM system.part_log
WHERE database=currentDatabase() AND event_type IN ('NewPart','MovePart') ORDER BY event_time_microseconds""")


@contextmanager
def pause(lab, action, table):
    lab.sql(f"SYSTEM STOP {action} {table}")
    try:
        yield
    finally:
        lab.sql(f"SYSTEM START {action} {table}")


def reader(lab):
    lab.sql("""CREATE TABLE held (id UInt64) ENGINE=MergeTree ORDER BY id
SETTINGS storage_policy='hot_cold', old_parts_lifetime=1""")
    key = lab.token("reader")
    running = f"SELECT count() FROM system.processes WHERE query_id='{key}' AND read_rows>0"
    with ThreadPoolExecutor(max_workers=1) as pool:
        # Keep both inputs active until the reader has taken its snapshot.
        with pause(lab, "MERGES", "held"):
            for offset in (0, 50000):
                lab.sql(f"INSERT INTO held SELECT number FROM numbers({offset},50000)")
            lab.expect("input parts", lab.count("held"), 2)
            lab.parts("held")
            job = pool.submit(lab.sql, """SELECT sum(id + sleepEachRow(0.00012)) FROM held
SETTINGS max_threads=1, max_block_size=4096""", query_id=key)
            poll("active reader", lambda: lab.sql(running) == "1", 8)
        lab.sql("OPTIMIZE TABLE held FINAL")
        lab.expect("merged output", lab.count("held"), 1)
        time.sleep(2.1)
        held = lab.sql("""SELECT name, refcount, dateDiff('second', remove_time, now()) AS age
FROM system.parts WHERE database=currentDatabase() AND table='held'
AND active=0 AND refcount>2 AND age>1 ORDER BY name""")
        if not held or lab.sql(running) != "1":
            raise Inconclusive("No retained inactive part observed during the active read")
        lab.events.append(dict(finding="inactive parts retained by reader", parts=held))
        lab.expect("snapshot sum", job.result(), "4999950000")
    lab.expect("reader exited", lab.sql(running), "0")
    lab.parts("held")


def policy(lab):
    mapping = lab.sql("""SELECT volume_name, arrayStringConcat(disks, ',')
FROM system.storage_policies WHERE policy_name='hot_cold' ORDER BY volume_priority""")
    lab.expect("volume order", mapping, "hot\thot\ncold\tcold")
    lab.sql("""CREATE TABLE placed (id UInt64) ENGINE=MergeTree ORDER BY id
SETTINGS storage_policy='hot_cold'""")
    lab.sql("INSERT INTO placed SELECT number FROM numbers(10000)")
    lab.expect("initial disk", placement(lab, "placed"), "hot\t10000")
    part = lab.sql("""SELECT name FROM system.parts WHERE database=currentDatabase()
AND table='placed' AND active""")
    lab.sql(f"ALTER TABLE placed MOVE PART '{part}' TO VOLUME 'cold'")
    lab.expect("destination disk", placement(lab, "placed"), "cold\t10000")
    lab.expect("rows after move", lab.sql("SELECT count(), sum(id) FROM placed"), "10000\t49995000")
    moves(lab)
    lab.events.append(dict(finding="manual movement", part=part, source="hot", destination="cold"))
    reader(lab)


def disk_state(lab, stage):
    output = lab.sql("""SELECT name, total_space, free_space, unreserved_space, keep_free_space
FROM system.disks WHERE name IN ('hot','cold') ORDER BY name""")
    disks = {}
    for line in output.splitlines():
        name, total, free, available, withheld = line.split()
        disks[name] = dict(total=int(total), free=int(free), available=int(available),
                           reserved=int(free)-int(available), withheld=int(withheld))
    lab.events.append(dict(finding="disk capacity", stage=stage, disks=disks))
    return disks


@contextmanager
def pressure(lab):
    # Check actual mount type, exact size, ClickHouse paths and current free
    # bytes immediately before creating one bounded, exclusive scratch file.
    free = lab.disks()["hot"]
    count = free // MIB - 3
    if not 0 < count <= lab.budget.hot_mib - 3:
        raise Inconclusive("Insufficient room for the bounded hot-volume fixture")
    path = "/arl-hot/" + lab.project + ".pad"
    try:
        lab.command("dd", "if=/dev/zero", "of=" + path, "bs=1048576", f"count={count}",
                    "conv=excl", "status=none")
        yield
    finally:
        lab.command("rm", "-f", "--", path)


def space(lab):
    lab.sql("""SELECT policy_name, volume_name, max_data_part_size, move_factor
FROM system.storage_policies WHERE policy_name IN ('hot_cold','limited') ORDER BY policy_name, volume_priority""")
    for table, policy_name in (("eligible", "hot_cold"), ("fallback", "hot_cold"), ("blocked", "limited")):
        lab.sql(f"""CREATE TABLE {table} (id UInt64, payload FixedString(128) CODEC(NONE))
ENGINE=MergeTree ORDER BY id SETTINGS storage_policy='{policy_name}'""")
    small = "INSERT INTO eligible SELECT number, toFixedString(toString(number),128) FROM numbers(8192)"
    large = """SELECT number, toFixedString(toString(number),128) FROM numbers(65536)
SETTINGS max_threads=1, max_insert_threads=1, max_block_size=65536"""
    lab.sql(small)
    lab.expect("normal placement", placement(lab, "eligible"), "hot\t8192")
    before = disk_state(lab, "normal")
    if before["hot"]["available"] * 10 <= before["hot"]["total"]:
        raise Inconclusive("Hot volume already under pressure")
    with pressure(lab):
        with_pressure = disk_state(lab, "pressure")
        hot = with_pressure["hot"]
        if hot["available"] * 10 >= hot["total"] or with_pressure["cold"]["available"] < 16*MIB:
            raise Inconclusive("Required hot and cold capacities were not observed")
        # A part of at least 8 MiB cannot fit in the ~3 MiB hot headroom.
        lab.sql("INSERT INTO fallback " + large)
        lab.expect("fallback disk", placement(lab, "fallback"), "cold\t65536")
        lab.sql("INSERT INTO blocked " + large, reject="NOT_ENOUGH_SPACE")
        lab.expect("no partial insert", lab.sql("SELECT count() FROM blocked"), "0")
        poll("automatic move below 10 percent free",
             lambda: placement(lab, "eligible") == "cold\t8192", 90)
        lab.expect("moved rows", lab.sql("SELECT sum(id) FROM eligible"), "33550336")
        moves(lab)
    after = disk_state(lab, "released")
    lab.expect("released pressure", after["hot"]["free"] > hot["free"], True)


def tiering(lab):
    lab.sql("""SELECT policy_name, volume_name, perform_ttl_move_on_insert
FROM system.storage_policies WHERE policy_name IN ('hot_cold','deferred') ORDER BY policy_name, volume_priority""")
    for table, policy_name, ages, initial, final in (
            ("young", "hot_cold", [10, 20, 30], "hot", "hot"),
            ("old", "hot_cold", [100, 110, 120], "cold", "cold"),
            ("mixed", "hot_cold", [45, 100, 120], "hot", "hot"),
            ("later", "deferred", [100, 110, 120], "hot", "cold")):
        lab.sql(f"""CREATE TABLE {table} (id UInt64, event_date Date) ENGINE=MergeTree
ORDER BY id TTL event_date + INTERVAL 90 DAY TO VOLUME 'cold'
SETTINGS storage_policy='{policy_name}'""")
        with pause(lab, "MOVES", table):
            values = ",".join(f"({i},today()-{days})" for i, days in enumerate(ages))
            lab.sql(f"INSERT INTO {table} VALUES {values}")
            lab.expect("one age cohort part", lab.count(table), 1)
            lab.expect(table + " insertion disk", placement(lab, table), initial + "\t3")
        poll(table + " TTL placement", lambda: placement(lab, table) == final + "\t3", 90)
        lab.expect("contents after placement",
                   lab.sql(f"SELECT id, dateDiff('day',event_date,today()) FROM {table} ORDER BY id"),
                   "\n".join(f"{i}\t{age}" for i, age in enumerate(ages)))
        lab.events.append(dict(finding="TTL placement", table=table, ages=ages, initial=initial, final=final))
    lab.expect("mixed part remains hot", placement(lab, "mixed"), "hot\t3")
    moves(lab)
