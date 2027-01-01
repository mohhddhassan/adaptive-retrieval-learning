import unittest
from unittest.mock import Mock, patch
from subprocess import CompletedProcess, DEVNULL

from validate import TESTS, GROUPS, ROOT, yaml
from runner import Inconclusive, Lab
from storage import merges, observe_merges, parts


class Experiments(unittest.TestCase):
    def test_registry(self):
        items = yaml.safe_load((ROOT / "coverage.yaml").read_text())["items"]
        self.assertEqual([len(v) for v in GROUPS.values()], [3, 8])
        self.assertEqual(len(TESTS), 11)
        self.assertTrue(set(TESTS) <= {x for row in items for x in row["experiments"]})

    def test_sql_evidence(self):
        lab = Lab()
        lab.db = "lab_queries"
        lab.exec = Mock(return_value=CompletedProcess([], 0, "42\n", ""))
        self.assertEqual(lab.sql("SELECT 42"), "42")
        self.assertEqual(lab.events[0]["sql"], "SELECT 42")
        self.assertEqual(lab.events[0]["observed"], "42")

    def test_wrong_error_is_not_a_pass(self):
        lab = Lab()
        lab.db = "lab_update"
        lab.exec = Mock(return_value=CompletedProcess([], 1, "", "connection refused"))
        with self.assertRaises(RuntimeError):
            lab.sql("ALTER TABLE t UPDATE x=1 WHERE 1", reject="CANNOT_UPDATE_COLUMN")

    def test_merges_resume_on_error(self):
        lab = Mock()
        lab.count.side_effect = RuntimeError("probe failed")
        with self.assertRaises(RuntimeError):
            parts(lab)
        lab.sql.assert_called_with("SYSTEM START MERGES events")

    @patch("runner.subprocess.run")
    def test_inline_insert_receives_eof(self, run):
        lab = Lab()
        lab.db = "lab_queries"
        run.return_value = CompletedProcess([], 0, "", "")
        query = "INSERT INTO scans VALUES (1)"
        lab.sql(query)
        self.assertEqual(run.call_args.args[0][-2:], ["--query", query])
        self.assertEqual(run.call_args.kwargs["stdin"], DEVNULL)
        self.assertEqual(run.call_args.kwargs["timeout"], 45)

    @patch("storage.time")
    def test_completed_merge_between_samples(self, clock):
        clock.monotonic.side_effect = [0, 0.2, 2.4]
        lab = Lab()
        lab.sql = Mock(side_effect=["16 0 16 0", "9 1 16 0"])
        self.assertTrue(observe_merges(lab, 16))
        clock.sleep.assert_called_once_with(2)
        samples = [e for e in lab.events if e.get("phase") == "background"]
        self.assertEqual([s["active_parts"] for s in samples], [16, 9])
        self.assertEqual(samples[-1]["elapsed_seconds"], 2.4)

    @patch("storage.time")
    def test_running_merge_is_inconclusive_even_after_optimize(self, clock):
        clock.monotonic.side_effect = [0, 59, 60]
        lab = Lab()
        lab.count = Mock(return_value=16)
        lab.parts = Mock()

        def respond(query):
            if "system.merges" in query:
                return "16 0 16 1"
            if "GROUP BY p" in query:
                return "1\t8\t28\n2\t8\t28"
            if "min(level)" in query:
                return "2\t1"
            return ""

        lab.sql = Mock(side_effect=respond)
        with self.assertRaises(Inconclusive):
            merges(lab)
        clock.sleep.assert_called_once_with(1)
        lab.sql.assert_any_call("OPTIMIZE TABLE bulk FINAL")
        self.assertIn(dict(phase="before_optimize", natural_merge_observed=False), lab.events)

    def test_part_drop_without_merge_level_is_inconclusive(self):
        lab = Lab()
        lab.sql = Mock(return_value="9 0 16 0")
        self.assertFalse(observe_merges(lab, 16, timeout=0))

    def test_missing_rows_during_merge_fail(self):
        lab = Lab()
        lab.sql = Mock(return_value="9 1 15 0")
        with self.assertRaisesRegex(AssertionError, "rows during merge"):
            observe_merges(lab, 16, timeout=0)

    def test_bulk_merges_resume_if_insert_fails(self):
        lab = Mock()
        lab.sql.side_effect = [None, None, RuntimeError("insert failed"), None]
        with self.assertRaisesRegex(RuntimeError, "insert failed"):
            merges(lab)
        lab.sql.assert_called_with("SYSTEM START MERGES bulk")
