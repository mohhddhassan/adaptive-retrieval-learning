"""Render one operations experiment at a time. No host ports or real data."""
from pathlib import Path
from xml.etree import ElementTree as ET

import yaml

from topology import IMAGE, KEEPERS, keeper_config, xml

PREVIOUS = "clickhouse/clickhouse-server:26.3.89.7"
POSTGRES = "postgres:16.11-alpine"
MINIO = "minio/minio:RELEASE.2025-04-22T22-12-26Z"
S3_FALLBACK = "chrislusf/seaweedfs:4.48"
KAFKA = "apache/kafka:3.9.1"
PROFILES = ("lightweight", "standard")
UPGRADES = ("config", "versions", "rolling", "mismatch")
CLUSTER = ("rolling", "mismatch")
ARCHIVE = ("backup", "restore", "versions")

# In-memory Compose substitution only. The rendered file can be used for down
# without recovering a credential after an interruption.
PASSWORD = "${ARL_LAB_SECRET:-unused-after-teardown}"


def service(image, memory, cpus, **extra):
    return dict(image=image, mem_limit=f"{memory}m", cpus=cpus, networks=["lab"],
                logging={"driver": "json-file", "options": {"max-size": "5m", "max-file": "2"}},
                **extra)


def config_file(folder, name, root, dest):
    path = Path(folder) / name
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8")
    path.chmod(0o644)
    return f"./{name}:{dest}:ro"


def server_config(case, node, voters):
    root = ET.Element("clickhouse")
    xml(root, mark_cache_size=33554432, uncompressed_cache_size=16777216,
        max_server_memory_usage_to_ram_ratio=0.75)
    if case == "async":
        xml(ET.SubElement(root, "asynchronous_insert_log"), database="system",
            table="asynchronous_insert_log", flush_interval_milliseconds=1000)
    if case == "config":
        xml(root, max_concurrent_queries=37, tcp_port=9011)
    if case in ARCHIVE:
        storage = ET.SubElement(root, "storage_configuration")
        disk = ET.SubElement(ET.SubElement(storage, "disks"), "archive")
        xml(disk, path="/var/lib/clickhouse/backups/")
        xml(ET.SubElement(root, "backups", replace="1"), allowed_disk="archive")
    if case == "kafka":
        xml(ET.SubElement(root, "kafka"), auto_offset_reset="earliest")
    if voters:
        zk = ET.SubElement(root, "zookeeper", replace="1")
        for voter in voters:
            xml(ET.SubElement(zk, "node"), host=voter, port=9181)
    if case in CLUSTER:
        ET.SubElement(root, "listen_host", replace="1").text = "0.0.0.0"
        xml(root, interserver_http_host=node + "-parts", interserver_http_port=9009)
        xml(ET.SubElement(root, "macros"), replica=node, shard="1")
    return root


def kafka_service(small):
    # Single combined broker and controller. Leave memory for one CLI process.
    env = dict(KAFKA_NODE_ID="1", KAFKA_PROCESS_ROLES="broker,controller",
               KAFKA_LISTENERS="PLAINTEXT://:9092,CONTROLLER://:9093",
               KAFKA_ADVERTISED_LISTENERS="PLAINTEXT://broker:9092",
               KAFKA_CONTROLLER_QUORUM_VOTERS="1@broker:9093",
               KAFKA_CONTROLLER_LISTENER_NAMES="CONTROLLER",
               KAFKA_LISTENER_SECURITY_PROTOCOL_MAP="CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
               KAFKA_INTER_BROKER_LISTENER_NAME="PLAINTEXT",
               KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR="1",
               KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR="1",
               KAFKA_TRANSACTION_STATE_LOG_MIN_ISR="1",
               KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS="0",
               KAFKA_HEAP_OPTS="-Xms256m -Xmx384m", KAFKA_LOG_RETENTION_BYTES="67108864",
               KAFKA_LOG_SEGMENT_BYTES="8388608", KAFKA_AUTO_CREATE_TOPICS_ENABLE="false")
    return service(KAFKA, 1280 if small else 2048, 1 if small else 2, environment=env)


def layout(folder, case, profile):
    if profile not in PROFILES:
        raise ValueError(profile)
    small = profile == "lightweight"
    multi = case in CLUSTER
    nodes = ("ch1", "ch2", "ch3")[:2 if small else 3] if multi else ("ch1",)
    voters = (KEEPERS[:1] if small else KEEPERS) if multi else (
        KEEPERS[:1] if case == "queue" else ())
    volumes, services = {}, {}
    for node in voters:
        config = keeper_config(node)
        raft = config.find("keeper_server/raft_configuration")
        for member in list(raft)[len(voters):]:
            raft.remove(member)
        dest = "/etc/arl-keeper.xml"
        volumes[node] = {}
        services[node] = service(IMAGE, 512, 0.5, hostname=node, command=[],
            entrypoint=["/usr/bin/clickhouse", "keeper", "--config-file=" + dest],
            volumes=[node + ":/var/lib/clickhouse", config_file(folder, node + ".xml", config, dest)])
    if case == "postgres":
        services["pg"] = service(POSTGRES, 512 if small else 1024, 0.5 if small else 1,
            environment=dict(POSTGRES_USER="lab", POSTGRES_PASSWORD=PASSWORD, POSTGRES_DB="lab"))
    if case in ("s3", "queue"):
        services["objects"] = service(MINIO, 512 if small else 1024, 0.5 if small else 1,
            environment=dict(MINIO_ROOT_USER="arlreader", MINIO_ROOT_PASSWORD=PASSWORD,
                             MC_HOST_lab="http://arlreader:" + PASSWORD + "@127.0.0.1:9000"),
            command=["server", "/data"])
    if case == "kafka":
        services["broker"] = kafka_service(small)
    for service_name, path in (("pg", "/var/lib/postgresql/data"), ("objects", "/data")):
        if service_name in services:
            volumes[service_name] = {}
            services[service_name]["volumes"] = [service_name + ":" + path]
    for node in nodes:
        cfg = server_config(case, node, voters)
        volumes[node] = {}
        mounts = [node + ":/var/lib/clickhouse", config_file(folder, node + ".xml", cfg,
                  "/etc/clickhouse-server/config.d/zzz-arl.xml")]
        if case in ARCHIVE:
            volumes["archive"] = {}
            mounts.append("archive:/var/lib/clickhouse/backups")
        if case in ("roles", "quotas", "grants", "policies"):
            users = ET.Element("clickhouse")
            xml(ET.SubElement(ET.SubElement(users, "users"), "default"), access_management=1)
            mounts.append(config_file(folder, "access.xml", users,
                          "/etc/clickhouse-server/users.d/zzz-arl.xml"))
        if multi:
            memory, cpu = (1792, 1.25) if small else (2560, 1.5)
        else:
            memory = (3072 if case in ARCHIVE + UPGRADES else 2560) if small else 4096
            cpu = 2 if small else 3
        services[node] = service(PREVIOUS if case in UPGRADES else IMAGE, memory, cpu,
                                 hostname=node, volumes=mounts)
    networks = {"lab": {"internal": True}}
    if multi:
        networks["parts"] = {"internal": True}
        for node in nodes:
            services[node]["networks"] = {"lab": {}, "parts": {"aliases": [node + "-parts"]}}
    return dict(services=services, volumes=volumes, networks=networks)


def use_s3_fallback(config):
    # Keep the same internal network, data volume and resource ceilings.
    objects = config["services"]["objects"]
    if objects["image"] != MINIO:
        raise ValueError("Unexpected object store")
    objects.update(image=S3_FALLBACK, command=["mini", "-dir=/data"],
                   environment=dict(AWS_ACCESS_KEY_ID="arlreader", AWS_SECRET_ACCESS_KEY=PASSWORD,
                                    S3_BUCKET="events"))


def budget(config):
    services = config["services"].values()
    return dict(containers=len(services), memory_mib=sum(int(s["mem_limit"][:-1]) for s in services),
                cpus=sum(s["cpus"] for s in services))


def render(folder, config):
    path = folder / "compose.yaml"
    work = folder / "compose.tmp"
    work.write_text(yaml.safe_dump(config, sort_keys=False))
    work.replace(path)
    return path
