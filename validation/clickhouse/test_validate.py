import unittest
from unittest.mock import Mock

from validate import COURSE, ROOT, audit, inventory, smoke, yaml


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.items = inventory(COURSE)
        self.plan = yaml.safe_load((ROOT / "coverage.yaml").read_text())

    def test_complete(self):
        rows = audit(self.items, self.plan)
        self.assertEqual(len(rows), 156)
        self.assertEqual(sum(r["id"].endswith(".lesson") for r in rows), 21)
        self.assertEqual({r["status"] for r in rows}, {"pending"})

    def test_missing(self):
        self.plan["items"].pop()
        self.assertRaises(ValueError, audit, self.items, self.plan)

    def test_duplicate(self):
        self.plan["items"].append(self.plan["items"][0])
        self.assertRaises(ValueError, audit, self.items, self.plan)

    def test_unknown_experiment(self):
        self.plan["items"][0]["experiments"] = ["unknown"]
        self.assertRaises(ValueError, audit, self.items, self.plan)

    def test_changed(self):
        self.items[next(iter(self.items))] = "changed"
        rows = audit(self.items, self.plan)
        self.assertEqual(sum(r["status"] == "stale" for r in rows), 1)

    def test_cleanup_after_wrong_result(self):
        run = Mock(side_effect=["", "", "26.8.81.5\t44", ""])
        self.assertRaises(ValueError, smoke, run)
        self.assertEqual(run.call_args.args[0][-2:], ["down", "--volumes"])

    def test_smoke_protocol(self):
        run = Mock(side_effect=["", "", "26.8.81.5\t45", "container", "sha256:test", ""])
        self.assertEqual(smoke(run)["sum"], 45)
        self.assertEqual(run.call_args.args[0][-2:], ["down", "--volumes"])

    def test_isolation(self):
        config = yaml.safe_load((ROOT / "compose.yaml").read_text())
        self.assertTrue(config["networks"]["lab"]["internal"])
        single = config["services"]["single"]
        self.assertEqual(single["networks"], ["lab"])
        self.assertNotIn("ports", single)
        self.assertEqual(single["profiles"], ["single"])
        for mount in single["volumes"]:
            self.assertIn(mount.split(":")[0], config["volumes"])
