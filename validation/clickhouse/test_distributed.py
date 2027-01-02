"""Offline checks for configuration, evidence, assertions and recovery."""
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree as ET

import yaml

import cluster
import distributed as dist
import topology
import validate
from runner import Inconclusive


class DistributedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.lab = cluster.Cluster("lightweight", self.root)
        self.lab.ids = {node: node + "-id" for node in topology.SERVERS + topology.KEEPERS}

    def test_profiles_and_isolation(self):
        for profile, mib, cpus in [("lightweight", 11776, 5.5), ("standard", 13824, 7.5)]:
            path = topology.render(self.root, profile)
            spec = yaml.safe_load(path.read_text())
            services = spec["services"]
            self.assertEqual(set(services), set(self.lab.ids))
            self.assertEqual(set(spec["volumes"]), set(services))
            self.assertEqual(sum(int(v["mem_limit"][:-1]) for v in services.values()), mib)
            self.assertEqual(sum(v["cpus"] for v in services.values()), cpus)
            self.assertTrue(all(n == {"internal": True} for n in spec["networks"].values()))
            for node, svc in services.items():
                self.assertFalse({"ports", "network_mode", "privileged", "cap_add"} & svc.keys())
                self.assertEqual(svc["image"], topology.IMAGE)
                self.assertEqual(svc["volumes"][0], node + ":/var/lib/clickhouse")
                self.assertTrue(svc["volumes"][1].endswith(":ro"))
                self.assertEqual(len(svc["volumes"]), 2)
                self.assertEqual(svc["hostname"], node)
                if node in topology.KEEPERS:
                    self.assertEqual(set(svc["networks"]), {"coord"})
                    self.assertEqual((svc["mem_limit"], svc["cpus"]), ("512m", 0.5))
                else:
                    self.assertEqual(svc["networks"]["parts"]["aliases"], [node + "-parts"])
                    self.assertEqual(svc["networks"]["clients"]["aliases"], [node + "-sql"])

    def test_keeper_membership_and_server_macros(self):
        for i, node in enumerate(topology.KEEPERS, 1):
            xml = ET.parse(self.lab.target / (node + ".xml"))
            self.assertEqual(xml.findtext("keeper_server/server_id"), str(i))
            self.assertEqual(xml.findtext("keeper_server/tcp_port"), "9181")
            members = xml.findall("keeper_server/raft_configuration/server")
            self.assertEqual([(s.findtext("id"), s.findtext("hostname"), s.findtext("port"))
                              for s in members], [(str(j), k, "9234")
                                                  for j, k in enumerate(topology.KEEPERS, 1)])
        for i, node in enumerate(topology.SERVERS):
            xml = ET.parse(self.lab.target / (node + ".xml"))
            self.assertEqual(xml.findtext("macros/replica"), node)
            self.assertEqual(xml.findtext("macros/shard"), str(1 + i // 2))
            self.assertEqual(xml.findtext("interserver_http_host"), node + "-parts")
            self.assertEqual(xml.findtext("interserver_http_port"), "9009")
            self.assertEqual(xml.findtext("tcp_port"), "9000")
            self.assertEqual([s.findtext("port") for s in xml.findall("zookeeper/node")],
                             ["9181"] * 3)
            shards = xml.findall("remote_servers/arl_cluster/shard")
            self.assertEqual([len(s.findall("replica")) for s in shards], [2, 2])
            self.assertEqual([s.findtext("internal_replication") for s in shards], ["true"] * 2)

    def test_network_coverage(self):
        plan = yaml.safe_load((validate.ROOT / "coverage.yaml").read_text())
        self.assertEqual(list(dist.EXPERIMENTS),
                         [e["id"] for e in plan["experiments"] if e["lab"] == "distributed"])
        self.assertEqual(len(dist.EXPERIMENTS), 15)
        self.assertFalse(dist.EXPERIMENTS.keys() & validate.TESTS.keys())
        rows = {r["id"]: r["experiments"] for r in plan["items"]}
        for i, ids in enumerate([["transfer"], ["quorum"], ["config"],
                                 ["quorum", "transfer"], ["transfer"]], 1):
            self.assertEqual(rows[f"clickhouse.networking.q{i}"], ids)

    def dispatch(self, *args):
        with patch.object(validate, "ROOT", self.root), patch.object(validate, "inventory", return_value={}), \
             patch.object(validate, "audit", return_value=[]), patch("sys.argv", ["validate.py", *args]), \
             patch("sys.stdout", new_callable=io.StringIO), patch.object(validate, "suite") as single, \
             patch.object(validate, "distributed_suite") as distributed:
            (self.root / "coverage.yaml").write_bytes((self.source / "coverage.yaml").read_bytes())
            validate.main()
            return single, distributed

    source = validate.ROOT

    def test_cli_is_opt_in_and_keeps_earlier_results(self):
        before = self.root / "reports" / "results.json"
        before.write_text("prior evidence")
        single, distributed = self.dispatch("--run", "distributed", "--profile", "standard")
        single.assert_not_called()
        distributed.assert_called_once_with(dist.EXPERIMENTS, [], "standard", False)
        self.assertEqual(before.read_text(), "prior evidence")
        _, one = self.dispatch("--experiment", "pruning-shards", "--keep")
        one.assert_called_once_with({"pruning-shards": dist.pruning_shards}, [], "lightweight", True)
        single, distributed = self.dispatch("--run")
        distributed.assert_not_called()
        self.assertEqual(len(single.call_args.args[0]), 11)

    @patch("cluster.subprocess.run")
    def test_noninteractive_and_scoped(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "1\n", "")
        self.assertEqual(self.lab.query("ch2", "SELECT 1"), "1")
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        args = run.call_args.args[0]
        self.assertEqual(list(args[:6]), self.lab.base)
        self.assertEqual(args[6:9], ("exec", "-T", "ch2"))
        with self.assertRaises(ValueError):
            self.lab.offline("external")

    def test_expected_error_must_come_from_server(self):
        self.lab.execute = Mock()
        for err in ["connection failed (TIMEOUT_EXCEEDED)",
                    "Received exception from server (SYNTAX_ERROR)"]:
            self.lab.execute.return_value = subprocess.CompletedProcess([], 1, "", err)
            with self.assertRaises(cluster.CommandError):
                self.lab.query("ch1", "query", reject=("TIMEOUT_EXCEEDED",))
        self.lab.execute.return_value = subprocess.CompletedProcess(
            [], 1, "", "Received exception from server (TIMEOUT_EXCEEDED)")
        self.assertEqual(self.lab.query("ch1", "query", reject=("TIMEOUT_EXCEEDED",)),
                         "TIMEOUT_EXCEEDED")
        self.lab.execute.return_value = subprocess.CompletedProcess([], 0, "", "")
        with self.assertRaises(AssertionError):
            self.lab.query("ch1", "query", reject=dist.NETWORK_ERRORS)

    def test_health_requires_majority_roles(self):
        self.lab.probe = Mock(side_effect=["imok"] * 3 + ["Mode: follower", "Mode: leader", "Mode: follower"])
        self.assertFalse(self.lab.roles())
        self.assertTrue(self.lab.roles())

    @patch("cluster.checked")
    def test_network_restored_after_exception(self, checked):
        checked.return_value = self.lab.project
        self.lab.query = Mock()
        with self.assertRaisesRegex(RuntimeError, "interrupt"):
            with self.lab.isolate_receiver("parts"):
                raise RuntimeError("interrupt")
        args = checked.call_args_list
        self.assertEqual(args[1].args[2], "disconnect")
        self.assertEqual(args[2].args[2], "connect")
        self.assertIn("ch2-parts", args[2].args)
        self.assertEqual(args[2].args[-2:], (self.lab.project + "_parts", "ch2-id"))

    @patch("cluster.checked", return_value="unrelated")
    def test_network_owner_required(self, checked):
        with self.assertRaises(AssertionError):
            with self.lab.isolate_receiver("coord"):
                self.fail()
        checked.assert_called_once()

    def test_restart_and_resume_on_error(self):
        self.lab.compose = Mock(return_value="ch1\nch3")
        self.lab.query = Mock(return_value="1")
        with self.assertRaises(KeyboardInterrupt):
            with self.lab.offline("ch3"):
                with self.lab.pause("ch2", "REPLICATION QUEUES events"):
                    raise KeyboardInterrupt
        self.lab.compose.assert_has_calls([call("stop", "-t", "15", "ch3"), call("start", "ch3")])
        self.lab.query.assert_any_call("ch2", "SYSTEM START REPLICATION QUEUES events")

    @patch("cluster.shutil.which", return_value="docker")
    def test_failed_recovery_stops_suite_and_saves_evidence(self, _which):
        lab = self.lab
        lab.compose = Mock()
        lab.query = Mock()
        lab.identify = Mock(return_value={})
        lab.healthy = Mock(side_effect=[None, cluster.CommandError("lost majority")])
        lab.diagnostics = Mock()
        lab.sample = Mock()
        second = Mock()
        with patch("cluster.Cluster", return_value=lab), patch("sys.stdout", new_callable=io.StringIO):
            with self.assertRaises(SystemExit):
                cluster.distributed_suite({"session": Mock(), "writes": second}, [], "lightweight", False)
        second.assert_not_called()
        lab.compose.assert_called_with("down", "--volumes", timeout=240)
        report = json.loads((lab.target / "results.json").read_text())
        self.assertEqual(report["results"][0]["recovery"], "failed")
        self.assertEqual(report["results"][0]["status"], "error")
        self.assertEqual(report["not_run"], ["writes"])
        self.assertEqual(report["cleanup"], "done")

    def test_guarded_rename(self):
        self.assertTrue(dist.guarded_rename("Received exception from server: Cannot rename, ZooKeeper path uses macros"))
        self.assertFalse(dist.guarded_rename("Received exception from server: rename syntax error"))

    def test_pruning_requires_divergence(self):
        self.lab.query = Mock(return_value="2\t2")
        with patch("distributed.routed"), patch("distributed.insert"), patch("distributed.synced"):
            with self.assertRaisesRegex(AssertionError, "rows and shards"):
                dist.pruning_shards(self.lab)
            self.lab.query.side_effect = ["", "2\t2", "1\t1"]
            dist.pruning_shards(self.lab)

    def test_missing_evidence_is_inconclusive(self):
        with self.assertRaises(Inconclusive):
            cluster.poll("no observation", lambda: False, 0)
        self.lab.query = Mock()
        self.lab.healthy = Mock()
        self.lab.sample = Mock()
        row = cluster.run_case(self.lab, "replicas", Mock(side_effect=Inconclusive("late")), [])
        self.assertEqual(row["status"], "inconclusive")

    def test_outage_writes_use_one_attempt_only(self):
        from contextlib import nullcontext
        cases = [(dist.quorum, "ch1", 2, [1, 3]), (dist.session, "ch2", 1, [2, 3])]
        for fn, node, value, expected in cases:
            with self.subTest(experiment=fn.__name__):
                lab = Mock(project="test", db="lab_" + fn.__name__, events=[])
                lab.offline.side_effect = lambda *_: nullcontext()
                lab.isolate_receiver.return_value = nullcontext()
                lab.query.return_value = "1\t1"
                with patch("distributed.replicated"), patch("distributed.ready"), \
                        patch("distributed.synced") as sync:
                    fn(lab)
                inserts = [c for c in lab.query.call_args_list if c.args[1].startswith("INSERT")]
                limited = [c for c in inserts if "insert_keeper_max_retries" in c.args[1]]
                self.assertEqual(len(inserts), 3)
                self.assertEqual(limited, [call(node,
                    f"INSERT INTO events SETTINGS insert_keeper_max_retries=0 VALUES ({value})",
                    reject=dist.READ_ONLY, query_id=f"test-{lab.db}-rejected")])
                self.assertEqual(sync.call_args_list[-2:], [call(lab, n, expected) for n in dist.PAIR])

    def test_outage_requires_recognized_server_rejection(self):
        for code in ("TABLE_IS_READ_ONLY", "KEEPER_EXCEPTION"):
            with self.subTest(code=code):
                self.lab.execute = Mock(side_effect=[
                    subprocess.CompletedProcess([], 0, "insert_keeper_max_retries\t20", ""),
                    subprocess.CompletedProcess([], 1, "", f"Received exception from server ({code})")])
                dist.rejected_write(self.lab, "ch1", 2)
                self.assertEqual(self.lab.events[-2]["expected_error"], code)
                self.assertIn("elapsed_seconds", self.lab.events[-1])
                self.assertEqual(self.lab.execute.call_args.kwargs["timeout"], 45)

    def test_outage_timeout_is_still_an_error(self):
        self.lab.execute = Mock(side_effect=[
            subprocess.CompletedProcess([], 0, "insert_keeper_max_retries\t20", ""),
            subprocess.TimeoutExpired("clickhouse-client", 45)])
        with self.assertRaises(subprocess.TimeoutExpired):
            dist.rejected_write(self.lab, "ch2", 1)
        self.assertEqual(self.lab.events[-2]["client_timeout_seconds"], 45)
        self.assertFalse(any("expected_error" in event for event in self.lab.events))

    def test_outage_does_not_accept_success_or_unrelated_server_errors(self):
        for rc, stderr, exception in [
            (0, "", AssertionError),
            (1, "Received exception from server (TIMEOUT_EXCEEDED)", cluster.CommandError),
            (1, "Received exception from server (SYNTAX_ERROR)", cluster.CommandError),
            (1, "connection lost (KEEPER_EXCEPTION)", cluster.CommandError),
        ]:
            with self.subTest(stderr=stderr):
                self.lab.execute = Mock(side_effect=[
                    subprocess.CompletedProcess([], 0, "insert_keeper_max_retries\t20", ""),
                    subprocess.CompletedProcess([], rc, "", stderr)])
                with self.assertRaises(exception):
                    dist.rejected_write(self.lab, "ch1", 2)
