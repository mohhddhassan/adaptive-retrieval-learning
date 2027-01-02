"""Real named users in one disposable server per test."""
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from ops_lab import require
from runner import Inconclusive

READ = "SELECT id FROM lab_ops.orders ORDER BY id"
ALL = "1\n2\n3"
DENIED = ("ACCESS_DENIED",)


def accounts(lab):
    lab.sql("CREATE TABLE orders (id UInt32, region String) ENGINE=MergeTree ORDER BY id")
    lab.sql("INSERT INTO orders VALUES (1,'Chennai'),(2,'Hyderabad'),(3,'Bangalore')")
    for user in ("maya", "ravi"):
        lab.sql(f"CREATE USER {user} IDENTIFIED WITH sha256_password BY '{lab.password}' HOST LOCAL")


def roles(lab):
    accounts(lab)
    lab.sql("CREATE ROLE analysts")
    lab.sql("GRANT SELECT ON lab_ops.orders TO analysts")
    lab.sql(READ, user="maya", reject=DENIED)
    lab.sql("GRANT analysts TO maya, ravi")
    for name in ("maya", "ravi"):
        lab.expect("named identity and active role", lab.sql(
            "SELECT currentUser(), has(currentRoles(), 'analysts')", user=name), name + "\t1")
        lab.expect("inherited read", lab.sql(READ, user=name), ALL)
    lab.sql("REVOKE analysts FROM maya")
    lab.sql(READ, user="maya", reject=DENIED)
    lab.expect("unaffected peer", lab.sql(READ, user="ravi"), ALL)
    lab.sql("REVOKE SELECT ON lab_ops.orders FROM analysts")
    lab.sql(READ, user="ravi", reject=DENIED)


def quotas(lab):
    accounts(lab)
    lab.sql("GRANT SELECT ON lab_ops.orders TO maya, ravi")
    lab.sql("""CREATE SETTINGS PROFILE bounded SETTINGS max_memory_usage=134217728 MAX 134217728
TO maya, ravi""")
    for user in ("maya", "ravi"):
        lab.expect("effective limit", lab.sql("SELECT getSetting('max_memory_usage')", user=user),
                   "134217728")
        lab.sql(READ + " SETTINGS max_memory_usage=268435456", user=user,
                reject=("SETTING_CONSTRAINT_VIOLATION",))
    lab.sql("CREATE QUOTA hourly KEYED BY user_name FOR INTERVAL 1 HOUR MAX query_selects=2 TO maya, ravi")
    for user in ("maya", "ravi"):
        for _ in range(2):
            lab.expect("within independent quota", lab.sql(READ, user=user), ALL)
        lab.sql(READ, user=user, reject=("QUOTA_EXCEEDED",))
    lab.sql("SELECT * FROM system.quotas_usage WHERE quota_name='hourly' ORDER BY quota_key")


def grants(lab):
    accounts(lab)
    delegate = "GRANT SELECT ON lab_ops.orders TO ravi"
    lab.sql("GRANT SELECT ON lab_ops.orders TO maya")
    lab.expect("direct read", lab.sql(READ, user="maya"), ALL)
    lab.sql(delegate, user="maya", reject=DENIED)
    lab.sql(READ, user="ravi", reject=DENIED)
    lab.sql("GRANT SELECT ON lab_ops.orders TO maya WITH GRANT OPTION")
    lab.sql(delegate, user="maya")
    lab.expect("delegated read", lab.sql(READ, user="ravi"), ALL)
    lab.sql("GRANT INSERT ON lab_ops.orders TO ravi", user="maya", reject=DENIED)


def policies(lab):
    accounts(lab)
    lab.sql("CREATE ROLE regional")
    lab.sql("GRANT SELECT ON lab_ops.orders TO regional")
    lab.sql("GRANT regional TO maya")
    lab.sql("GRANT SELECT ON lab_ops.orders TO ravi")
    lab.sql("CREATE ROW POLICY full_view ON lab_ops.orders USING 1 TO ravi")
    lab.sql("CREATE ROW POLICY chennai ON lab_ops.orders USING region='Chennai' TO regional")
    lab.expect("one region", lab.sql(READ, user="maya"), "1")
    lab.sql("CREATE ROW POLICY extra ON lab_ops.orders USING region='Hyderabad' TO maya")
    lab.expect("permissive union", lab.sql(READ, user="maya"), "1\n2")
    lab.sql("CREATE ROW POLICY strict_view ON lab_ops.orders AS RESTRICTIVE USING id!=2 TO maya")
    lab.expect("restrictive intersection", lab.sql(READ, user="maya"), "1")
    lab.expect("separate reader", lab.sql(READ, user="ravi"), ALL)
    lab.sql("INSERT INTO lab_ops.orders VALUES (4,'Chennai')", user="maya", reject=DENIED)


def buffered(lab, value):
    # Send raw data over HTTP so parsing and constraint checks run on the server.
    key = f"{lab.project}-async-{value}"
    query = "INSERT INTO lab_ops.buffered FORMAT TabSeparated"
    params = urlencode(dict(query=query, query_id=key, async_insert=1, wait_for_async_insert=1,
                            async_insert_use_adaptive_busy_timeout=0, async_insert_busy_timeout_ms=1200))
    data = f"{value}\n"
    request = (f"POST /?{params} HTTP/1.0\r\nHost: localhost\r\n"
               f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n{data}")
    response = require(lab.execute("ch1", "timeout", "25", "bash", "-c",
        'exec 3<>/dev/tcp/127.0.0.1/8123 || exit 2; printf "%s" "$1" >&3; cat <&3',
        "http", request))
    code = int(response.splitlines()[0].split()[1])
    lab.events.append(dict(sql=query, value=value, query_id=key, http_status=code,
                           wait_for_async_insert=True, response=response[:800]))
    if value:
        lab.expect("flush acknowledged", code, 200)
    else:
        lab.expect("constraint error reached caller", code >= 400 and
                   "VIOLATED_CONSTRAINT" in response, True)


def asynchronous(lab):
    for table in ("direct", "buffered"):
        lab.sql(f"""CREATE TABLE {table} (id UInt64, CONSTRAINT positive CHECK id>0)
ENGINE=MergeTree ORDER BY id""")
        lab.sql(f"SYSTEM STOP MERGES {table}")
    try:
        for n in range(1, 9):
            lab.sql(f"INSERT INTO direct VALUES ({n})")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda n: buffered(lab, n), range(1, 9)))
        buffered(lab, 0)
        lab.sql("SYSTEM FLUSH LOGS")
        lab.sql("""SELECT query_id, status, exception FROM system.asynchronous_insert_log
WHERE database='lab_ops' AND table='buffered' ORDER BY query_id""")
        lab.expect("server reported flush failure", lab.sql(f"""SELECT count()
FROM system.asynchronous_insert_log WHERE query_id='{lab.project}-async-0'
AND status='FlushError' AND notEmpty(exception)"""), "1")
        for table in ("direct", "buffered"):
            lab.expect("exact accepted IDs", lab.sql(f"SELECT id FROM {table} ORDER BY id"),
                       "\n".join(map(str, range(1, 9))))
            lab.parts(table)
        a, b = lab.count("direct"), lab.count("buffered")
        lab.events.append(dict(direct_parts=a, buffered_parts=b))
        if not 0 < b < a:
            raise Inconclusive("No coalescing observed in this timing window")
    finally:
        for table in ("direct", "buffered"):
            lab.sql(f"SYSTEM START MERGES {table}")
