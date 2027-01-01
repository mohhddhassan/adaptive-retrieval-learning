"""Render a disposable seven-service Compose project in the run's report directory."""
from pathlib import Path
from xml.etree import ElementTree as ET

import yaml

SERVERS = ("ch1", "ch2", "ch3", "ch4")
KEEPERS = ("keeper1", "keeper2", "keeper3")
PROFILES = {"lightweight": (2560, 1.0), "standard": (3072, 1.5)}
IMAGE = yaml.safe_load(Path(__file__).with_name("compose.yaml").read_text())["services"]["single"]["image"]
VERSION = IMAGE.split(":")[-1]


def xml(parent, **fields):
    for key, value in fields.items():
        ET.SubElement(parent, key).text = str(value)


def keeper_config(node):
    root = ET.Element("clickhouse")
    xml(root, listen_host="0.0.0.0")
    xml(ET.SubElement(root, "logger"), level="warning", console=1)
    keeper = ET.SubElement(root, "keeper_server")
    xml(keeper, tcp_port=9181, server_id=KEEPERS.index(node) + 1,
        log_storage_path="/var/lib/clickhouse/coordination/log",
        snapshot_storage_path="/var/lib/clickhouse/coordination/snapshots",
        four_letter_word_white_list="ruok,stat,mntr")
    xml(ET.SubElement(keeper, "coordination_settings"), session_timeout_ms=30000,
        raft_logs_level="warning")
    raft = ET.SubElement(keeper, "raft_configuration")
    for i, name in enumerate(KEEPERS, 1):
        xml(ET.SubElement(raft, "server"), id=i, hostname=name, port=9234)
    return root


def server_config(node):
    root = ET.Element("clickhouse")
    ET.SubElement(root, "listen_host", replace="1").text = "0.0.0.0"
    xml(root, tcp_port=9000, http_port=8123, interserver_http_port=9009,
        interserver_http_host=node + "-parts", mark_cache_size=67108864,
        uncompressed_cache_size=16777216, max_server_memory_usage_to_ram_ratio=0.8)
    xml(ET.SubElement(root, "macros"), shard=SERVERS.index(node) // 2 + 1, replica=node)
    zk = ET.SubElement(root, "zookeeper", replace="1")
    xml(zk, session_timeout_ms=15000, operation_timeout_ms=5000)
    for name in KEEPERS:
        xml(ET.SubElement(zk, "node"), host=name, port=9181)
    xml(ET.SubElement(root, "distributed_ddl", replace="1"), path="/arl/ddl")
    remote = ET.SubElement(root, "remote_servers", replace="1")
    cluster = ET.SubElement(remote, "arl_cluster")
    for pair in (SERVERS[:2], SERVERS[2:]):
        shard = ET.SubElement(cluster, "shard")
        xml(shard, weight=1, internal_replication="true")
        for name in pair:
            xml(ET.SubElement(shard, "replica"), host=name + "-sql", port=9000)
    return root


def render(directory, profile):
    ram, cpu = PROFILES[profile]
    networks = {name: {"internal": True} for name in ("clients", "parts", "coord")}
    services, volumes = {}, {}
    for name in KEEPERS + SERVERS:
        keeper = name in KEEPERS
        root = keeper_config(name) if keeper else server_config(name)
        ET.indent(root)
        config = directory / (name + ".xml")
        ET.ElementTree(root).write(config, encoding="utf-8")
        # The image runs ClickHouse as its own user even on a host with umask 077.
        config.chmod(0o644)
        dest = "/etc/arl-keeper.xml" if keeper else "/etc/clickhouse-server/config.d/zzz-arl.xml"
        volumes[name] = {}
        spec = services[name] = dict(
            image=IMAGE, hostname=name, mem_limit=f"{512 if keeper else ram}m",
            cpus=0.5 if keeper else cpu,
            volumes=[f"{name}:/var/lib/clickhouse", f"./{name}.xml:{dest}:ro"],
            networks={"coord": {}},
            logging={"driver": "json-file", "options": {"max-size": "5m", "max-file": "2"}})
        if keeper:
            spec["entrypoint"] = ["/usr/bin/clickhouse", "keeper", "--config-file=" + dest]
            spec["command"] = []
        else:
            # Lab-only default user, on internal bridges without published ports.
            spec["environment"] = {"CLICKHOUSE_SKIP_USER_SETUP": "1"}
            spec["networks"].update(clients={"aliases": [name + "-sql"]},
                                    parts={"aliases": [name + "-parts"]})
            spec["healthcheck"] = dict(test=["CMD", "clickhouse-client", "--query", "SELECT 1"],
                                       interval="3s", timeout="5s", retries=40)
    path = directory / "compose.yaml"
    path.write_text(yaml.safe_dump(dict(services=services, volumes=volumes, networks=networks),
                                   sort_keys=False))
    return path
