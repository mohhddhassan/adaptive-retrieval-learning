"""Synthetic offline records only. No live reports are required or discovered."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import evidence
import evidence_checks as checks
from runner import mapping
from topology import VERSION


def assertion(label, value=True):
    return dict(check=label, observed=value, expected=value)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.owners = evidence.plan()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "results.json"
        self.data = dict(project="arl-lab-0123456789ab", setup="passed", cleanup="done",
                         version=VERSION, image_id="sha256:" + "0" * 64, results=[self.case("queries")])
        self.row = self.data["results"][0]

    def case(self, name):
        return dict(id=name, status="passed", **mapping(self.rows, name), events=[
            dict(sql="SELECT 3", observed="3"), assertion(checks.ANCHORS[name], "3")])

    def read(self):
        self.path.write_text(json.dumps(self.data))
        return evidence.collect([self.path], self.owners, self.rows)

    def test_inventory(self):
        self.assertEqual((len(self.rows), len(self.owners)), (156, 52))
        self.assertEqual(sum(len(r["experiments"]) for r in self.rows), 230)
        self.assertEqual(sum(len(r["experiments"]) > 1 for r in self.rows), 50)
        self.assertEqual({r["id"] for r in self.rows if not r["experiments"]},
                         {"clickhouse.introduction.q1", "clickhouse.introduction.q4", "clickhouse.keeper.q2"})

    def test_multilab_and_reference(self):
        report = evidence.consolidate(self.rows, self.owners, self.read())
        items = {r["id"]: r for r in report["items"]}
        self.assertEqual(items["clickhouse.introduction.q1"]["evidence"], "reference")
        self.assertEqual(items["clickhouse.first-queries.lesson"]["remaining"], ["ports"])
        self.assertEqual(items["clickhouse.first-queries.lesson"]["evidence"], "partial")
        self.assertEqual(report["summary"]["with_pass"], 1)
        self.assertEqual({r["status"] for r in report["items"]}, {"reviewed"})
        self.assertEqual(report["summary"]["reviewed"], 156)
        self.assertTrue(report["summary"]["outstanding"])

    def test_approved_course_still_requires_evidence(self):
        report = evidence.consolidate(self.rows, self.owners, [])
        self.assertEqual(report["summary"]["items"], {"missing": 153, "reference": 3})
        self.assertEqual(report["summary"]["reviewed"], 156)
        self.assertEqual(report["summary"]["with_pass"], 0)
        self.assertEqual(evidence.markdown(report).count(" | yes | "), 156)

    def test_all_suites_and_profile_requirements(self):
        runs = [dict(project=suite, profile="single" if suite == "single" else "lightweight",
                     cases=[dict(id=n, status="passed", legacy=False)
                            for n, owner in self.owners.items() if owner == suite])
                for suite in set(self.owners.values())]
        first = evidence.consolidate(self.rows, self.owners, runs)
        self.assertEqual(first["summary"]["outstanding"], ["mismatch", "rolling"])
        runs.append(dict(project="second", profile="standard",
                         cases=[dict(id=n, status="passed", legacy=False) for n in checks.env.CLUSTER]))
        result = evidence.consolidate(self.rows, self.owners, runs)
        self.assertEqual(result["summary"]["with_pass"], 52)
        self.assertEqual(result["summary"]["items"], {"collected": 153, "reference": 3})
        self.assertFalse(result["summary"]["outstanding"])

    def test_unregistered_old_mapping_receives_no_credit(self):
        old = self.case("ports")
        del old["item_sha256"]
        self.data["results"] = [old]
        with self.assertRaisesRegex(ValueError, "fingerprints"):
            self.read()
        old["items"].extend(checks.OLD_PORTS)
        with self.assertRaisesRegex(ValueError, "mapping"):
            self.read()

    def test_stale_or_missing_hash_and_wrong_mapping(self):
        key = self.row["items"][0]
        self.row["item_sha256"][key] = "wrong"
        with self.assertRaisesRegex(ValueError, "fingerprints"):
            self.read()
        self.row["item_sha256"].pop(key)
        with self.assertRaisesRegex(ValueError, "fingerprints"):
            self.read()
        self.row["items"].pop()
        with self.assertRaisesRegex(ValueError, "mapping"):
            self.read()

    def test_empty_inconsistent_or_non_specific_evidence(self):
        for events in ([], [assertion("scans")], [dict(sql="SELECT 1", observed="1"), assertion("ready")],
                       self.row["events"] + [dict(check="x", observed=False, expected=0)],
                       self.row["events"] + [dict(check="x")],
                       self.row["events"] + [dict(sql="SELECT 1", expected_error="A", error="B")]):
            with self.subTest(events=events), self.assertRaises(ValueError):
                self.row["events"] = events
                self.read()

    def test_version_cleanup_and_setup(self):
        for key, value in (("version", "unknown"), ("image_id", ""), ("setup", "error"),
                           ("cleanup", "kept"), ("error", "timeout"), ("project", "arl-ops-0123456789ab")):
            with self.subTest(key=key), patch.dict(self.data, {key: value}), self.assertRaises(ValueError):
                self.read()

    def test_duplicate_or_unknown_case(self):
        self.data["results"].append(self.row)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.read()
        self.data["results"].pop()
        self.row["id"] = "unknown"
        with self.assertRaisesRegex(ValueError, "wrong-suite"):
            self.read()

    def test_duplicate_or_conflicting_run(self):
        self.read()
        other = self.root / "another.json"
        other.write_bytes(self.path.read_bytes())
        paths = [other, self.path]
        self.assertEqual(len(evidence.collect(paths, self.owners, self.rows)), 1)
        self.row["status"] = "failed"
        self.read()
        with self.assertRaisesRegex(ValueError, "conflicting copies"):
            evidence.collect(paths, self.owners, self.rows)

    def test_readiness_retry_and_failed_write(self):
        retry = dict(node="ch1", sql="SELECT version()", observed="", error="starting")
        with self.assertRaisesRegex(ValueError, "unresolved"):
            checks.check_sql("queries", self.row["events"][:1] + [retry])
        probe = dict(node="ch1", sql="SELECT version()", observed=VERSION)
        self.assertEqual(checks.check_sql("queries", [retry, probe, self.row["events"][0]]), 0)
        with self.assertRaisesRegex(ValueError, "unresolved"):
            checks.check_sql("queries", [dict(sql="INSERT INTO t VALUES (1)", error="timeout"),
                                         dict(sql="INSERT INTO t VALUES (1)", observed="")])
        with self.assertRaisesRegex(ValueError, "negative"):
            checks.check_sql("update", [dict(sql="SELECT 1", observed="1")])

    def test_missing_natural_merge(self):
        self.data["results"] = [self.case("merges")]
        with self.assertRaisesRegex(ValueError, "natural merge"):
            self.read()

    def test_stale_inventory_and_missing_registry(self):
        with patch.object(evidence.validate, "fingerprint", return_value="invalid"):
            with self.assertRaisesRegex(ValueError, "stale"):
                evidence.plan()
        with patch.dict(evidence.ANCHORS, {"unexpected": "unused"}):
            with self.assertRaisesRegex(ValueError, "registry"):
                evidence.plan()

    def test_bad_json(self):
        for payload in ('{"x":1,"x":2}', '{', '{}', '[]', '{"x":NaN}'):
            self.path.write_text(payload)
            with self.assertRaises(ValueError):
                evidence.collect([self.path], self.owners, self.rows)

    def test_failed_or_inconclusive_attempt_never_overwrites(self):
        other = self.root / "other.json"
        self.read()
        other.write_bytes(self.path.read_bytes())
        self.data["project"] = "arl-lab-111111111111"
        for state in ("failed", "error", "inconclusive"):
            self.row["status"] = state
            failed = evidence.consolidate(self.rows, self.owners, self.read())
            self.assertEqual(failed["summary"]["with_pass"], 0)
            a = evidence.collect([self.path, other], self.owners, self.rows)
            b = evidence.collect([other, self.path], self.owners, self.rows)
            self.assertEqual(a, b)
            report = evidence.consolidate(self.rows, self.owners, a)
            self.assertEqual(report["experiments"]["queries"]["evidence"], "conflict")
            self.assertEqual(report["summary"]["with_pass"], 1)

    def test_bad_recovery_or_wrong_plan(self):
        self.data.update(project="arl-perf-0123456789ab", profile="standard", not_run=[],
                         limits=checks.asdict(checks.BUDGETS["standard"]), planned=["metrics"])
        row = self.case("metrics")
        self.data["results"] = [row]
        row["recovery"] = "failed"
        with self.assertRaisesRegex(ValueError, "recovery"):
            self.read()
        row["recovery"] = "passed"
        self.read()
        self.data["not_run"] = ["dashboard"]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.read()

    def test_rolling_requires_real_profile_evidence(self):
        events = [dict(replica_versions={"ch1": VERSION, "ch2": checks.env.PREVIOUS.split(":")[-1]}),
                  dict(replica_versions={"ch1": VERSION, "ch2": VERSION})]
        for i, (node, peer) in enumerate((("ch1", "ch2"), ("ch2", "ch1"))):
            events += [dict(drained=node, routed_to=peer, remaining=1),
                       dict(node=peer, sql=f"INSERT SETTINGS insert_quorum=2, x=1 VALUES ({10+i})",
                            observed="", error="TOO_FEW_LIVE_REPLICAS", expected_error="TOO_FEW_LIVE_REPLICAS")]
        checks.cluster_evidence("rolling", "lightweight", events, {"containers": 3})
        with self.assertRaisesRegex(ValueError, "topology"):
            checks.cluster_evidence("rolling", "standard", events, {"containers": 6})
        del events[-1]["error"]
        with self.assertRaisesRegex(ValueError, "rejection"):
            checks.cluster_evidence("rolling", "lightweight", events, {"containers": 3})

    def test_cli_preserves_inputs_and_excludes_raw_output(self):
        self.row["events"].append(dict(command=["sensitive-token"], output="/private/path"))
        self.read()
        original = self.path.read_bytes()
        with patch.object(evidence, "ROOT", self.root), patch.object(evidence, "plan",
                return_value=(self.rows, self.owners)), redirect_stdout(io.StringIO()):
            evidence.main(["--check-plan"])
            target = self.root / "reports"
            self.assertFalse(target.exists())
            evidence.main([str(self.path)])
            self.assertEqual(self.path.read_bytes(), original)
            for ext in ("md", "json"):
                text = (target / ("verification." + ext)).read_text()
                self.assertIn("clickhouse.first-queries.lesson", text)
                self.assertNotIn("sensitive-token", text)
                self.assertNotIn("/private/path", text)
            with self.assertRaises(SystemExit) as exc:
                evidence.main(["--require-complete", str(self.path)])
            self.assertEqual(exc.exception.code, 1)
            self.row["status"] = "inconclusive"
            self.read()
            with self.assertRaises(SystemExit):
                evidence.main([str(self.path)])
