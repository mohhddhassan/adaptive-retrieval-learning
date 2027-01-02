"""Recovery points made only from synthetic data within one project."""
from contextlib import contextmanager
import time

from cluster import CommandError
from topology import VERSION
from ops_environment import PREVIOUS

ARCHIVE_PATH = "/var/lib/clickhouse/backups/"
TOTALS = "SELECT count(), sum(id), sum(cityHash64(id, label)), max(id) FROM "


def fixture(lab):
    # Pin the part boundaries so the incrementals reuse the original files.
    lab.sql("CREATE TABLE orders (id UInt64, label String) ENGINE=MergeTree ORDER BY id")
    lab.sql("INSERT INTO orders SELECT number, toString(number) FROM numbers(1000)")
    lab.sql("SELECT name, path FROM system.disks WHERE name IN ('archive','default') ORDER BY name")
    lab.expect("archive disk", lab.sql("SELECT path FROM system.disks WHERE name='archive'"), ARCHIVE_PATH)
    lab.expect("separate volume", lab.tool("ch1", "bash", "-ec",
        "grep -c ' /var/lib/clickhouse/backups ' /proc/self/mountinfo"), "1")


def save_point(lab, name, base=None):
    state = lab.sql(TOTALS + "orders")
    sql = f"BACKUP TABLE lab_ops.orders TO Disk('archive','{name}.zip')"
    if base:
        sql += f" SETTINGS base_backup=Disk('archive','{base}.zip')"
    result = lab.sql(sql, timeout=120)
    lab.expect("backup completion " + name, "BACKUP_CREATED" in result, True)
    return state


def recover(lab, name, table, expected):
    start = time.monotonic()
    result = lab.sql(f"RESTORE TABLE lab_ops.orders AS {table} FROM Disk('archive','{name}.zip')",
                     timeout=120)
    lab.expect("restore completion", "RESTORED" in result, True)
    lab.expect("recovered rows and checksum", lab.sql(TOTALS + table), expected)
    lab.events.append(dict(recovery_point=name, max_event_id=int(expected.split()[-1]),
                           verified_restore_seconds=round(time.monotonic()-start, 3)))


@contextmanager
def hidden(lab, name):
    if name not in ("sunday", "monday"):
        raise ValueError(name)
    source = ARCHIVE_PATH + name + ".zip"
    lab.tool("ch1", "mv", "--", source, source + ".held")
    try:
        yield
    finally:
        lab.tool("ch1", "mv", "--", source + ".held", source)


def monday(lab):
    # Use server-side data generation. Never replay an insert with an unknown outcome.
    token = lab.project + "-monday"
    try:
        lab.sql("INSERT INTO orders SELECT toUInt64(1000), 'monday'", query_id=token, timeout=120)
    except CommandError:
        try:
            lab.sql("SYSTEM FLUSH LOGS", timeout=15)
            lab.sql(f"""SELECT type, exception_code, written_rows FROM system.query_log
WHERE query_id='{token}' ORDER BY event_time_microseconds""", timeout=15)
            lab.sql("SELECT count() FROM orders WHERE id=1000", timeout=15)
        except CommandError as exc:
            lab.events.append(dict(diagnostics_error=str(exc)))
        raise
    lab.expect("one new row before incremental", lab.sql(
        "SELECT count(), countIf(id=1000 AND label='monday') FROM orders"), "1001\t1")


PROBE = ARCHIVE_PATH + "permission_probe"
BLOCKED = "BACKUP TABLE lab_ops.orders TO Disk('archive','permission_probe/blocked')"
RETRY = "BACKUP TABLE lab_ops.orders TO Disk('archive','permission_probe/recovered')"


def permission_error(message):
    # Ignore the echoed query. A timeout, an unapproved disk or an unrelated
    # permission error must never satisfy the filesystem probe.
    detail = message.partition("(query:")[0]
    if ("Received exception from server" in detail and "permission_probe" in detail
            and ("Code:" in detail or "DB::Exception" in detail)):
        for token in ("Permission denied", "permission denied", "EACCES"):
            if token in detail:
                return token
    return None


def permission_probe(lab):
    # The fixture already verified the separate archive mount. Create a new
    # child as the server account, never chmod a volume root or a host path.
    def service(script):
        return lab.compose("exec", "-T", "--user", "clickhouse", "ch1", "bash", "-ec",
                           'test "$(id -u)" != 0 && test ! -L "$1" || exit 1\n' + script,
                           "archive-test", PROBE)

    service('mkdir -m 700 -- "$1"')
    try:
        service('chmod 500 -- "$1"\ntest ! -w "$1"')
        lab.expect("restricted archive mode", service('stat -c %a -- "$1"'), "500")
        try:
            lab.sql(BLOCKED, timeout=120)
        except CommandError:
            event = lab.events[-1]
            token = permission_error(event.get("error", ""))
            if not token or event.get("sql") != BLOCKED:
                raise
            event["expected_error"] = token
        else:
            raise AssertionError("Backup unexpectedly wrote to restricted directory")
    finally:
        service('chmod 700 -- "$1"\ntest -w "$1"')
        lab.expect("restored archive mode", service('stat -c %a -- "$1"'), "700")
    result = lab.sql(RETRY, timeout=120)
    lab.expect("backup after permission recovery", "BACKUP_CREATED" in result, True)


def backup(lab):
    fixture(lab)
    lab.sql("BACKUP TABLE orders TO Disk('default','blocked.zip')",
            reject=("BAD_ARGUMENTS", "INVALID_CONFIG_PARAMETER", "ACCESS_DENIED",
                    "UNSUPPORTED_METHOD", "INVALID_BACKUP_DESTINATION"))
    detail = lab.events[-1]["error"].lower()
    lab.expect("unapproved disk rejection", "disk" in detail and "allow" in detail, True)
    lab.sql("SYSTEM STOP MERGES orders")
    try:
        save_point(lab, "sunday")
        monday(lab)
        save_point(lab, "monday", "sunday")
    finally:
        lab.sql("SYSTEM START MERGES orders")
    lab.sql("""SELECT name, status, num_files, total_size, compressed_size FROM system.backups
WHERE status='BACKUP_CREATED' ORDER BY name""")
    lab.expect("two completed copies", lab.sql(
        "SELECT count() FROM system.backups WHERE status='BACKUP_CREATED'"), "2")
    permission_probe(lab)


def restore(lab):
    fixture(lab)
    lab.sql("SYSTEM STOP MERGES orders")
    try:
        save_point(lab, "sunday")
        lab.sql("INSERT INTO orders VALUES (1000,'monday')")
        monday = save_point(lab, "monday", "sunday")
        lab.sql("INSERT INTO orders VALUES (1001,'tuesday')")
        tuesday = save_point(lab, "tuesday", "sunday")
        lab.sql("INSERT INTO orders VALUES (1002,'later')")
        latest = save_point(lab, "unrelated")
        recover(lab, "monday", "restored_mon", monday)
        with hidden(lab, "monday"):
            recover(lab, "tuesday", "restored_tue", tuesday)
        with hidden(lab, "sunday"):
            lab.sql("RESTORE TABLE lab_ops.orders AS missing_base FROM Disk('archive','tuesday.zip')",
                    reject=("BACKUP_NOT_FOUND", "NO_BASE_BACKUP", "BACKUP_DAMAGED",
                            "FILE_DOESNT_EXIST", "CANNOT_OPEN_FILE", "BACKUP_ENTRY_NOT_FOUND",
                            "CANNOT_READ_ALL_DATA", "NOT_FOUND"))
            error = lab.events[-1]["error"].lower()
            lab.expect("missing dependency identified", "sunday.zip" in error or "base backup" in error, True)
        recover(lab, "tuesday", "restored_again", tuesday)
        lab.expect("source preserved", lab.sql(TOTALS + "orders"), latest)
        lab.events.append(dict(events_after_checkpoint=int(latest.split()[-1])-int(tuesday.split()[-1])))
    finally:
        lab.sql("SYSTEM START MERGES orders")


def config(lab):
    # The same read-only fragment and volume survive a real binary replacement.
    lab.sql("CREATE TABLE marker (id UInt8) ENGINE=MergeTree ORDER BY id")
    lab.sql("INSERT INTO marker VALUES (7)")
    previous = lab.identify("ch1")
    for image in (PREVIOUS, None):
        if image is None:
            lab.replace("ch1")
            lab.expect("new container", lab.identify("ch1") != previous, True)
        lab.expect("fragment setting", lab.sql(
            "SELECT value FROM system.server_settings WHERE name='max_concurrent_queries'"), "37")
        lab.expect("native port", lab.sql("SELECT tcpPort()"), "9011")
        lab.expect("data retained", lab.sql("SELECT id FROM marker"), "7")


def versions(lab):
    fixture(lab)
    before = save_point(lab, "before")
    lab.replace("ch1")
    lab.expect("target version", lab.sql("SELECT version()"), VERSION)
    lab.expect("target reads original", lab.sql(TOTALS + "orders"), before)
    lab.sql("INSERT INTO orders VALUES (1000,'post-upgrade')")
    lab.expect("target writable", lab.sql("SELECT count() FROM orders"), "1001")
    # Never mount upgraded data on an older binary.
    lab.replace("ch1", PREVIOUS, fresh=True)
    lab.expect("original database absent on clean store", lab.sql("SELECT count() FROM system.databases WHERE name='lab_ops'"), "0")
    recover(lab, "before", "default.recovered", before)
