"""Verify the bounded v6 to v7 presentation-contract migration."""
import argparse
import copy
import json
from pathlib import Path
import sqlite3

from pzt_experiment.configuration import EXAMPLE_QUESTION_FR, EXAMPLE_TASK


PREVIOUS_QUESTION = "La recette A serait-elle un bon exemple pour expliquer à quelqu’un comment réaliser la recette B ?"
PROTOCOL_VERSION = "pzt-human-ratings/4.1.0"


def read_json(path):
    return json.loads(path.read_text())


def pool(root, version_id):
    return root / "workbench" / "versions" / version_id / "pool"


def latest(versions, kind):
    matches = [version for version in versions if version.get("kind") == kind]
    if not matches:
        raise ValueError(f"No previous {kind} version to compare")
    return matches[-1]


def verify_protocol(previous_pool, current_pool):
    before = read_json(previous_pool / "protocol.json")
    after = read_json(current_pool / "protocol.json")
    if before.get("question") != PREVIOUS_QUESTION:
        raise ValueError("Previous participant question is not the expected v6 contract")
    expected = copy.deepcopy(before)
    expected["question"] = EXAMPLE_QUESTION_FR
    expected["task"] = EXAMPLE_TASK
    expected["version"] = PROTOCOL_VERSION
    if after != expected:
        raise ValueError("New protocol differs beyond the approved presentation contract")

    before_experience = read_json(previous_pool / "experience.json")
    after_experience = read_json(current_pool / "experience.json")
    if before_experience.get("pairs") != after_experience.get("pairs"):
        raise ValueError("Technical source and target pairs changed")
    if before_experience.get("journey") != after_experience.get("journey"):
        raise ValueError("Participant journey changed")


def verify(previous, current):
    manifests = list((previous / "workbench" / "versions").glob("*/pool/manifest.json"))
    if not manifests:
        raise ValueError("No original scientific manifests to compare")
    for old in manifests:
        if old.read_bytes() != (current / old.relative_to(previous)).read_bytes():
            raise ValueError("An original scientific manifest changed")

    before_draft = read_json(previous / "workbench" / "experience.json")
    after_draft = read_json(current / "workbench" / "experience.json")
    if before_draft.get("settings", {}).get("question") != PREVIOUS_QUESTION:
        raise ValueError("Previous scientific draft is not the expected v6 contract")
    expected_draft = copy.deepcopy(before_draft)
    expected_draft["settings"]["question"] = EXAMPLE_QUESTION_FR
    if after_draft != expected_draft:
        raise ValueError("Scientific draft changed beyond the approved question wording")

    before_catalog = read_json(previous / "workbench" / "versions.json")
    after_catalog = read_json(current / "workbench" / "versions.json")
    old_versions = before_catalog["versions"]
    old_ids = {version["id"] for version in old_versions}
    additions = [version for version in after_catalog["versions"] if version["id"] not in old_ids]
    if len(additions) != 2:
        raise ValueError("Presentation migration must create exactly one research and one QA version")
    new_research = latest(additions, "research")
    new_review = latest(additions, "qa")
    if after_catalog.get("active") != new_review["id"]:
        raise ValueError("New QA version is not active")
    old_research = latest(old_versions, "research")
    old_review = latest(old_versions, "qa")
    verify_protocol(pool(previous, old_research["id"]), pool(current, new_research["id"]))
    verify_protocol(pool(previous, old_review["id"]), pool(current, new_review["id"]))

    compared = 0
    for original in previous.rglob("*"):
        if original.suffix not in (".sqlite3", ".sqlite", ".db") or original.name == "identity.sqlite3":
            continue
        restored = current / original.relative_to(previous)
        with sqlite3.connect(original.resolve().as_uri() + "?mode=ro", uri=True) as before, sqlite3.connect(restored.resolve().as_uri() + "?mode=ro", uri=True) as after:
            if list(before.iterdump()) != list(after.iterdump()):
                raise ValueError("An archived participant database changed")
        compared += 1
    with sqlite3.connect((current / "identity.sqlite3").resolve().as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("SELECT count(*) FROM studies WHERE kind='research' AND state='open'").fetchone()[0]:
            raise ValueError("Research collection unexpectedly open")
    return {
        "original_manifests_byte_identical": len(manifests),
        "archived_participant_databases_logically_identical": compared,
        "scientific_draft_expected_question_change_only": True,
        "technical_source_target_pairs_identical": True,
        "new_protocol_version": PROTOCOL_VERSION,
        "presentation_roles": EXAMPLE_TASK["presentation_roles"],
        "research_open": 0,
        "non_claim": "Does not prove governance, live login, sending or human acceptance",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.previous, args.current)))
