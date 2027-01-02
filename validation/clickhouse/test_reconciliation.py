"""Synthetic plan transitions and fault injection. No Docker or private files."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import evidence
import evidence_checks as checks
from ops_recovery import BLOCKED, PROBE, RETRY, CommandError, permission_probe
import reconciliation as rec
from runner import Lab, mapping
from test_evidence import assertion
import validate


class Probe(Lab):
    def __init__(self, outcome="denied"):
        self.events = []
        self.mode = None
        self.outcome = outcome

    def compose(self, *args):
        assert args[:7] == ("exec", "-T", "--user", "clickhouse", "ch1", "bash", "-ec")
        assert args[-1] == PROBE
        if "mkdir" in args[7] or "chmod 700" in args[7]:
            self.mode = "700"
        if "chmod 500" in args[7]:
            self.mode = "500"
        return self.mode

    def sql(self, query, timeout):
        event = dict(sql=query, observed="")
        self.events.append(event)
        if query == BLOCKED and self.outcome != "success":
            assert self.mode == "500"
            event["error"] = {
                "denied": "Received exception from server. Code: 76. Permission denied: " + PROBE,
                "timeout": "Docker command timed out",
                "unrelated": "Received exception from server. Code: 76. Permission denied: /other (query:" + query,
                "disk": "Received exception from server. Code: 36. Disk not allowed " + PROBE,
            }[self.outcome]
            raise CommandError(event["error"])
        assert query == BLOCKED or (self.mode == "700" and query == RETRY)
        event["observed"] = "id\tBACKUP_CREATED"
        return event["observed"]


class ReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, cls.owners = evidence.plan()
        cls.entries = validate.course_entries(validate.COURSE)
        cls.old, cls.rules = rec.transition()

    def test_link_totals_and_scope(self):
        self.assertEqual(sum(len(r["experiments"]) for r in self.old), 198)
        self.assertEqual(sum(len(r.get("supplementary", [])) for r in self.rows), 11)
        self.assertEqual(sum(len(r.get("supporting_sources", [])) for r in self.rows), 6)
        self.assertEqual(len(self.rules["links"]), 35)
        row = next(r for r in self.rows if r["id"].endswith("scenario.memory-limit.q1"))
        self.assertEqual((row["experiments"], row["supplementary"]), (["spill"], ["limits"]))
        records = [dict(profile="standard", project="case", cases=[
            dict(id="spill", status="passed", legacy=False)])]
        item = evidence.consolidate([row], self.owners, records)["items"][0]
        self.assertEqual(item["evidence"], "collected")
        self.assertEqual(item["supplementary_status"], {"limits": "missing"})
        records[0]["cases"][0]["id"] = "limits"
        self.assertEqual(evidence.consolidate([row], self.owners, records)["items"][0]["evidence"], "missing")

    def test_approval_only_affects_review_fingerprint(self):
        entries = copy.deepcopy(self.entries)
        row = next(r for r in self.rows if r["id"] == "clickhouse.backup.q3")
        entries[row["id"]]["reviewed"] = not row["reviewed"]
        rows = copy.deepcopy(self.rows)
        rec.verify_transition(rows, entries)
        updated = next(r for r in rows if r["id"] == row["id"])
        self.assertNotEqual(row["review_sha256"], updated["review_sha256"])
        self.assertEqual(row["mapping_sha256"], updated["mapping_sha256"])
        self.assertFalse(updated["reviewed"])
        self.assertEqual(updated["status"], "pending")
        for name in self.owners:
            self.assertEqual(mapping(self.rows, name), mapping(rows, name))
        report = evidence.consolidate(rows, self.owners, [])
        self.assertEqual(report["summary"]["reviewed"], 155)
        self.assertIn("| clickhouse.backup.q3 | mcq | no |", evidence.markdown(report))
        self.assertEqual({r["transition"] for r in rows if r["id"].endswith("backup.q3")},
                         {"material-change"})

    def test_content_changes_require_reconciliation(self):
        for key in ("clickhouse.backup.q3", "clickhouse.introduction.q1"):
            entries = copy.deepcopy(self.entries)
            entries[key]["reviewed"] = not entries[key]["reviewed"]
            rec.verify_transition(self.rows, entries)
            self.assertEqual(validate.fingerprint(entries[key]), validate.fingerprint(self.entries[key]))
            entries[key]["answer"] = 99
            rows = copy.deepcopy(self.rows)
            next(r for r in rows if r["id"] == key)["sha256"] = validate.fingerprint(entries[key])
            with self.assertRaisesRegex(ValueError, "content"):
                rec.verify_transition(rows, entries)

    def test_mapping_drift_and_overlap(self):
        rows = copy.deepcopy(self.rows)
        row = next(r for r in rows if r.get("supplementary"))
        row["supplementary"] = list(row["experiments"])
        with self.assertRaisesRegex(ValueError, "links"):
            rec.verify_transition(rows, self.entries)
        plan = validate.yaml.safe_load((validate.ROOT / "coverage.yaml").read_text())
        plan["items"] = rows
        with self.assertRaisesRegex(ValueError, "supplementary"):
            validate.audit(validate.inventory(validate.COURSE), plan)

    def test_registered_input_requires_original_bytes_and_mapping(self):
        project = "arl-lab-000000000abc"
        row = dict(id="ports", items=mapping(self.old, "ports")["items"] + sorted(checks.OLD_PORTS),
                   status="passed", events=[dict(sql="SELECT 1", observed="1"), assertion("native result")])
        data = dict(project=project, setup="passed", cleanup="done", version=checks.VERSION,
                    image_id="sha256:" + "c"*64, results=[row])
        raw = json.dumps(data).encode()
        registry = {rec.digest(project.encode()): rec.digest(raw)}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "case.json"
            path.write_bytes(raw)
            with patch.object(rec, "transition", return_value=(self.old, dict(project_to_input_sha256=registry))):
                run = evidence.collect([path], self.owners, self.rows)[0]
                self.assertEqual(run["cases"][0]["provenance"], "reused")
                path.write_bytes(raw + b" ")
                with self.assertRaisesRegex(ValueError, "historical input changed"):
                    evidence.collect([path], self.owners, self.rows)
            with self.assertRaises(ValueError):
                evidence.collect([path], self.owners, self.rows)

    def test_current_binding_required(self):
        case = dict(id="queries", **mapping(self.rows, "queries"), status="passed",
                    events=[dict(sql="SELECT 1", observed="1"), assertion("scans")])
        for field in ("experiment_revision", "mapping_sha256", "plan_version"):
            invalid = {**case, field: 0}
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                checks.inspect_case({}, "single", invalid, self.rows)

    def test_archived_cases_and_profile_refresh(self):
        def record(name, profile, old=True, status="passed"):
            return dict(project=name + profile, profile=profile, cases=[
                dict(id=name, status=status, legacy=old, provenance=rec.provenance(name, profile, old))])

        history = [record(n, p) for n in ("mismatch", "rolling") for p in checks.env.PROFILES]
        history.append(record("backup", "lightweight"))
        owners = {n: "operations" for n in ("mismatch", "backup", "rolling")}
        report = evidence.consolidate([], owners, history)
        self.assertEqual(report["summary"]["outstanding"], ["backup", "mismatch"])
        self.assertEqual(report["experiments"]["mismatch"]["missing_profiles"], ["standard"])
        history.extend([record("mismatch", "standard", False), record("backup", "standard", False)])
        self.assertFalse(evidence.consolidate([], owners, history)["summary"]["outstanding"])
        history.append(record("backup", "lightweight", False, "failed"))
        self.assertEqual(evidence.consolidate([], owners, history)["experiments"]["backup"]["evidence"],
                         "conflict")

    def test_permission_denial_and_restoration(self):
        lab = Probe()
        permission_probe(lab)
        checks.verify_permission(lab.events)
        for i in range(len(lab.events)):
            with self.assertRaises(ValueError):
                checks.verify_permission(lab.events[:i] + lab.events[i+1:])

    def test_permission_faults_restore_access(self):
        for outcome in ("timeout", "unrelated", "disk", "success"):
            lab = Probe(outcome)
            with self.subTest(outcome=outcome), self.assertRaises((AssertionError, CommandError)):
                permission_probe(lab)
            self.assertEqual(lab.mode, "700")
            self.assertFalse(any(e.get("sql") == RETRY for e in lab.events))

    def test_scope_requires_matching_memory_exception(self):
        sql = [dict(sql="SELECT 1", expected_error="MEMORY_LIMIT_EXCEEDED", query_id="one"),
               dict(sql="SELECT exception FROM system.query_log WHERE query_id='one' AND exception_code=241",
                    observed="Code: 241. DB::Exception: User memory limit exceeded")]
        events = [assertion("bounded concurrent result")]
        checks.observations("limits", events, events, sql, False)
        sql[-1]["observed"] = "Query memory limit exceeded"
        with self.assertRaises(ValueError):
            checks.observations("limits", events, events, sql, False)

    def test_fetch_requires_real_queue_error(self):
        checks_seen = [assertion("mixed binaries", 2), assertion("pause on divergence", "1"),
                       assertion("source progressed", "1\n2")]
        sql = [dict(sql="SELECT last_exception FROM system.replication_queue WHERE type='GET_PART'",
                    observed="p1\t1\tDNS error")]
        checks.observations("mismatch", [], checks_seen, sql, False)
        sql[0]["observed"] = ""
        with self.assertRaisesRegex(ValueError, "failed part fetch"):
            checks.observations("mismatch", [], checks_seen, sql, False)
