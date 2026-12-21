"""Exploratory participant-level covariates, never a post-hoc expertise score."""
import csv
import shutil
import subprocess
import hashlib
from pathlib import Path

from .questionnaire import FAMILIARITY, merge_profile
from .io import read_json, canonical


PREDICTORS = ("occupation", "professional", "professional_years", "regular_years", "home_preparations", "professional_days", "training", "self_skill")


def profile_rows(data, rows, accepted):
    questionnaire = data["protocol"].get("questionnaire")
    if not questionnaire:
        raise ValueError("Export questionnaire sans instrument déclaré")
    profiles = {}
    if hashlib.sha256(canonical(data["stimuli"])+b"\n").hexdigest() != data["manifest"]["artifacts"]["stimuli.json"]:
        raise ValueError("Stimuli non conformes au lot figé")
    pairs = {p["pair_id"]: p for p in data["stimuli"]}
    all_sessions = {s["participant_id"]: s for s in data["sessions"]}
    for p in data["questionnaires"]:
        pid = p["participant_id"]
        if pid in profiles or pid not in all_sessions or p["version"] != questionnaire["version"]:
            raise ValueError("Profil dupliqué, orphelin ou version incohérente")
        merge_profile({}, p["answers"], bool(p["profile_complete"]))
        if any(v not in FAMILIARITY for v in p["familiarity"].values()):
            raise ValueError("Code de familiarité inconnu")
        assigned = data["protocol"]["lists"][all_sessions[pid]["list_index"]]
        allowed = {pairs[pair][role]["recipe_id"] for pair in assigned for role in ("source", "target")}
        if set(p["familiarity"]) - allowed:
            raise ValueError("Familiarité hors des recettes affectées")
        profiles[pid] = p
    evidence = {e["pair_id"]: e for e in data["evidence"]}
    result = []
    for row in rows:
        pid = row["participant_id"]
        if pid not in accepted:
            raise ValueError("Un participant exclu ne peut pas entrer dans l’analyse du profil")
        p = profiles.get(pid, {})
        values = {k: row[k] for k in ("participant_id", "pair_id", "rating")}
        values["distance"] = evidence[row["pair_id"]]["structural_switch_ratio"]
        for key in PREDICTORS:
            answer = p.get("answers", {}).get(key, {})
            values[key] = answer.get("value", "") if answer.get("status") == "answered" else ""
        # Identities come from hash-verified frozen stimuli, never from titles.
        for role in ("source", "target"):
            identity = pairs[row["pair_id"]][role]["recipe_id"]
            answer = p.get("familiarity", {}).get(identity, "")
            values["familiarity_"+role] = answer if answer not in ("unknown", "declined") else ""
        result.append(values)
    return result


def profile_analysis(data, rows, accepted, output):
    values = profile_rows(data, rows, accepted)
    path = output / "culinary-profile-input.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["participant_id", "pair_id", "rating", "distance", *PREDICTORS, "familiarity_source", "familiarity_target"])
        writer.writeheader()
        writer.writerows(values)
    report = dict(status="INSUFFICIENT_HUMAN_DATA", input=path.name, participants=len(accepted), exploratory=True, missing_policy="Per-model complete cases; profile missingness never excludes primary ratings", non_claims=["No causal effects", "No validated expertise score", "No automatic variable selection", "Shared recipes can induce additional dependence"])
    if not values:
        return report
    executable = shutil.which("Rscript")
    if not executable:
        return dict(report, status="BLOCKED_MISSING_R")
    destination = output / "culinary-profile-models.csv"
    try:
        result = subprocess.run([executable, str(Path(__file__).with_suffix('.R')), str(path), str(destination)], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return dict(report, status="FAILED_TIMEOUT")
    (output / "culinary-profile-runtime.txt").write_text(result.stdout+result.stderr, encoding="utf-8")
    if result.returncode:
        return dict(report, status="FAILED_OR_NONCONVERGED", runtime_log="culinary-profile-runtime.txt")
    with destination.open(encoding="utf-8") as handle:
        models = list(csv.DictReader(handle))
    return dict(report, status="EXPLORATORY_MODELS_EVALUATED", models=models)
