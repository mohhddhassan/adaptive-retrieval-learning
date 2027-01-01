"""Offline tests for the sequence, failure paths and evidence requirements."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

import yaml

from cluster import CommandError
import operations as ops
import ops_environment as env
import ops_integrations as integrations
import ops_lab
import ops_recovery
import ops_upgrades
import validate


class OperationsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan = yaml.safe_load((validate.ROOT / "coverage.yaml").read_text())

    def lab(self, name="postgres", profile="lightweight"):
        return ops_lab.OpsLab(self.root, name, profile, "arl-ops-test")

    def test_mapping(self):
        new = set(ops.CASES)
        old = validate.TESTS.keys() | validate.EXPERIMENTS.keys() | validate.PERFORMANCE.keys()
        self.assertEqual((len(new), len(ops.GROUPS)), (15, 6))
        self.assertFalse(new & old)
        self.assertEqual(new | old, {x["id"] for x in self.plan["experiments"]})
        self.assertEqual(sum(map(len, ops.GROUPS.values())), 15)
        rows = [x["id"] for x in self.plan["items"] if new.intersection(x["experiments"])]
        self.assertEqual((len(rows), sum(x.endswith(".lesson") for x in rows)), (41, 6))

    def test_all_layouts(self):
        for profile, max_services, memory, cpus in (("lightweight", 3, 4096, 3), ("standard", 6, 9216, 6)):
            for name in ops.CASES:
                with self.subTest(profile=profile, case=name):
                    lab = self.lab(name, profile)
                    data = yaml.safe_load((self.root / "compose.yaml").read_text())
                    self.assertEqual(lab.config, data)
                    self.assertNotIn(lab.password, str(data))
                    limits = env.budget(data)
                    self.assertLessEqual(limits["containers"], max_services)
                    self.assertLessEqual(limits["memory_mib"], memory)
                    self.assertLessEqual(limits["cpus"], cpus)
                    for network in data["networks"].values():
                        self.assertTrue(network["internal"])
                    for spec in lab.services.values():
                        self.assertFalse({"ports", "privileged", "network_mode", "cap_add"} & spec.keys())
                        self.assertNotIn("latest", spec["image"])
                        for mount in spec.get("volumes", []):
                            source = mount.split(":")[0]
                            if source.startswith("./"):
                                self.assertTrue(mount.endswith(":ro"))
                                ET.parse(self.root / source)
                            else:
                                self.assertIn(source, data["volumes"])
                    if name in env.ARCHIVE:
                        self.assertIn("archive:/var/lib/clickhouse/backups", lab.services["ch1"]["volumes"])

    def test_cluster_sizes_and_stable_keeper(self):
        for profile, size, votes in (("lightweight", 2, 1), ("standard", 3, 3)):
            lab = self.lab("rolling", profile)
            self.assertEqual(len(lab.nodes), size)
            self.assertEqual(len(ET.parse(self.root / "ch1.xml").findall("zookeeper/node")), votes)
            for i in range(1, votes+1):
                k = f"keeper{i}"
                self.assertEqual(lab.services[k]["image"], env.IMAGE)
                self.assertEqual(len(ET.parse(self.root / (k+".xml")).findall(
                    "keeper_server/raft_configuration/server")), votes)
            self.assertNotEqual(lab.services["ch1"]["image"], env.IMAGE)

    def test_cli(self):
        (self.root / "coverage.yaml").write_text(yaml.safe_dump(self.plan))
        (self.root / "reports").mkdir()
        marker = self.root / "reports/results.json"
        marker.write_text("previous")
        for args, ids, selected in [
                (["--run", "operations"], ops.CASES, "lightweight"),
                (["--run", "object-storage"], ops.GROUPS["object-storage"], "lightweight"),
                (["--experiment", "rolling", "--profile", "standard"], ["rolling"], "standard")]:
            with patch.object(validate, "ROOT", self.root), patch("sys.argv", ["validate.py", *args]), \
                    patch.object(ops, "operations_suite") as run, patch.object(validate, "inventory"), \
                    patch.object(validate, "audit", return_value=[]), redirect_stdout(io.StringIO()):
                validate.main()
                cases, rows, profile = run.call_args.args
                self.assertEqual((list(cases), profile), (list(ids), selected))
                self.assertEqual(marker.read_text(), "previous")
        with patch("sys.argv", ["validate.py", "--run", "operations", "--keep"]), \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            validate.main()

    @patch("ops_lab.shutil.which", return_value="docker")
    def test_preflight_rejects_remote_unsupported_and_low_resources(self, executable):
        for context, info in [("ssh://example.invalid", ""), ("unix:///tmp/test", "linux riscv 8 9000000000"),
                              ("unix:///tmp/test", "linux aarch64 8 1500000000"),
                              ("unix:///tmp/test", "linux x86_64 2 9000000000")]:
            with patch("ops_lab.engine", side_effect=[context, info]), self.assertRaises(RuntimeError):
                ops_lab.preflight(self.root, [dict(memory_mib=4096, cpus=3)], "lightweight")

    def test_no_concurrent_run(self):
        with ops.exclusive(self.root), self.assertRaises(SystemExit):
            with ops.exclusive(self.root):
                self.fail()

    def test_expected_error_and_redaction(self):
        lab = self.lab()
        for message in ("(ACCESS_DENIED)", "Received exception from server (SYNTAX_ERROR) (ACCESS_DENIED)"):
            with self.assertRaises(CommandError):
                ops_lab.server_error(message, ("ACCESS_DENIED",))
        p = subprocess.CompletedProcess([], 1, "", "Received exception from server (ACCESS_DENIED) " + lab.password)
        with patch("ops_lab.subprocess.run", return_value=p) as run:
            lab.sql("check " + lab.password, reject=("ACCESS_DENIED",))
            self.assertNotIn(lab.password, str(lab.events))
            self.assertIn("-T", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        with patch("ops_lab.subprocess.run", side_effect=subprocess.TimeoutExpired([lab.password], 1)), \
                self.assertRaises(CommandError) as err:
            lab.sql("check", reject=("TIMEOUT_EXCEEDED",))
        self.assertNotIn(lab.password, str(err.exception))

    def test_cleanup_verifies_project_resources(self):
        lab = self.lab()
        lab.compose = Mock()
        with patch("ops_lab.engine", side_effect=["", "volume-remains"]) as cli, self.assertRaises(AssertionError):
            lab.cleanup()
        self.assertIn("label=com.docker.compose.project=" + lab.project, cli.call_args.args)
        lab.compose.assert_called_with("down", "--volumes", "--remove-orphans", timeout=180)

    def test_sequence_and_checkpoints(self):
        for fault in ("none", "case", "recovery", "cleanup", "startup", "interrupt"):
            root = self.root / fault
            trace = []
            passwords = []

            def fake(folder, name, profile, project):
                lab = ops_lab.OpsLab(folder, name, profile, project)
                passwords.append(lab.password)
                lab.image = Mock()
                lab.start = lambda: step("start", name, "startup")
                lab.healthy = lambda: step("health", name, "recovery")
                lab.sample = Mock()
                lab.cleanup = lambda: step("down", name, "cleanup")
                return lab

            def step(action, name, key):
                trace.append((name, action))
                if fault == key and name == "roles":
                    raise CommandError(passwords[0])

            def case(lab):
                if lab.case == "roles" and fault == "interrupt":
                    raise KeyboardInterrupt()
                step("run", lab.case, "case")

            cases = {"roles": case, "policies": case}
            with patch.object(ops, "OpsLab", side_effect=fake), patch.object(ops, "preflight",
                    return_value=dict(platform="linux/arm64")), redirect_stdout(io.StringIO()):
                if fault == "none":
                    ops.operations_suite(cases, [], "lightweight", root)
                else:
                    with self.assertRaises(KeyboardInterrupt if fault == "interrupt" else SystemExit):
                        ops.operations_suite(cases, [], "lightweight", root)
            path = next(root.rglob("results.json"))
            report = json.loads(path.read_text())
            self.assertIn(("roles", "down"), trace)
            self.assertNotIn(passwords[0], path.read_text())
            if fault in ("none", "case"):
                self.assertLess(trace.index(("roles", "down")), trace.index(("policies", "start")))
                self.assertEqual(report["not_run"], [])
            else:
                self.assertEqual(report["not_run"], ["policies"])
                self.assertNotIn(("policies", "start"), trace)
            self.assertEqual(report["cleanup"], "failed" if fault == "cleanup" else "done")

    def test_offset_evidence(self):
        self.assertEqual(integrations.offsets("arl events 0 6000 10000 4000 x"), (6000, 10000, 4000))
        for text in ("arl events 0 - 10000 -", "other events 0 0 1 1", "", "arl events 1 0 1 1",
                     "arl events 0 1 1 0\narl events 0 1 1 0"):
            self.assertIsNone(integrations.offsets(text))

    def test_restore_resumes_after_failure(self):
        lab = self.lab("restore")
        lab.tool = Mock()
        with self.assertRaises(RuntimeError):
            with ops_recovery.hidden(lab, "sunday"):
                raise RuntimeError()
        self.assertEqual(lab.tool.call_args.args[-1], ops_recovery.ARCHIVE_PATH+"sunday.zip")
        with self.assertRaises(ValueError):
            with ops_recovery.hidden(lab, "../other"):
                self.fail()

    def test_recovery_uses_clean_volume(self):
        lab = self.lab("versions")
        lab.compose = lab.identify = Mock()
        lab.sql = Mock(return_value=env.PREVIOUS.split(":")[1])
        lab.replace("ch1", env.PREVIOUS, fresh=True)
        self.assertEqual(lab.services["ch1"]["volumes"][0], "clean:/var/lib/clickhouse")
        self.assertIn("archive:/var/lib/clickhouse/backups", lab.services["ch1"]["volumes"])

    def test_quorum_contract(self):
        lab = self.lab("rolling")
        lab.sql = Mock()
        for blocked in (True, False):
            ops_upgrades.quorum_write(lab, "ch2", 2, blocked)
            self.assertIn("insert_quorum=2", lab.sql.call_args.args[0])
            self.assertEqual(lab.sql.call_args.kwargs["reject"], ("TOO_FEW_LIVE_REPLICAS",) if blocked else ())

    def test_part_interruption_guard(self):
        lab = self.lab("mismatch")
        lab.identify = Mock(return_value="test-cid")
        with patch("ops_upgrades.engine", return_value="foreign") as cli, self.assertRaises(AssertionError):
            with ops_upgrades.disconnect_parts(lab):
                self.fail()
        self.assertEqual(cli.call_count, 1)
        with patch("ops_upgrades.engine", return_value=lab.project) as cli, self.assertRaises(RuntimeError):
            with ops_upgrades.disconnect_parts(lab):
                raise RuntimeError()
        self.assertEqual(cli.call_args.args[1], "connect")

    def test_postgres_driver_check_preserves_server_error(self):
        lab = self.lab()
        lab.tool = Mock(side_effect=lambda *a: "ink" if a[-1].startswith("SELECT title") else "ready")
        lab.compose = Mock()
        initial = "1\tpen\t4\n2\tbook\t5\n3\tink\t6"
        updated = initial.replace("pen", "pencil")
        responses = iter([initial, initial, updated, initial, initial, None, updated, updated])

        def query(sql, **options):
            if "INNER JOIN" in sql:
                result = next(responses)
                if result is None:
                    lab.events.append(dict(expected_error="STD_EXCEPTION",
                        error='pqxx::broken_connection: could not translate host name "pg" to address'))
                return result

        lab.sql = query
        integrations.postgres(lab)
        self.assertEqual(lab.events[-1]["check"], "refreshed checkpoint")
        self.assertEqual(lab.events[-1]["observed"], updated)

    def test_object_store_fallback_is_bounded_and_redacted(self):
        for case in ("s3", "queue"):
            lab = self.lab(case)
            limits = env.budget(lab.config)
            lab.image = Mock(side_effect=[CommandError("pull access denied for minio/minio"), None])
            with redirect_stdout(io.StringIO()):
                lab.prepare_image(env.MINIO, "linux/arm64")
            lab.image.assert_called_with(env.S3_FALLBACK, "linux/arm64")
            self.assertEqual(env.budget(lab.config), limits)
            text = (self.root / "compose.yaml").read_text()
            self.assertNotIn(lab.password, text)
            self.assertEqual(yaml.safe_load(text)["services"]["objects"]["environment"]["S3_BUCKET"], "events")
            self.assertIn("objects:8333/events/", integrations.location(lab, "x"))
            lab.sql = Mock(side_effect=["", "7"])
            lab.tool = Mock()
            integrations.bucket(lab)
            lab.tool.assert_not_called()
            self.assertIn("ready.csv", lab.sql.call_args.args[0])

    def test_other_pull_failures_stay_errors(self):
        lab = self.lab("s3")
        for image, error in ((env.MINIO, "network timeout"),
                             (env.POSTGRES, "pull access denied for minio/minio")):
            lab.image = Mock(side_effect=CommandError(error))
            with self.assertRaises(CommandError):
                lab.prepare_image(image, "linux/amd64")
            lab.image.assert_called_once()
            self.assertEqual(lab.services["objects"]["image"], env.MINIO)
            self.assertIn("objects:9000/events/", integrations.location(lab, "x"))

    def test_backup_timeout_does_not_reissue_write(self):
        lab = self.lab("backup")
        lab.execute = Mock(side_effect=CommandError("Docker command timed out after 120s"))
        with self.assertRaisesRegex(CommandError, "timed out"):
            ops_recovery.monday(lab)
        inserts = [e for e in lab.events if e.get("sql", "").startswith("INSERT")]
        self.assertEqual(len(inserts), 1)
        self.assertIn("SELECT", inserts[0]["sql"])
        self.assertIn("timed out", inserts[0]["error"])
        self.assertTrue(inserts[0]["query_id"].endswith("-monday"))

    def test_incremental_requires_exactly_one_new_row(self):
        lab = self.lab("backup")
        for rows in ("1000\t0", "1002\t2", "1001\t0"):
            lab.sql = Mock(side_effect=["", rows])
            with self.assertRaises(AssertionError):
                ops_recovery.monday(lab)

    def test_retired_volume_cleanup_is_scoped_and_rechecked(self):
        lab = self.lab("versions")
        lab.compose = Mock()
        volume = lab.project + "_ch1"
        labels = json.dumps({"com.docker.compose.project": lab.project, "com.docker.compose.volume": "ch1"})
        self.assertFalse(lab.remove_retired_store(volume))
        lab.services["ch1"]["volumes"][0] = "clean:/var/lib/clickhouse"
        with patch("ops_lab.engine", side_effect=["", volume, labels, "", volume, "", ""]) as cli:
            lab.cleanup()
        self.assertEqual(cli.call_args_list[4].args, ("volume", "rm", volume))
        self.assertEqual(cli.call_args_list[5].args[:2], ("volume", "ls"))
        self.assertEqual(cli.call_args_list[6].args[:2], ("network", "ls"))

    def test_no_removal_for_foreign_multiple_or_attached_volumes(self):
        lab = self.lab("versions")
        lab.services["ch1"]["volumes"][0] = "clean:/var/lib/clickhouse"
        volume = lab.project + "_ch1"
        with patch("ops_lab.engine") as cli:
            for item in ("", "foreign_ch1", volume + "\nother", lab.project + "_archive"):
                self.assertFalse(lab.remove_retired_store(item))
            cli.assert_not_called()
        for owner, key, attached in (("foreign", "ch1", ""), (lab.project, "archive", ""),
                                     (lab.project, "ch1", "stopped-container")):
            labels = json.dumps({"com.docker.compose.project": owner, "com.docker.compose.volume": key})
            with patch("ops_lab.engine", side_effect=[labels, attached]) as cli, self.assertRaises(AssertionError):
                lab.remove_retired_store(volume)
            self.assertFalse(any("rm" in c.args for c in cli.call_args_list))
