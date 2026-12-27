"""Summarize one frozen explanatory-example study export, by phase and direction."""
import argparse
from collections import Counter
import json
from pathlib import Path

from .analyze import file_content_digest
from .io import digest, read_json


def summarize(data):
    protocol, manifest = data["protocol"], data["manifest"]
    if protocol.get("journey") != "example-v4" or digest(protocol) != manifest["protocol_hash"]:
        raise ValueError("Expected one verified explanatory-example protocol")
    for field, asset in (("stimuli","stimuli.json"), ("evidence","evidence.private.json")):
        file_content_digest(manifest["artifacts"][asset], data[field])
    roles = protocol["task"]["presentation_roles"]
    if set(roles) != {"A","B"} or set(roles.values()) != {"source","target"}:
        raise ValueError("Invalid presentation roles")
    direction = "A_to_B" if roles["A"] == "source" else "B_to_A"
    pairs = {p["pair_id"]:p for p in data["stimuli"]}
    sessions = {s["participant_id"]:s for s in data["sessions"]}
    if len(sessions) != len(data["sessions"]) or any(s["protocol_hash"] != manifest["protocol_hash"] for s in sessions.values()):
        raise ValueError("Duplicate participant or mixed protocol")
    cohort = data.get("cohort", {})
    if cohort.get("direction",direction) != direction or cohort.get("question",protocol["question"]) != protocol["question"]:
        raise ValueError("Cohort does not match frozen protocol")
    counts = {phase:Counter() for phase in protocol["phases"]}
    seen = set()
    for row in data["responses"]:
        phase, pair_id, pid = row["phase"], row["pair_id"], row["participant_id"]
        key = (pid, phase, pair_id)
        session = sessions[pid]
        if (key in seen or phase not in counts or pair_id not in protocol["lists"][session["list_index"]]
                or row["trial_id"] != phase+":"+pair_id or type(row["rating"]) is not int
                or not protocol["rating_min"] <= row["rating"] <= protocol["rating_max"]):
            raise ValueError("Invalid or duplicate rating")
        seen.add(key)
        expected = dict(cohort, direction=direction)
        for pos, role in roles.items():
            rid = pairs[pair_id][role]["recipe_id"]
            expected["recipe_"+pos.lower()+"_id"] = rid
            expected[role+"_recipe_id"] = rid
        if any(row.get(k,v) != v for k,v in expected.items()):
            raise ValueError("Rating belongs to a different study or recipe direction")
        if session["mode"] == "experiment":
            counts[phase][row["rating"]] += 1
    return dict(protocol_hash=manifest["protocol_hash"], direction=direction, question=protocol["question"],
                study_id=cohort.get("study_id"), campaign_id=cohort.get("campaign_id"),
                population="All recorded research ratings, including incomplete sessions",
                research_sessions=sum(s["mode"]=="experiment" for s in sessions.values()),
                phases={p:dict(ratings=sum(c.values()),distribution={str(n):c[n] for n in range(protocol["rating_min"], protocol["rating_max"]+1)})
                        for p,c in counts.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    print(json.dumps(summarize(read_json(parser.parse_args().export)), ensure_ascii=False, indent=2))
