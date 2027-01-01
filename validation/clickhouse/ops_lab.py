"""Docker boundary for disposable operations cases."""
from contextlib import contextmanager
import json
import os
import re
import secrets
import shutil
import subprocess

from cluster import CommandError, poll
from ops_environment import MINIO, S3_FALLBACK, layout, render, use_s3_fallback
from topology import IMAGE
from runner import Lab

MIB = 1 << 20


def command(args, password="", timeout=90):
    env = dict(os.environ, ARL_LAB_SECRET=password, COMPOSE_DISABLE_ENV_FILE="1")
    try:
        p = subprocess.run(args, env=env, text=True, capture_output=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        # TimeoutExpired embeds argv, which can contain disposable credentials.
        raise CommandError(f"Docker command timed out after {timeout}s") from None
    if password:
        p.stdout = p.stdout.replace(password, "[redacted]")
        p.stderr = p.stderr.replace(password, "[redacted]")
    return p


def require(result):
    if result.returncode:
        raise CommandError((result.stderr or result.stdout or "Docker command failed")[-1800:])
    return result.stdout.strip()


def engine(*args):
    return require(command(["docker", *args], timeout=30))


def preflight(folder, limits, profile):
    if not shutil.which("docker"):
        raise RuntimeError("Docker CLI unavailable. Start Docker Desktop or install Docker with Compose v2.")
    context = engine("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not context.startswith("unix://") or not os.getenv("DOCKER_HOST", context).startswith("unix://"):
        raise RuntimeError("Select a local Unix socket Docker context for this disposable lab")
    os_name, arch, cpus, memory = engine(
        "info", "--format", "{{.OSType}} {{.Architecture}} {{.NCPU}} {{.MemTotal}}").split()
    arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(arch, arch)
    if os_name != "linux" or arch not in ("arm64", "amd64"):
        raise RuntimeError(f"Unsupported Docker platform {os_name}/{arch}")
    ram = max(x["memory_mib"] for x in limits)
    if int(cpus) < max(x["cpus"] for x in limits) or int(memory) < (ram + 512)*MIB:
        raise RuntimeError(f"Insufficient Docker resources for {profile}. Check the selected cases.")
    free = shutil.disk_usage(folder).free
    if free < 5*1024*MIB:
        raise RuntimeError("Less than 5 GiB free on the evidence filesystem")
    if free < (15 if profile == "lightweight" else 25)*1024*MIB:
        print("Low host space. Check Docker storage before continuing.", flush=True)
    return dict(platform="linux/" + arch, docker_cpus=int(cpus), docker_bytes=int(memory),
                host_free_bytes=free, compose=engine("compose", "version", "--short"))


def server_error(message, expected):
    codes = re.findall(r"\(([A-Z][A-Z_0-9]+)\)", message)
    if "Received exception from server" not in message or not codes or codes[0] not in expected:
        raise CommandError(message[:1600])
    return codes[0]


class OpsLab(Lab):
    def __init__(self, folder, name, profile, project):
        self.target, self.case, self.profile, self.project = folder, name, profile, project
        self.events = []
        self.db = "default"
        self.password = secrets.token_hex(20)
        self.config = layout(folder, name, profile)
        self.services = self.config["services"]
        self.nodes = tuple(n for n in self.services if n.startswith("ch"))
        self.base = ["docker", "compose", "--env-file", os.devnull, "-p", project,
                     "-f", str(render(folder, self.config))]

    def compose(self, *args, timeout=120):
        self.events.append(dict(compose=list(args)))
        return require(command([*self.base, *args], self.password, timeout))

    def execute(self, node, *args, timeout=60):
        if node not in self.services:
            raise ValueError(node)
        return command([*self.base, "exec", "-T", node, *args], self.password, timeout)

    def tool(self, node, *args, timeout=60):
        output = require(self.execute(node, *args, timeout=timeout))
        self.events.append(dict(node=node, command=list(args), output=output[:2000]))
        return output

    def sql(self, query, *, node="ch1", user="default", reject=(), timeout=60, query_id=None):
        args = ["clickhouse-client", "--format", "TSVRaw", "--database", self.db,
                "--max_threads=2", "--async_insert=0", "--use_query_cache=0", "--user", user]
        if self.case == "config":
            args += ["--port", "9011"]
        if user != "default":
            args += ["--password", self.password]
        if query_id:
            args += ["--query_id", query_id]
        event = dict(node=node, user=user, sql=query.replace(self.password, "[redacted]"))
        if query_id:
            event["query_id"] = query_id
        self.events.append(event)
        try:
            result = self.execute(node, *args, "--query", query, timeout=timeout)
        except CommandError as exc:
            event["error"] = str(exc)
            raise
        event["observed"] = result.stdout.strip()
        if result.returncode:
            event["error"] = result.stderr[:2200]
            event["expected_error"] = server_error(result.stderr, reject)
            return event["expected_error"]
        if reject:
            raise AssertionError(f"Expected {reject}, statement succeeded")
        return event["observed"]

    def image(self, image, platform):
        inspect = ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}} {{.Id}}", image]
        p = command(inspect)
        if p.returncode:
            print("Pulling", image, flush=True)
            require(command(["docker", "pull", "--platform", platform, image], timeout=600))
            p = command(inspect)
        actual, digest = require(p).split()
        self.expect("native platform " + image, actual, platform)
        self.events.append(dict(image=image, image_id=digest))

    def prepare_image(self, image, platform):
        try:
            self.image(image, platform)
        except CommandError as exc:
            # Never substitute a server after startup or on an arbitrary command error.
            reason = str(exc).lower()
            unavailable = ("pull access denied for minio/minio" in reason or
                           ("manifest unknown" in reason and "minio/minio" in reason))
            if image != MINIO or self.case not in ("s3", "queue") or not unavailable:
                raise
            print("MinIO image unavailable. Using", S3_FALLBACK, flush=True)
            self.events.append(dict(unavailable_image=MINIO, reason=str(exc), fallback=S3_FALLBACK))
            self.image(S3_FALLBACK, platform)
            use_s3_fallback(self.config)
            render(self.target, self.config)

    def identify(self, node):
        cid = self.compose("ps", "-q", node)
        fmt = ('{{index .Config.Labels "com.docker.compose.project"}} {{.Config.Image}} '
               '{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.Image}}')
        owner, image, memory, cpu, digest = engine("inspect", "--format", fmt, cid).split()
        spec = self.services[node]
        self.expect(node + " ownership and limits", [owner, image, int(memory), int(cpu)],
                    [self.project, spec["image"], int(spec["mem_limit"][:-1])*MIB, int(spec["cpus"]*1e9)])
        self.events.append(dict(node=node, container_id=cid, image_id=digest))
        return cid

    def healthy(self):
        ids = [self.identify(n) for n in self.services]
        if "pg" in self.services:
            poll("PostgreSQL ready", lambda: self.tool(
                "pg", "pg_isready", "-h", "127.0.0.1", "-U", "lab") != "", 80)
        for node in self.nodes:
            version = self.services[node]["image"].split(":")[-1]
            poll(node + " version " + version, lambda: self.sql("SELECT version()", node=node) == version, 100)
            if "keeper1" in self.services:
                poll(node + " Keeper connection", lambda: self.sql(
                    "SELECT count() FROM system.zookeeper WHERE path='/'", node=node).isdigit(), 90)
        return ids

    def sample(self, ids):
        rows = engine("stats", "--no-stream", "--format", "{{json .}}", *ids)
        data = [json.loads(line) for line in rows.splitlines()]
        self.expect("number of resource samples", len(data), len(ids))
        for node in self.nodes:
            self.sql("SELECT name, total_space, free_space FROM system.disks ORDER BY name", node=node)
            self.tool(node, "du", "-sk", "/var/lib/clickhouse", "/var/log/clickhouse-server")
        self.events.append(dict(resource_sample=data,
                                host_free_bytes=shutil.disk_usage(self.target).free))

    def start(self):
        self.compose("config", "--quiet")
        self.compose("up", "-d", "--pull", "never", timeout=240)
        ids = self.healthy()
        if "archive" in self.config["volumes"]:
            # Ensure that the fresh, nested archive volume belongs to the server user.
            self.compose("exec", "-T", "--user", "0", "ch1", "chown", "clickhouse:clickhouse",
                         "/var/lib/clickhouse/backups")
        self.sample(ids)
        for node in self.nodes:
            self.sql("CREATE DATABASE lab_ops", node=node)
        self.db = "lab_ops"

    def replace(self, node, image=IMAGE, fresh=False):
        spec = self.services[node]
        if fresh:
            self.config["volumes"]["clean"] = {}
            spec["volumes"][0] = "clean:/var/lib/clickhouse"
            self.db = "default"
        spec["image"] = image
        render(self.target, self.config)
        self.compose("up", "-d", "--pull", "never", "--no-deps", "--force-recreate", node, timeout=180)
        self.identify(node)
        poll(node + " replacement", lambda: self.sql(
            "SELECT version()", node=node) == image.split(":")[-1], 110)

    @contextmanager
    def stopped(self, service):
        self.compose("stop", "-t", "30", service)
        try:
            yield
        finally:
            self.compose("start", service)

    def remove_retired_store(self, remaining):
        # Compose can leave a volume that disappeared from the service mounts
        # when versions switched to a clean store. Never remove an unknown one.
        original = self.project + "_ch1"
        if (self.case != "versions" or self.services["ch1"]["volumes"][0] != "clean:/var/lib/clickhouse"
                or remaining != original):
            return False
        labels = json.loads(engine("volume", "inspect", "--format", "{{json .Labels}}", original))
        self.expect("retired volume project", labels.get("com.docker.compose.project"), self.project)
        self.expect("retired volume key", labels.get("com.docker.compose.volume"), "ch1")
        self.expect("no container references", engine(
            "container", "ls", "-a", "-q", "--filter", "volume=" + original), "")
        self.expect("removed retired volume", engine("volume", "rm", original), original)
        return True

    def cleanup(self):
        self.compose("down", "--volumes", "--remove-orphans", timeout=180)
        for kind in ("container", "volume", "network"):
            args = ["-a"] if kind == "container" else []
            listing = (kind, "ls", *args, "-q", "--filter", "label=com.docker.compose.project=" + self.project)
            left = engine(*listing)
            if kind == "volume" and self.remove_retired_store(left):
                left = engine(*listing)
            self.expect(kind + " cleanup", left, "")
