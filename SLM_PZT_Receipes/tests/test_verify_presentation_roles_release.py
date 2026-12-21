import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from deploy.chart.verify_presentation_roles_release import (
    EXAMPLE_QUESTION_FR,
    EXAMPLE_TASK,
    PREVIOUS_QUESTION,
    PROTOCOL_VERSION,
    verify,
)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True))


class PresentationRolesReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.previous = root / "previous"
        self.current = root / "current"
        old_protocol = {
            "journey": "example-v4",
            "question": PREVIOUS_QUESTION,
            "task": {"version": "explanatory-example-fr/1.0"},
            "version": "pzt-human-ratings/4.0.0",
        }
        new_protocol = copy.deepcopy(old_protocol)
        new_protocol.update(question=EXAMPLE_QUESTION_FR, task=EXAMPLE_TASK, version=PROTOCOL_VERSION)
        pairs = [{"source_id": "source-1", "target_id": "target-1", "bucket": "strong"}]
        for base in (self.previous, self.current):
            write_json(base / "workbench" / "experience.json", {"journey": "example-v4", "settings": {"question": PREVIOUS_QUESTION, "seed": "fixed"}})
            write_json(base / "workbench" / "versions.json", {"active": "v6-review", "versions": [{"id": "v6", "kind": "research"}, {"id": "v6-review", "kind": "qa"}]})
            for version in ("v6", "v6-review"):
                version_pool = base / "workbench" / "versions" / version / "pool"
                write_json(version_pool / "manifest.json", {"id": version})
                write_json(version_pool / "protocol.json", old_protocol)
                write_json(version_pool / "experience.json", {"journey": "example-v4", "pairs": pairs})
        current_draft = read_json(self.current / "workbench" / "experience.json")
        current_draft["settings"]["question"] = EXAMPLE_QUESTION_FR
        write_json(self.current / "workbench" / "experience.json", current_draft)
        current_catalog = read_json(self.current / "workbench" / "versions.json")
        current_catalog["versions"].extend([{"id": "v7", "kind": "research"}, {"id": "v7-review", "kind": "qa"}])
        current_catalog["active"] = "v7-review"
        write_json(self.current / "workbench" / "versions.json", current_catalog)
        for version in ("v7", "v7-review"):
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

    def test_allows_only_the_versioned_presentation_contract(self):
        result = verify(self.previous, self.current)
        self.assertTrue(result["technical_source_target_pairs_identical"])
        self.assertEqual(result["presentation_roles"], {"A": "target", "B": "source"})
        self.assertEqual(result["research_open"], 0)

    def test_rejects_a_changed_technical_pair(self):
        path = self.current / "workbench" / "versions" / "v7-review" / "pool" / "experience.json"
        changed = read_json(path)
        changed["pairs"][0]["source_id"] = "different-source"
        write_json(path, changed)
        with self.assertRaisesRegex(ValueError, "Technical source and target pairs changed"):
            verify(self.previous, self.current)


def read_json(path):
    return json.loads(path.read_text())


if __name__ == "__main__":
    unittest.main()
