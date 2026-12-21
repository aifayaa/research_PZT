import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from deploy.chart.verify_pair_blocked_release import (
    EXAMPLE_TASK,
    EXAMPLE_TASK_PAIR_BLOCKED,
    NEW_PHASES,
    NEW_PROTOCOL_VERSION,
    OLD_PHASES,
    OLD_PROTOCOL_VERSION,
    verify,
)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True))


def read_json(path):
    return json.loads(path.read_text())


class PairBlockedReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.previous = root / "previous"
        self.current = root / "current"
        old_protocol = {
            "journey": "example-v4",
            "version": OLD_PROTOCOL_VERSION,
            "phases": OLD_PHASES,
            "task": EXAMPLE_TASK,
            "lists": [["pair-1"]],
            "question": "question",
        }
        new_protocol = copy.deepcopy(old_protocol)
        new_protocol.update(
            version=NEW_PROTOCOL_VERSION,
            phases=NEW_PHASES,
            trial_order="pair-major/1.0",
            task=EXAMPLE_TASK_PAIR_BLOCKED,
        )
        pairs = [{"source_id": "source-1", "target_id": "target-1", "bucket": "strong"}]
        old_versions = [
            {"id": "v7", "kind": "research", "trials_per_participant": 45},
            {"id": "v7-review", "kind": "qa", "trials_per_participant": 9},
        ]
        for base in (self.previous, self.current):
            write_json(base / "workbench" / "experience.json", {"journey": "example-v4", "settings": {"phases": OLD_PHASES, "seed": "fixed"}})
            write_json(base / "workbench" / "versions.json", {"active": "v7-review", "versions": old_versions})
            for version in ("v7", "v7-review"):
                version_pool = base / "workbench" / "versions" / version / "pool"
                write_json(version_pool / "manifest.json", {"id": version})
                write_json(version_pool / "protocol.json", old_protocol)
                write_json(version_pool / "experience.json", {"journey": "example-v4", "pairs": pairs})
        current_draft = read_json(self.current / "workbench" / "experience.json")
        current_draft["settings"]["phases"] = NEW_PHASES
        write_json(self.current / "workbench" / "experience.json", current_draft)
        current_catalog = read_json(self.current / "workbench" / "versions.json")
        current_catalog["versions"].extend([
            {"id": "v8", "kind": "research", "trials_per_participant": 30},
            {"id": "v8-review", "kind": "qa", "trials_per_participant": 6},
        ])
        current_catalog["active"] = "v8-review"
        write_json(self.current / "workbench" / "versions.json", current_catalog)
        for version in ("v8", "v8-review"):
            version_pool = self.current / "workbench" / "versions" / version / "pool"
            write_json(version_pool / "manifest.json", {"id": version})
            write_json(version_pool / "protocol.json", new_protocol)
            write_json(version_pool / "experience.json", {"journey": "example-v4", "pairs": pairs})
        for base in (self.previous, self.current):
            with sqlite3.connect(base / "responses.sqlite3") as db:
                db.execute("CREATE TABLE answers(value INTEGER)")
                db.execute("INSERT INTO answers VALUES (4)")
        with sqlite3.connect(self.current / "identity.sqlite3") as db:
            db.execute("CREATE TABLE studies(kind TEXT, state TEXT)")
            db.executemany("INSERT INTO studies VALUES (?,?)", [("research", "draft"), ("qa", "open")])

    def tearDown(self):
        self.temp.cleanup()

    def test_allows_only_pair_blocked_two_phase_contract(self):
        result = verify(self.previous, self.current)
        self.assertEqual(result["phases"], ["ingredients", "full"])
        self.assertEqual(result["trial_order"], "pair-major/1.0")
        self.assertEqual(result["review_trials_per_participant"], 6)
        self.assertEqual(result["research_open"], 0)

    def test_rejects_a_changed_technical_pair(self):
        path = self.current / "workbench" / "versions" / "v8-review" / "pool" / "experience.json"
        changed = read_json(path)
        changed["pairs"][0]["source_id"] = "different-source"
        write_json(path, changed)
        with self.assertRaisesRegex(ValueError, "Technical source and target pairs changed"):
            verify(self.previous, self.current)


if __name__ == "__main__":
    unittest.main()
