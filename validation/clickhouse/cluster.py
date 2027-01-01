"""Compose and evidence helpers scoped to one disposable distributed run."""
from contextlib import contextmanager
import json
import re
import shlex
import shutil
import subprocess
import time
import uuid

from runner import Inconclusive, Lab, ROOT, write
from topology import KEEPERS, SERVERS, VERSION, render


class CommandError(RuntimeError):
    pass


def invoke(*args, timeout=60):
    return subprocess.run(args, text=True, capture_output=True, stdin=subprocess.DEVNULL,
                          timeout=timeout)


def checked(*args, timeout=60):
    result = invoke(*args, timeout=timeout)
    if result.returncode:
        raise CommandError((result.stderr or result.stdout or "Command failed")[-1800:])
    return result.stdout.strip()


def poll(label, probe, seconds=60):
    end = time.monotonic() + seconds
    last = None
    while True:
        try:
            last = probe()
            if last:
                return last
        except CommandError as exc:
            last = str(exc)
        if time.monotonic() >= end:
            raise Inconclusive(f"{label} was not observed within {seconds}s. Last probe {last}")
        time.sleep(1)


class Cluster(Lab):
    def __init__(self, profile, root=ROOT):
        self.project = "arl-dist-" + uuid.uuid4().hex[:12]
        self.target = root / "reports" / "distributed" / self.project
        self.target.mkdir(parents=True)
        path = render(self.target, profile)
        self.base = ["docker", "compose", "-p", self.project, "-f", str(path)]
        self.events = []
        self.db = "default"
        self.ids = {}
        self.restoration_failed = False

    def compose(self, *args, timeout=120):
        self.events.append(dict(compose=list(args)))
        return checked(*self.base, *args, timeout=timeout)

    def execute(self, node, *args, timeout=45):
        if node not in SERVERS + KEEPERS:
            raise ValueError(node)
        return invoke(*self.base, "exec", "-T", node, *args, timeout=timeout)

    def query(self, node, sql, *, reject=(), query_id=None, timeout=45, ddl_timeout=None):
        args = ["clickhouse-client", "--format", "TSVRaw", "--database", self.db,
                "--max_threads=2", "--async_insert=0", "--log_queries=1"]
        event = dict(node=node, sql=sql)
        if ddl_timeout is not None:
            args.extend(["--distributed_ddl_task_timeout", str(ddl_timeout),
                         "--distributed_ddl_output_mode", "throw"])
            event["ddl_timeout_seconds"] = ddl_timeout
        if query_id:
            args.extend(["--query_id", query_id])
            event["query_id"] = query_id
        self.events.append(event)
        result = self.execute(node, *args, "--query", sql, timeout=timeout)
        event["observed"] = result.stdout.strip()
        if result.returncode:
            event["error"] = result.stderr[:2400]
            # Only accept a server exception with the requested symbolic name.
            codes = re.findall(r"\(([A-Z][A-Z_0-9]+)\)", result.stderr)
            if "Received exception from server" in result.stderr and codes and codes[0] in reject:
                event["expected_error"] = codes[0]
                return codes[0]
            raise CommandError(f"{node} {event['error']}")
        if reject:
            raise AssertionError(f"{node} accepted a query expected to fail with {reject}")
        return event["observed"]

    def probe(self, source, host, port, request=""):
        # Use the bundled Bash so no packages or host port bindings are required.
        script = ('exec 3<>"/dev/tcp/$1/$2" || exit 2; '
                  'if [[ -n "$3" ]]; then printf "%s" "$3" >&3; cat <&3; fi')
        result = self.execute(source, "timeout", "5", "bash", "-c", script, "probe",
                              host, str(port), request)
        self.events.append(dict(source=source, host=host, port=port, request=request,
                                result=result.stdout[:900], error=result.stderr[:300],
                                code=result.returncode))
        if result.returncode:
            raise CommandError(f"{source} to {host}:{port} failed ({result.returncode})")
        return result.stdout.strip()

    def roles(self, voters=KEEPERS):
        roles = []
        for name in voters:
            reply = self.probe("ch1", name, 9181, "stat")
            match = re.search(r"Mode:\s*(leader|follower)", reply, re.I)
            roles.append(match.group(1).lower() if match else "unavailable")
        return roles.count("leader") == 1 and roles.count("follower") == len(voters) - 1

    def healthy(self):
        poll("one leader and two followers", self.roles, 100)
        for node in SERVERS:
            poll(node + " Keeper access", lambda: self.query(
                node, "SELECT count() FROM system.zookeeper WHERE path='/'").isdigit())
            self.expect(node + " version", self.query(node, "SELECT version()"), VERSION)
            self.expect(node + " cluster", self.query(node, """SELECT count(), uniqExact(shard_num),
min(internal_replication), min(port), max(port) FROM system.clusters
WHERE cluster='arl_cluster'"""), "4\t2\t1\t9000\t9000")

    def identify(self):
        images = {}
        for node in SERVERS + KEEPERS:
            cid = self.compose("ps", "-q", node)
            label = '{{index .Config.Labels "com.docker.compose.project"}}'
            owner, image = checked("docker", "inspect", "--format", label + " {{.Image}}", cid).split()
            self.expect(node + " project", owner, self.project)
            self.ids[node] = cid
            images[node] = image
        self.expect("same pinned image", len(set(images.values())), 1)
        return images

    def sample(self):
        data = checked("docker", "stats", "--no-stream", "--format", "{{json .}}",
                       *self.ids.values(), timeout=30)
        snapshots = [json.loads(line) for line in data.splitlines()]
        self.events.append(dict(resource_sample=snapshots))
        self.expect("resource samples", len(snapshots), 7)

    def diagnostics(self, label):
        try:
            result = invoke(*self.base, "logs", "--no-color", "--tail", "25", timeout=25)
            (self.target / (label + ".log")).write_text(result.stdout + result.stderr)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.events.append(dict(diagnostics_error=str(exc)))

    @contextmanager
    def fault(self, apply, restore):
        try:
            apply()
            yield
        finally:
            try:
                restore()
            except BaseException:
                self.restoration_failed = True
                raise

    def offline(self, *nodes):
        if not nodes or not set(nodes) <= set(self.ids):
            raise ValueError("Unknown lab service")

        def restore():
            self.compose("start", *nodes)
            for node in nodes:
                if node in SERVERS:
                    poll(node + " SQL recovery", lambda: self.query(node, "SELECT 1") == "1", 90)
            # Nested outages may leave another server intentionally offline.
            running = self.compose("ps", "--services", "--status", "running").split()
            for node in SERVERS:
                if node in running:
                    self.query(node, "SYSTEM DROP DNS CACHE")
        return self.fault(lambda: self.compose("stop", "-t", "15", *nodes), restore)

    def isolate_receiver(self, bridge):
        if bridge not in ("parts", "coord"):
            raise ValueError(bridge)
        network = self.project + "_" + bridge
        owner = checked("docker", "network", "inspect", "--format",
                        '{{index .Labels "com.docker.compose.project"}}', network)
        self.expect("network project", owner, self.project)
        cid = self.ids["ch2"]

        def change(action):
            self.events.append(dict(network=network, node="ch2", action=action))
            aliases = ["--alias", "ch2"]
            if bridge == "parts":
                aliases += ["--alias", "ch2-parts"]
            checked("docker", "network", action, *(aliases if action == "connect" else []),
                    network, cid)

        def restore():
            change("connect")
            for node in SERVERS:
                self.query(node, "SYSTEM DROP DNS CACHE")
        return self.fault(lambda: change("disconnect"), restore)

    def pause(self, node, action):
        return self.fault(lambda: self.query(node, "SYSTEM STOP " + action),
                          lambda: self.query(node, "SYSTEM START " + action))


def run_case(lab, name, test, rows):
    database = "lab_" + name.replace("-", "_")
    lab.events = []
    row = dict(id=name, status="error", events=lab.events,
               items=[r["id"] for r in rows if name in r["experiments"]])
    start = time.monotonic()
    try:
        lab.db = "default"
        for node in SERVERS:
            lab.query(node, "CREATE DATABASE " + database)
        lab.db = database
        test(lab)
        row["status"] = "passed"
    except Exception as exc:
        row["reason"] = str(exc)
        if isinstance(exc, AssertionError):
            row["status"] = "failed"
        elif isinstance(exc, Inconclusive):
            row["status"] = "inconclusive"
    finally:
        lab.db = "default"
        try:
            if lab.restoration_failed:
                raise CommandError("Unable to restore a fault. Stopping this run.")
            lab.healthy()
            lab.sample()
            row["recovery"] = "passed"
        except Exception as exc:
            row.update(status="error", recovery="failed", recovery_error=str(exc))
        row["seconds"] = round(time.monotonic() - start, 3)
    return row


def distributed_suite(tests, rows, profile, keep):
    if not shutil.which("docker"):
        raise SystemExit("Docker CLI unavailable. Use a local Docker Engine with Compose v2.")
    lab = Cluster(profile)
    print("Project", lab.project, "Profile", profile, flush=True)
    print("Evidence", lab.target, flush=True)
    report = dict(project=lab.project, profile=profile, expected_version=VERSION, setup="error",
                  planned=list(tests), results=[], setup_events=lab.events)
    started = False
    try:
        lab.compose("config", "--quiet")
        started = True
        lab.compose("up", "-d", "--wait", "--wait-timeout", "150", timeout=480)
        report["images"] = lab.identify()
        lab.healthy()
        lab.sample()
        report["setup"] = "passed"
        for name, test in tests.items():
            print("Running", name, flush=True)
            row = run_case(lab, name, test, rows)
            report["results"].append(row)
            print(name, row["status"], row.get("reason", ""), row.get("recovery_error", ""), flush=True)
            if row["status"] != "passed":
                lab.diagnostics(name)
            write(report, lab.target)
            if row["recovery"] != "passed":
                break
    except BaseException as exc:
        report["error"] = repr(exc)
        if started:
            lab.diagnostics("runner")
        raise
    finally:
        report["not_run"] = list(tests)[len(report["results"]):]
        report["cleanup"] = "kept" if keep else "failed"
        lab.events = report["cleanup_events"] = []
        try:
            if not started:
                report["cleanup"] = "not started"
            elif keep:
                print("Cleanup", shlex.join([*lab.base, "down", "--volumes"]))
            else:
                lab.compose("down", "--volumes", timeout=240)
                report["cleanup"] = "done"
        except Exception as exc:
            report["cleanup_error"] = str(exc)
            raise
        finally:
            write(report, lab.target)
    if report["not_run"] or any(r["status"] != "passed" for r in report["results"]):
        raise SystemExit(f"Inspect {lab.target / 'results.md'}")
    print(f"{len(tests)} distributed experiments passed. Cleanup {report['cleanup']}.")
