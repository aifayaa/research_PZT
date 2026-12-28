"""Prepare the source-first research campaign in a disposable, offline data copy."""
import argparse
import json
import re
import secrets
import sqlite3
from pathlib import Path

from deploy.chart.research_readiness import inspect
from pzt_experiment.cloud import load_config
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.configuration import Draft, SOURCE_FIRST_QUESTION, freeze, preview
from pzt_experiment.io import digest, file_hash, instrument_hash, read_json
from pzt_experiment.server import create_app, load_pool
from pzt_experiment.shared_access import SharedAccess
from pzt_experiment.workbench import atomic_json

REASON = "Source-first explanatory example with fixed recipe positions"


def compare(old_pool, new_pool):
    old_protocol, new_protocol = [read_json(p / "protocol.json") for p in (old_pool, new_pool)]
    old_pairs, new_pairs = [{r["pair_id"]: r for r in read_json(p / "stimuli.json")} for p in (old_pool, new_pool)]
    old_scores, new_scores = [{r["pair_id"]: r for r in read_json(p / "evidence.private.json")} for p in (old_pool, new_pool)]
    rows = []
    for old_list, new_list in zip(old_protocol["lists"], new_protocol["lists"], strict=True):
        for old_id, new_id in zip(old_list, new_list, strict=True):
            old, new = old_pairs[old_id], new_pairs[new_id]
            if old["target"] != new["source"] or old["source"] != new["target"]:
                raise ValueError("Displayed recipes or list assignments changed")
            before, after = old_scores[old_id], new_scores[new_id]
            if before["bucket"] != after["bucket"]:
                raise ValueError("Original sampling stratum changed")
            rows.append(dict(old_pair_id=old_id, new_pair_id=new_id, sampling_stratum=before["bucket"],
                             old_ratio=before["structural_switch_ratio"], new_ratio=after["structural_switch_ratio"]))
    for label in ("old", "new"):
        scores = sorted(r[label+"_ratio"] for r in rows)
        for row in rows:
            row[label+"_rank"] = 1 + scores.index(row[label+"_ratio"])
    return rows


def prepare(root, config, source, expected_protocol, expected_instrument, governance):
    workspace = root / "workbench"
    catalog = read_json(workspace / "versions.json")
    if not re.fullmatch(r"[a-zA-Z0-9-]+", source) or catalog["active"] != source:
        raise ValueError("Unexpected active study")
    folder = workspace / "versions" / source
    pool = folder / "pool"
    manifest = read_json(pool / "manifest.json")
    protocol = read_json(pool / "protocol.json")
    if (manifest["instrument_sha256"] != expected_instrument or manifest["protocol_hash"] != expected_protocol
            or digest(protocol) != expected_protocol or protocol["task"]["version"] != "explanatory-example-fr/2.1"
            or protocol["task"]["presentation_roles"] != {"A":"target", "B":"source"}):
        raise ValueError("Unexpected historical instrument or protocol")
    for name, checksum in manifest["artifacts"].items():
        if file_hash(pool / name) != checksum:
            raise ValueError("Historical artifact mismatch: " + name)
    draft = read_json(pool / "experience.json")
    if Draft.model_validate(read_json(workspace / "experience.json")) != Draft.model_validate(draft):
        raise ValueError("Resolve unpublished draft changes before cutover")
    draft.update(source_first=True)
    draft["settings"]["question"] = SOURCE_FIRST_QUESTION
    store = CloudStore(root, config["secret"])
    access = SharedAccess(store, config)
    study = store.study(source)
    with store.db() as db:
        campaigns = db.execute("SELECT * FROM shared_campaigns WHERE enabled=1 AND public_entry=1").fetchall()
        if (len(campaigns) != 1 or campaigns[0]["study"] != source or study["kind"] != "research"
                or study["state"] != "open" or campaigns[0]["capacity"]):
            raise ValueError("Expected the open research campaign with unlimited capacity")
        old_campaign = campaigns[0]
        if old_campaign["expires"] <= store.now():
            raise ValueError("The historical campaign has expired")
    opening_path = root / "research-opening.json"
    previous_opening = read_json(opening_path)
    if previous_opening["target"] != source or previous_opening["public_campaign"] != old_campaign["id"]:
        raise ValueError("The live research release receipt does not match the source campaign")
    readiness = inspect(config, draft, governance, study["closes_at"])
    if not readiness["ready"]:
        raise ValueError(str(readiness["blockers"]))
    target = "source-first-" + secrets.token_hex(8)
    target_folder = workspace / "versions" / target
    new_pool = target_folder / "pool"
    new = freeze(draft, Path(config["baseline"]), Path(config["verification"]), new_pool, reason=REASON, parent=source)
    comparison = compare(pool, new_pool)
    # Bind the original study to the compatible runtime on the offline copy only.
    # Preserve its original manifest and every response; the protocol never changes.
    updated = dict(manifest, instrument_sha256=instrument_hash())
    with sqlite3.connect((folder / "responses.sqlite3").resolve().as_uri() + "?mode=rw", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Historical database integrity failure")
        metadata = dict(db.execute("SELECT key,value FROM metadata"))
        if metadata["protocol_hash"] != expected_protocol or metadata["pool_manifest_hash"] != digest(manifest):
            raise ValueError("Unexpected historical database binding")
        counts = {t: db.execute("SELECT count(*) FROM "+t).fetchone()[0] for t in ("sessions","responses")}
        db.execute("UPDATE metadata SET value=? WHERE key='pool_manifest_hash'", (digest(updated),))
    atomic_json(pool / "manifest.json", updated)
    load_pool(pool)
    store.register_study(target, "research")
    store.set_study_state("deployment-operator", target, "open", study["closes_at"], governance)
    create_app(new_pool, target_folder / "responses.sqlite3", config["secret"], baseline=Path(config["baseline"]),
               mode="experiment", governance=dict(governance, retention_days=1096), cloud=store)
    access.close("deployment-operator", old_campaign["id"])
    store.set_study_state("deployment-operator", source, "closed")
    campaign = access.create("deployment-operator", dict(study=target, days=None, capacity=None, public_entry=True), False)
    with store.db() as db:
        db.execute("UPDATE shared_campaigns SET expires=? WHERE id=?", (old_campaign["expires"], campaign["id"]))
        db.executemany("INSERT INTO direction_cohorts VALUES(?,?,?)",
                       [(source,old_campaign["id"],None), (target,campaign["id"],source)])
    catalog["active"] = target
    catalog["versions"].append(dict(id=target, kind="research", title=draft["settings"]["title"], reason=REASON,
                                    protocol_hash=new["protocol_hash"], **preview(draft)))
    atomic_json(workspace / "experience.json", draft)
    atomic_json(workspace / "versions.json", catalog)
    receipt = dict(source=source, target=target, original_campaign=old_campaign["id"], campaign=campaign["id"],
                   previous_manifest=manifest, source_counts=counts, protocol_hash=new["protocol_hash"], comparison=comparison)
    receipt["previous_opening"] = previous_opening
    atomic_json(target_folder / "source-first-receipt.json", receipt)
    atomic_json(opening_path, dict(source=source, target=target, protocol_hash=new["protocol_hash"],
                                  research_sessions=0, research_responses=0, public_campaign=campaign["id"],
                                  closes_at=study["closes_at"], retention_years=governance["retention_years"],
                                  qa_data_imported=False, readiness=readiness))
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--offline-copy", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--expected-protocol", required=True)
    parser.add_argument("--expected-instrument", required=True)
    parser.add_argument("--governance", type=Path, required=True)
    args = parser.parse_args()
    config = load_config(args.config)
    root = args.offline_copy.resolve()
    live = Path(config["data"]).resolve()
    if root == live or live in root.parents or root in live.parents or not (root/"identity.sqlite3").is_file():
        parser.error("Provide a separate quiescent copy of the complete data directory")
    result = prepare(root, dict(config,data=str(root)), args.source, args.expected_protocol, args.expected_instrument, read_json(args.governance))
    print(json.dumps({k:result[k] for k in ("source","target","campaign","protocol_hash","source_counts")}))


if __name__ == "__main__":
    main()
