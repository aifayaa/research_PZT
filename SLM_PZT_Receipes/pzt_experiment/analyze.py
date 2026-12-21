"""Analyze real completed sessions; debug sessions can never enter inference."""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy.stats import spearmanr

from .io import digest, file_hash, read_json, write_json
from .schema import ExperimentProtocol, TrialResponse
from .server import schedule


def correlation(x, y):
    if len(x) < 3 or len(set(x)) < 2 or len(set(y)) < 2:
        return None
    return float(spearmanr(x, y).statistic)


def primary(rows, evidence, sessions, *, iterations=2000, seed=271828):
    """Pigeonhole bootstrap: independent participant and pair multiplicities.

    Participants resampled within assigned list; pair clusters resampled across
    the frozen pool. Recompute each pair mean for every draw. No IID-trial p-value.
    """
    participants = sorted({r["participant_id"] for r in rows})
    pairs = sorted({r["pair_id"] for r in rows})
    pi, qi = {p: i for i, p in enumerate(participants)}, {
        p: i for i, p in enumerate(pairs)
    }
    ratings = np.full((len(participants), len(pairs)), np.nan)
    for row in rows:
        ratings[pi[row["participant_id"]], qi[row["pair_id"]]] = row["rating"]
    costs = np.array([evidence[p]["structural_switch_ratio"] for p in pairs])
    means = np.nanmean(ratings, axis=0)
    medians = np.nanmedian(ratings, axis=0)
    groups = [
        [pi[p] for p in participants if sessions[p]["list_index"] == i]
        for i in range(max(s["list_index"] for s in sessions.values()) + 1)
    ]
    rng, draws = np.random.default_rng(seed), []
    for _ in range(iterations):
        indices = np.concatenate(
            [rng.choice(group, len(group), replace=True) for group in groups if group]
        )
        weighted = ratings[indices]
        counts = np.sum(~np.isnan(weighted), axis=0)
        values = np.divide(
            np.nansum(weighted, axis=0),
            counts,
            out=np.full(len(pairs), np.nan),
            where=counts > 0,
        )
        pair_draw = rng.integers(0, len(pairs), len(pairs))
        available = pair_draw[np.isfinite(values[pair_draw])]
        rho = correlation(costs[available], values[available])
        if rho is not None:
            draws.append(rho)
    interval = (
        [float(v) for v in np.quantile(draws, [0.025, 0.975])]
        if len(draws) >= 0.95 * iterations
        else None
    )
    return {
        "spearman_rho": correlation(costs, means),
        "median_sensitivity_rho": correlation(costs, medians),
        "expected_direction": "negative",
        "cluster_bootstrap_95_interval": interval,
        "bootstrap_method": "crossed pair and participant pigeonhole, participants stratified by list",
        "bootstrap_iterations": iterations,
        "valid_bootstrap_draws": len(draws),
        "seed": seed,
        "participants": len(participants),
        "pairs": len(pairs),
        "pair_summary": [
            {
                "pair_id": p,
                "cost": float(costs[i]),
                "mean_rating": float(means[i]),
                "median_rating": float(medians[i]),
                "n": int(np.isfinite(ratings[:, i]).sum()),
            }
            for i, p in enumerate(pairs)
        ],
    }


def run_ordinal(rows, evidence, output):
    path = output / "ordinal-input.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["participant_id", "pair_id", "rating", "bucket"]
        )
        writer.writeheader()
        writer.writerows(
            {k: r[k] for k in ("participant_id", "pair_id", "rating")}
            | {"bucket": evidence[r["pair_id"]]["bucket"]}
            for r in rows
        )
    executable = shutil.which("Rscript")
    if not executable:
        return {
            "status": "BLOCKED_MISSING_R",
            "required": "R with package ordinal; see requirements-analysis.R",
            "input": path.name,
        }
    script = Path(__file__).with_name("ordinal_analysis.R")
    try:
        result = subprocess.run(
            [executable, str(script), str(path), str(output / "ordinal-contrasts.csv")],
            capture_output=True,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return {"status": "FAILED_TIMEOUT", "timeout_seconds": 300, "input": path.name}
    (output / "ordinal-runtime.txt").write_text(
        result.stdout + result.stderr, encoding="utf-8"
    )
    if result.returncode:
        return {
            "status": "FAILED_OR_NONCONVERGED",
            "runtime_log": "ordinal-runtime.txt",
        }
    with (output / "ordinal-contrasts.csv").open() as handle:
        contrasts = list(csv.DictReader(handle))
    return {
        "status": "FIT_COMPLETED",
        "method": "ordinal::clmm cumulative logit; crossed participant and pair random intercepts; Laplace approximation",
        "contrasts": contrasts,
        "multiplicity": "two prespecified one-sided contrasts, Holm adjusted",
    }


def analyze(source: Path, output: Path, iterations=2000):
    if output.exists():
        raise ValueError(
            "Analysis output already exists; never overwrite a previous analysis"
        )
    if iterations < 100:
        raise ValueError("At least 100 bootstrap iterations required; default 2000")
    data = read_json(source)
    if data.get("protocol", {}).get("journey") == "example-v4":
        raise ValueError("Le jugement d’exemple explicatif v4 nécessite un plan d’analyse distinct ; ne pas appliquer l’analyse de facilité d’adaptation v3.")
    if data.get("schema") not in ("pzt-export/1.0", "pzt-export/2.0"):
        raise ValueError("Unsupported export schema")
    protocol = ExperimentProtocol.model_validate(data["protocol"]).model_dump(
        exclude_unset=True
    )
    if digest(protocol) != data["manifest"]["protocol_hash"]:
        raise ValueError("Export protocol hash mismatch")
    evidence = {p["pair_id"]: p for p in data["evidence"]}
    assigned = {p for row in protocol["lists"] for p in row}
    if set(evidence) != assigned or len(evidence) != protocol["pairs_per_bucket"] * 3:
        raise ValueError("Missing or duplicate pair evidence")
    file_content_digest(
        data["manifest"]["artifacts"]["evidence.private.json"], data["evidence"]
    )
    sessions = {p["participant_id"]: p for p in data["sessions"]}
    if len(sessions) != len(data["sessions"]):
        raise ValueError("Duplicate participant IDs")
    per_session, seen = defaultdict(list), set()
    for row in data["responses"]:
        TrialResponse.model_validate(
            {k: row[k] for k in ("trial_id", "rating", "confidence", "comment")}
        )
        key = row["participant_id"], row["trial_id"]
        if (
            key in seen
            or row["participant_id"] not in sessions
            or row["pair_id"] not in evidence
        ):
            raise ValueError("Duplicate or orphan response")
        if (
            row["trial_id"] != row["phase"] + ":" + row["pair_id"]
            or row["submitted_at"] < row["opened_at"]
        ):
            raise ValueError("Invalid trial identity/timestamp")
        seen.add(key)
        per_session[row["participant_id"]].append(row)
    exclusions, accepted = Counter(), {}
    for pid, session in sessions.items():
        if session["mode"] != "experiment":
            exclusions["debug_or_nonexperiment"] += 1
            continue
        if (
            session["protocol_hash"] != digest(protocol)
            or session["consent_version"] != protocol["consent_version"]
        ):
            raise ValueError("Session protocol/consent version mismatch")
        if not all(
            session["profile"].get(k) is True
            for k in (
                "consent",
                "adult",
                (
                    "french"
                    if protocol.get("recipe_language", "en") == "fr"
                    else "english"
                ),
            )
        ):
            raise ValueError("Missing explicit consent/eligibility")
        expected = schedule(protocol, session["list_index"], session["seed"])
        if not {r["trial_id"] for r in per_session[pid]}.issubset(
            {t["trial_id"] for t in expected}
        ):
            raise ValueError("Response outside assigned participant schedule")
        if {t["trial_id"] for t in expected} != {
            r["trial_id"] for r in per_session[pid]
        }:
            exclusions["incomplete_session"] += 1
            continue
        ordered = sorted(per_session[pid], key=lambda r: r["submitted_at"])
        if [r["trial_id"] for r in ordered] != [r["trial_id"] for r in expected]:
            raise ValueError("Trial sequence violation")
        if any(
            r["submitted_at"] - r["opened_at"]
            < protocol["delays_seconds"][r["phase"]] - 0.001
            for r in ordered
        ):
            raise ValueError("Minimum viewing time violated")
        accepted[pid] = session
    rows = [r for pid in accepted for r in per_session[pid]]
    full = [r for r in rows if r["phase"] == "full"]
    list_counts = [
        sum(p["list_index"] == i for p in accepted.values())
        for i in range(len(protocol["lists"]))
    ]
    output.mkdir(parents=True)
    report = {
        "schema": "pzt-analysis/1.0",
        "export_sha256": file_hash(source),
        "protocol_hash": digest(protocol),
        "included_complete_experiment_participants": len(accepted),
        "exclusions": dict(exclusions),
        "list_counts": list_counts,
        "analysis_plan": protocol.get("analysis_plan", "prespecified-v1"),
        "target_participants": len(protocol["lists"])
        * protocol.get("target_per_list", 6),
        "minimum_confirmatory_participants": (
            len(protocol["lists"]) * protocol.get("minimum_per_list", 4)
            if protocol.get("analysis_plan", "prespecified-v1") == "prespecified-v1"
            else None
        ),
        "minimum_analysis_participants": len(protocol["lists"])
        * protocol.get("minimum_per_list", 4),
        "non_claims": [
            "Ratings test perceived adaptation, not actual successful cooking",
            "Sequential phases confound information with repeated exposure",
            "No extrapolation to the unsampled full corpus",
            "No trial-level IID significance test",
        ],
    }
    if data.get("schema") == "pzt-export/2.0":
        from .profile_analysis import profile_analysis
        report["culinary_profile_exploratory"] = profile_analysis(data, full, accepted, output)
    if min(list_counts) < protocol.get("minimum_per_list", 4):
        report["status"] = "INSUFFICIENT_HUMAN_DATA"
        report["reason"] = (
            f"Au moins {protocol.get('minimum_per_list', 4)} sessions complètes par liste sont nécessaires. Les sessions de test sont toujours exclues."
        )
    elif "full" not in protocol["phases"]:
        report["status"] = "EXPLORATORY_NO_FULL_PHASE"
        report["reason"] = (
            "Pas de phase recettes complètes : aucune analyse principale v1 ne peut être calculée."
        )
    else:
        report["primary"] = primary(full, evidence, accepted, iterations=iterations)
        report["ordinal_bucket_test"] = run_ordinal(full, evidence, output)
        report["secondary_exploratory_phases"] = {
            phase: primary(
                [r for r in rows if r["phase"] == phase],
                evidence,
                accepted,
                iterations=iterations,
            )
            for phase in protocol["phases"]
            if phase != "full"
        }
        interval = report["primary"]["cluster_bootstrap_95_interval"]
        report["primary_direction_supported"] = interval is not None and interval[1] < 0
        report["status"] = (
            "ANALYZED"
            if report["ordinal_bucket_test"]["status"] == "FIT_COMPLETED"
            else "PARTIAL_ANALYSIS_ORDINAL_BLOCKED"
        )
        if protocol.get("analysis_plan") == "exploratory-configurable":
            report["status"] = "EXPLORATORY_" + report["status"]
            report["non_claims"].append(
                "Configuration personnalisée : ne confirme pas le protocole v1 préspécifié."
            )
    write_json(output / "analysis.json", report)
    (output / "analysis.md").write_text(
        "# PZT human-rating analysis\n\nStatus: `"
        + report["status"]
        + "`\n\n"
        + "Included complete experiment participants: "
        + str(len(accepted))
        + ".\n\n"
        + report.get(
            "reason",
            "See analysis.json for effect sizes, cluster intervals, exclusions and ordinal model diagnostics.",
        )
        + "\n\nNo culinary transfer has been validated by this report alone.\n",
        encoding="utf-8",
    )
    return report


def file_content_digest(expected, evidence):
    # Artifact files are canonical JSON followed by exactly one newline.
    import hashlib
    from .io import canonical

    if hashlib.sha256(canonical(evidence) + b"\n").hexdigest() != expected:
        raise ValueError("Evidence artifact does not match frozen manifest")
    return digest(evidence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bootstrap", type=int, default=2000)
    args = parser.parse_args()
    print(json.dumps(analyze(args.input, args.output, args.bootstrap), indent=2))


if __name__ == "__main__":
    main()
