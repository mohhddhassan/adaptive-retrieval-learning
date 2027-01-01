"""Docker-free regression tests for the performance profile and evidence checks."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree as ET

import yaml

from cluster import CommandError
from runner import Inconclusive
import perf_lab as perf
from perf_lab import GIB, MIB
import perf_storage as disks
import validate
import workload


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.lab = perf.PerformanceLab("lightweight", self.root)

    def test_budgets_and_compose(self):
        for name, limits in (("lightweight", (3, 2, 1_000_000, 2, 128, 256, 64, 24, 10)),
                             ("standard", (6, 4, 10_000_000, 4, 256, 512, 128, 48, 15))):
            budget = perf.BUDGETS[name]
            self.assertEqual(budget, perf.Budget(*limits))
            cfg = yaml.safe_load(perf.render(self.root, budget).read_text())
            self.assertEqual(cfg["networks"], {"lab": {"internal": True}})
            self.assertEqual(set(cfg["services"]), {"single"})
            svc = cfg["services"]["single"]
            self.assertEqual(svc["image"], perf.IMAGE)
            self.assertEqual(svc["networks"], ["lab"])
            self.assertEqual(svc["tmpfs"], [f"/arl-hot:size={limits[4]}m,mode=1777",
                                            f"/arl-cold:size={limits[5]}m,mode=1777"])
            self.assertEqual((svc["mem_limit"], svc["cpus"]), (f"{limits[0]}g", limits[1]))
            self.assertEqual(svc["volumes"][:2], ["store:/var/lib/clickhouse", "logs:/var/log/clickhouse-server"])
            self.assertTrue(svc["volumes"][2].endswith(":ro"))
            self.assertEqual(len(svc["volumes"]), 3)
            self.assertFalse({"ports", "cap_add", "privileged", "network_mode"} & svc.keys())
            xml = ET.parse(self.root / "performance.xml")
            self.assertEqual(int(xml.findtext("max_server_memory_usage")), limits[0]*GIB*2//3)
            tree = xml.find("storage_configuration")
            for disk in ("hot", "cold"):
                self.assertEqual(tree.findtext("disks/" + disk + "/path"), "/arl-" + disk + "/")
            self.assertEqual(tree.findtext("policies/limited/volumes/cold/max_data_part_size_bytes"), str(MIB))
            for policy, flag in (("hot_cold", "1"), ("deferred", "0")):
                self.assertEqual(tree.findtext(f"policies/{policy}/volumes/cold/perform_ttl_move_on_insert"), flag)

    def test_inventory_and_mapping(self):
        plan = yaml.safe_load((validate.ROOT / "coverage.yaml").read_text())
        self.assertEqual(len(validate.PERFORMANCE), 11)
        self.assertFalse(set(validate.PERFORMANCE) & (validate.TESTS.keys() | validate.EXPERIMENTS.keys()))
        self.assertEqual([x["id"] for x in plan["experiments"] if x["lab"] == "performance"],
                         list(validate.PERFORMANCE))
        items = {x["id"]: x["experiments"] for x in plan["items"]}
        self.assertIn("threads", items["clickhouse.query-diagnostics.q2"])
        self.assertIn("policy", items["clickhouse.disk-usage.q3"])

    def test_cli_routes_and_preserves_evidence(self):
        (self.root / "coverage.yaml").write_bytes((validate.ROOT / "coverage.yaml").read_bytes())
        before = self.root / "reports" / "results.json"
        before.write_text("existing evidence")
        with patch.object(validate, "ROOT", self.root), patch.object(validate, "audit", return_value=[]), \
                patch.object(validate, "inventory"), patch.object(validate, "performance_suite") as run, \
                patch.object(validate, "suite") as single, redirect_stdout(io.StringIO()):
            with patch("sys.argv", ["validate.py", "--run", "performance"]):
                validate.main()
            run.assert_called_once_with(validate.PERFORMANCE, [], "lightweight", False)
            with patch("sys.argv", ["validate.py", "--experiment", "space", "--profile", "standard", "--keep"]):
                validate.main()
            run.assert_called_with({"space": disks.space}, [], "standard", True)
            single.assert_not_called()
        self.assertEqual(before.read_text(), "existing evidence")

    def test_pressure_refuses_wrong_mount_or_capacity(self):
        mount = "101 1 0:39 / /arl-hot rw - tmpfs tmpfs rw"
        stats = "tmpfs 4096 32768 4096"
        self.assertEqual(perf.check_mount("hot", 128, mount, stats), 16*MIB)
        for text, info in (("", stats), (mount + "\n" + mount, stats), (mount.replace("tmpfs", "ext4"), stats),
                           (mount, stats.replace("32768", "32769")), (mount.replace("hot", "cold"), stats),
                           (mount, "ext4 4096 32768 4096"), (mount, "tmpfs 4096 32768 65536")):
            with self.assertRaises(RuntimeError):
                perf.check_mount("hot", 128, text, info)

    def test_pressure_does_not_write_if_verification_fails(self):
        self.lab.disks = Mock(side_effect=RuntimeError("untrusted disk"))
        self.lab.command = Mock()
        with self.assertRaisesRegex(RuntimeError, "untrusted"):
            with disks.pressure(self.lab):
                self.fail()
        self.lab.command.assert_not_called()

    def test_pressure_always_releases_padding(self):
        self.lab.disks = Mock(return_value={"hot": 128*MIB})
        self.lab.command = Mock()
        with self.assertRaises(KeyboardInterrupt):
            with disks.pressure(self.lab):
                raise KeyboardInterrupt()
        path = "/arl-hot/" + self.lab.project + ".pad"
        self.lab.command.assert_has_calls([
            call("dd", "if=/dev/zero", "of=" + path, "bs=1048576", "count=125", "conv=excl", "status=none"),
            call("rm", "-f", "--", path)])

    def test_actions_resume_after_failure(self):
        for action in ("MERGES", "MOVES"):
            self.lab.sql = Mock()
            with self.assertRaises(RuntimeError):
                with disks.pause(self.lab, action, "held"):
                    raise RuntimeError()
            self.lab.sql.assert_called_with("SYSTEM START " + action + " held")

    def test_only_matching_server_error_is_expected(self):
        for rc, stderr, error in ((0, "", AssertionError), (1, "client (NOT_ENOUGH_SPACE)", CommandError),
                                  (1, "Received exception from server (SYNTAX_ERROR)", CommandError)):
            with patch("perf_lab.invoke", return_value=subprocess.CompletedProcess([], rc, "", stderr)):
                with self.assertRaises(error):
                    self.lab.sql("INSERT", reject="NOT_ENOUGH_SPACE")
        with patch("perf_lab.invoke", return_value=subprocess.CompletedProcess(
                [], 1, "", "Received exception from server (NOT_ENOUGH_SPACE)")) as run:
            self.assertEqual(self.lab.sql("INSERT", reject="NOT_ENOUGH_SPACE"), "NOT_ENOUGH_SPACE")
            self.assertIn("-T", run.call_args.args)
            self.assertIn("--async_insert=0", run.call_args.args)

    def test_distribution_and_overlap(self):
        samples = [dict(ms=i, cpu=10, start=0, finish=1000000, rows=1, bytes=2, threads=3, memory=i)
                   for i in range(1, 21)]
        result = perf.summary(samples)
        self.assertEqual((result["median_ms"], result["p95_ms"], result["cpu_us"]), (10.5, 19, 200))
        self.assertEqual((result["window_qps"], result["peak_query_bytes"]), (20, 20))
        self.assertTrue(workload.overlaps(samples[0], samples[1]))
        self.assertFalse(workload.overlaps(dict(start=0, finish=2), dict(start=2, finish=3)))

    def test_missing_or_duplicate_query_logs(self):
        raw = self.lab.token("one") + "\t" + "\t".join(str(i) for i in range(12))
        self.lab.sql = Mock(side_effect=["", raw, "", raw + "\n" + raw, "", raw])
        with self.assertRaises(Inconclusive):
            self.lab.records(["one", "two"])
        with self.assertRaises(AssertionError):
            self.lab.records(["one"])
        self.assertEqual(self.lab.records(["one"])["one"]["external_bytes"], 11)

    def test_memory_scope_headers(self):
        for scope, reason in (
            ("user", "Code: 241. DB::Exception: User memory limit exceeded: would use 64.14 MiB"),
            ("query", "ExceptionWhileProcessing\t241\tCode: 241. DB::Exception: "
                      "Query memory limit exceeded: would use 64.94 MiB"),
            ("user", "Memory limit (for user) exceeded"),
            ("query", "DB::Exception: Memory limit (for query) exceeded"),
        ):
            with self.subTest(reason=reason):
                workload.require_memory_scope(reason, scope)
                other = "query" if scope == "user" else "user"
                with self.assertRaises(Inconclusive):
                    workload.require_memory_scope(reason, other)

    def test_memory_scope_rejects_missing_or_misleading_evidence(self):
        for reason in ("", "Code: 241. DB::Exception: Memory limit exceeded",
                       "Code: 241. DB::Exception: Memory limit (total) exceeded for query",
                       "Code: 241. DB::Exception: User memory limit exceeded: for query",
                       "ExceptionWhileProcessing\t210\tQuery memory limit exceeded",
                       "Code: 210. DB::Exception: Query memory limit exceeded",
                       "Network issue for query: SELECT 'Query memory limit exceeded'"):
            with self.subTest(reason=reason), self.assertRaises(Inconclusive):
                workload.require_memory_scope(reason, "query")

    def test_spill_requires_counter_and_identical_output(self):
        result = "1000000\t499999500000\t991"
        clean = dict(ms=1, cpu=1, start=1, finish=2, rows=1, bytes=1, memory=1,
                     threads=1, spill_parts=0, spill_bytes=0, external_bytes=0)
        for output, writes, error in [(result + "0", 1, AssertionError), (result, 0, Inconclusive),
                                      (result, 2, None)]:
            self.lab.sql = Mock(side_effect=[result, "MEMORY_LIMIT_EXCEEDED", "",
                                             "ExceptionWhileProcessing\t241\tMemory limit (for query)", output])
            self.lab.records = Mock(return_value={"reference": clean, "external": dict(clean, spill_parts=writes)})
            if error:
                with self.assertRaises(error):
                    workload.spill(self.lab)
            else:
                workload.spill(self.lab)
                calls = self.lab.sql.call_args_list
                self.assertEqual(calls[1].kwargs["reject"], "MEMORY_LIMIT_EXCEEDED")
                self.assertIn("max_bytes_before_external_group_by=25165824", calls[-1].args[0])
                self.assertIn("max_memory_usage=67108864", calls[-1].args[0])

    def test_recovery_failure_stops_and_cleans_project(self):
        self.lab.compose = Mock(return_value="cid")
        self.lab.sql = Mock(return_value=perf.VERSION)
        self.lab.stats = Mock()
        self.lab.health = Mock(side_effect=[None, CommandError("lost")])
        second = Mock()
        with patch("perf_lab.shutil.which", return_value="docker"), patch("perf_lab.PerformanceLab", return_value=self.lab), \
                patch("perf_lab.checked", side_effect=[json.dumps(dict(Memory=3*GIB, NanoCpus=2*10**9)), "img"]), \
                patch("perf_lab.invoke", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            perf.performance_suite({"metrics": Mock(), "spill": second}, [], "lightweight", False)
        second.assert_not_called()
        self.lab.compose.assert_called_with("down", "--volumes", timeout=180)
        report = json.loads((self.lab.target / "results.json").read_text())
        self.assertEqual(report["cleanup"], "done")
        self.assertEqual(report["not_run"], ["spill"])
        self.assertEqual(report["results"][0]["recovery"], "failed")
        self.assertIn("lost", (self.lab.target / "summary.md").read_text())

    def test_failed_start_still_attempts_teardown(self):
        self.lab.compose = Mock(side_effect=["", CommandError("setup"), ""])
        with patch("perf_lab.shutil.which", return_value="docker"), patch("perf_lab.PerformanceLab", return_value=self.lab), \
                patch("perf_lab.invoke", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                redirect_stdout(io.StringIO()), self.assertRaisesRegex(CommandError, "setup"):
            perf.performance_suite({"history": Mock()}, [], "lightweight", False)
        self.lab.compose.assert_called_with("down", "--volumes", timeout=180)
        report = json.loads((self.lab.target / "results.json").read_text())
        self.assertEqual(report["setup"], "error")
        self.assertEqual(report["not_run"], ["history"])
