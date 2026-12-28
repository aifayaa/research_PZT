from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import random
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, StrictBool, StrictInt

from pzt_detailed.alignment import generate_detailed_script
from pzt_detailed.rendering import render_chef_formulation
from pzt_detailed.replay import apply_detailed_script
from pzt_detailed.schema import DetailedRecipe

from .io import canonical, digest, file_hash, instrument_hash, read_json, read_lines
from .collection_policy import retention_notice, complete_participation
from .questionnaire import Questionnaire, merge_profile, public_questionnaire, FAMILIARITY, FIELDS, active_fields
from .schema import (
    ExperimentProtocol,
    PairModelEvidence,
    PairStimulus,
    Record,
    TrialResponse,
)


class Enrollment(Record):
    consent: StrictBool
    adult: StrictBool
    english: StrictBool = False
    french: StrictBool = False
    cooking_experience: Optional[StrictInt] = Field(default=None, ge=1, le=5)


class ProfileSave(Record):
    answers: dict = Field(default_factory=dict)
    complete: StrictBool = False


class FamiliaritySave(Record):
    recipe_id: str
    answer: str


class Recovery(Record):
    recovery_code: str = Field(min_length=32, max_length=128)


def schedule(protocol, list_index, seed):
    trial_order = protocol.get("trial_order", "phase-major/1.0")
    if trial_order == "pair-major/1.0":
        pairs = list(protocol["lists"][list_index])
        random.Random(seed + ":pairs").shuffle(pairs)
        return [
            {"trial_id": f"{phase}:{pair_id}", "phase": phase, "pair_id": pair_id}
            for pair_id in pairs
            for phase in protocol["phases"]
        ]
    if trial_order != "phase-major/1.0":
        raise ValueError("Unknown trial order")
    trials = []
    for phase in protocol["phases"]:
        pairs = list(protocol["lists"][list_index])
        random.Random(seed + ":" + phase).shuffle(pairs)
        trials.extend(
            {"trial_id": f"{phase}:{pair_id}", "phase": phase, "pair_id": pair_id}
            for pair_id in pairs
        )
    return trials


def load_pool(path):
    manifest = read_json(path / "manifest.json")
    if (
        manifest.get("instrument_sha256")
        and manifest["instrument_sha256"] != instrument_hash()
    ):
        raise ValueError(
            "Instrument code changed since pool freeze; create an amended pool and database"
        )
    for name in manifest["artifacts"]:
        if file_hash(path / name) != manifest["artifacts"][name]:
            raise ValueError("Frozen pool hash mismatch: " + name)
    protocol = ExperimentProtocol.model_validate(
        read_json(path / "protocol.json")
    ).model_dump(exclude_unset=True)
    if digest(protocol) != manifest["protocol_hash"]:
        raise ValueError("Protocol hash mismatch")
    stimuli = [
        PairStimulus.model_validate(p).model_dump()
        for p in read_json(path / "stimuli.json")
    ]
    evidence = [
        PairModelEvidence.model_validate(p).model_dump()
        for p in read_json(path / "evidence.private.json")
    ]
    ids = [p["pair_id"] for p in stimuli]
    assigned = [p for row in protocol["lists"] for p in row]
    expected_pairs = protocol["pairs_per_bucket"] * 3
    if (
        not expected_pairs
        or len(ids) != expected_pairs
        or len(set(ids)) != expected_pairs
        or sorted(assigned) != sorted(ids)
    ):
        raise ValueError(
            "Le lot doit contenir des paires uniques, affectées une seule fois."
        )
    if (
        not protocol["lists"]
        or len(evidence) != expected_pairs
        or {p["pair_id"] for p in evidence} != set(ids)
    ):
        raise ValueError("Invalid evidence/list assignment")
    by_id = {p["pair_id"]: p for p in evidence}
    for row in protocol["lists"]:
        if (
            not row
            or len(row) != len(protocol["lists"][0])
            or len(row) % 3
            or any(
                sum(by_id[p]["bucket"] == bucket for p in row) != len(row) // 3
                for bucket in ("strong", "low", "random")
            )
        ):
            raise ValueError("Each list requires five pairs per bucket")
    if not protocol["phases"] or protocol["phases"] != [
        p for p in ("titles", "ingredients", "full") if p in protocol["phases"]
    ]:
        raise ValueError("Unsupported phase order")
    return manifest, protocol, {p["pair_id"]: p for p in stimuli}, by_id


def create_app(
    pool: Path,
    database: Path,
    admin_token: str,
    *,
    mode="debug",
    governance=None,
    baseline: Path | None = None,
    now=time.time,
    debug_delay=0.1,
    cloud=None,
):
    if mode not in ("debug", "experiment") or len(admin_token) < 32:
        raise ValueError(
            "Valid mode and admin token of at least 32 characters required"
        )
    if mode == "experiment":
        required = (
            "controller",
            "contact",
            "retention_days",
            "consent_text",
            "ethics_review",
            "corpus_rights_review",
        )
        if (
            not governance
            or not governance.get("approved")
            or not all(governance.get(k) for k in required)
        ):
            raise ValueError(
                "Experiment mode requires documented governance and corpus rights review"
            )
        if (
            governance["approved"] is not True
            or type(governance["retention_days"]) is not int
            or governance["retention_days"] <= 0
        ):
            raise ValueError(
                "Governance approval must be true and retention_days a positive integer"
            )
    manifest, protocol, stimuli, evidence = load_pool(pool)
    questionnaire = Questionnaire.model_validate(protocol["questionnaire"]).model_dump() if protocol.get("questionnaire") else None
    example_journey = protocol.get("journey") == "example-v4"
    if mode == "experiment" and protocol.get("recipe_language") == "fr":
        translations = read_json(pool / "experience.json")["translations"]
        used = {r["recipe_id"] for pair in stimuli.values() for r in (pair["source"], pair["target"])}
        if any(not translations.get(identity, {}).get("reviewed_by", "").strip() for identity in used):
            raise ValueError("Relecture humaine des traductions françaises manquante : collecte réelle fermée.")
    if mode == "experiment" and (
        not manifest.get("baseline_reproducible")
        or not manifest.get("instrument_sha256")
    ):
        raise ValueError(
            "Experiment mode requires a reproducible baseline and a code-bound frozen pool"
        )
    study_id = pool.parent.name
    protocol_hash = manifest["protocol_hash"]
    cookie_name = (
        "pzt_session"
        if protocol["version"] == "pzt-human-ratings/1.0.0"
        else "pzt_" + digest([protocol_hash, str(database.resolve())])[:16]
    )
    list_count = len(protocol["lists"])
    trial_total = len(protocol["lists"][0]) * len(protocol["phases"])
    database.parent.mkdir(parents=True, exist_ok=True)
    if not database.exists():
        fd = os.open(str(database), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    os.chmod(database, 0o600)

    @contextmanager
    def db():
        connection = sqlite3.connect(str(database), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    with db() as connection:
        connection.executescript(
            """
        CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(
          participant_id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
          list_index INTEGER NOT NULL, seed TEXT NOT NULL, mode TEXT NOT NULL,
          protocol_hash TEXT NOT NULL, consent_version TEXT NOT NULL, consent_at REAL NOT NULL,
          profile TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS exposures(
          participant_id TEXT NOT NULL REFERENCES sessions ON DELETE CASCADE,
          trial_id TEXT NOT NULL, opened_at REAL NOT NULL, PRIMARY KEY(participant_id, trial_id));
        CREATE TABLE IF NOT EXISTS responses(
          participant_id TEXT NOT NULL REFERENCES sessions ON DELETE CASCADE,
          trial_id TEXT NOT NULL, pair_id TEXT NOT NULL, phase TEXT NOT NULL,
          rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 6),
          confidence INTEGER NOT NULL CHECK(confidence BETWEEN 1 AND 6), comment TEXT NOT NULL,
          opened_at REAL NOT NULL, submitted_at REAL NOT NULL, response_json TEXT NOT NULL,
          PRIMARY KEY(participant_id, trial_id));
        CREATE TABLE IF NOT EXISTS questionnaires(
          participant_id TEXT PRIMARY KEY REFERENCES sessions ON DELETE CASCADE,
          version TEXT NOT NULL, answers TEXT NOT NULL DEFAULT '{}',
          profile_complete INTEGER NOT NULL DEFAULT 0, familiarity TEXT NOT NULL DEFAULT '{}',
          completed_at REAL, updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS task_acknowledgements(
          participant_id TEXT PRIMARY KEY REFERENCES sessions ON DELETE CASCADE,
          version TEXT NOT NULL, acknowledged_at REAL NOT NULL);
        """
        )
        # executescript commits any prior transaction. Reacquire the write lock
        # before checking/binding metadata, including concurrent app startups.
        connection.execute("BEGIN IMMEDIATE")
        metadata = {
            "protocol_hash": protocol_hash,
            "pool_manifest_hash": digest(manifest),
            "mode": mode,
            "governance": canonical(governance or {}).decode(),
        }
        for key, value in metadata.items():
            previous = connection.execute(
                "SELECT value FROM metadata WHERE key=?", (key,)
            ).fetchone()
            if previous and previous[0] != value:
                raise ValueError(
                    "Database is bound to different " + key + "; use a new database"
                )
            connection.execute(
                "INSERT OR IGNORE INTO metadata VALUES (?,?)", (key, value)
            )
    app = FastAPI(
        title="Atelier de recettes", docs_url=None, redoc_url=None, openapi_url=None
    )

    @app.middleware("http")
    async def privacy_headers(request: Request, call_next):
        origin = request.headers.get("origin")
        if (
            request.method not in ("GET", "HEAD", "OPTIONS")
            and origin
            and origin != request.url.scheme + "://" + request.url.netloc
        ):
            return JSONResponse(
                {"detail": "Cross-origin write refused"}, status_code=403
            )
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    def authorize(request: Request, authorization: str = Header(default="")):
        if cloud:
            return cloud.require_admin(request)
        if not secrets.compare_digest(authorization, "Bearer " + admin_token):
            raise HTTPException(401, "Clé d’administration requise.")

    def participant_token(request):
        return cloud.study_token(request, study_id) if cloud else request.cookies.get(cookie_name, "")

    def get_session(request, connection):
        token = participant_token(request)
        session = connection.execute(
            "SELECT * FROM sessions WHERE token_hash=?", (digest(token),)
        ).fetchone()
        if not session:
            raise HTTPException(401, "Commencez ou reprenez votre session.")
        return session

    def set_cookie(response, token, request):
        if cloud:
            return
        response.set_cookie(
            cookie_name,
            token,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            max_age=30 * 86400,
        )

    def current(connection, session):
        trials = schedule(protocol, session["list_index"], session["seed"])
        count = connection.execute(
            "SELECT COUNT(*) FROM responses WHERE participant_id=?",
            (session["participant_id"],),
        ).fetchone()[0]
        return trials[count] if count < len(trials) else None, count, len(trials)

    @app.get("/api/config")
    def config(request: Request):
        with db() as connection:
            session = connection.execute('SELECT * FROM sessions WHERE token_hash=?', (digest(participant_token(request)),)).fetchone()
            has_session = session is not None
            complete = False
            if session:
                _, count, total = current(connection, session)
                profile = connection.execute('SELECT * FROM questionnaires WHERE participant_id=?', (session['participant_id'],)).fetchone()
                complete = complete_participation(count, total, bool(questionnaire), dict(profile) if profile else None)
        lists = [protocol['lists'][session['list_index']]] if session else protocol['lists']
        recipe_counts = [len({stimuli[pair][role]['recipe_id'] for pair in pairs for role in ('source', 'target')}) for pairs in lists]
        workload = dict(profile_min=len(active_fields({'professional': {'value': 'never'}})),
                        profile_max=len(active_fields({'professional': {'value': 'current'}})),
                        familiarity_min=min(recipe_counts), familiarity_max=max(recipe_counts)) if questionnaire else None
        return {
            **({"account_bound": True, "technical_test": cloud.study(study_id)["kind"] == "qa", "retention_notice": retention_notice(cloud.study(study_id)["kind"], getattr(cloud,"persistent_experience",False), cloud.study(study_id)["closes_at"])} if cloud else {"version": protocol["version"], "mode": mode}),
            "has_session": has_session,
            "participation_complete": complete,
            "workload": workload,
            "title": "Session" if cloud else protocol.get("title", "Étude d’adaptation de recettes"),
            "recipe_language": protocol.get("recipe_language", "en"),
            "total_pairs": len(protocol["lists"][0]),
            "total_trials": trial_total,
            "phases": protocol["phases"],
            "trial_order": protocol.get("trial_order", "phase-major/1.0"),
            "consent_version": protocol["consent_version"],
            "question": protocol["question"],
            "has_questionnaire": bool(questionnaire),
            "journey": protocol.get("journey", "adaptation-v3"),
            "task": protocol.get("task"),
            **({} if cloud else {"protocol_hash": protocol_hash}),
            "governance": {
                k: v
                for k, v in (governance or ({"consent_text":"La participation est volontaire. Vous pouvez arrêter à tout moment."} if cloud else {})).items()
                if k in ("controller", "contact", "retention_days", "consent_text")
            },
        }

    @app.post("/api/sessions")
    def enroll(value: Enrollment, response: Response, request: Request):
        if not questionnaire and value.cooking_experience is None:
            raise HTTPException(422, "Indiquez votre expérience en cuisine.")
        if questionnaire and value.cooking_experience is not None:
            raise HTTPException(422, "Renseignez vos habitudes dans le questionnaire séparé.")
        language_ok = (
            value.french
            if protocol.get("recipe_language", "en") == "fr"
            else value.english
        )
        if not value.consent or not value.adult or not language_ok:
            raise HTTPException(
                422,
                "Le consentement, la majorité et la compréhension de la langue des recettes sont obligatoires.",
            )
        with db() as connection:
            existing = connection.execute(
                "SELECT 1 FROM sessions WHERE token_hash=?",
                (digest(participant_token(request)),),
            ).fetchone()
            if existing:
                raise HTTPException(
                    409, "Une session existe déjà : reprenez-la ou retirez-vous."
                )
            counts = dict(
                connection.execute(
                    "SELECT list_index, COUNT(*) FROM sessions GROUP BY list_index"
                ).fetchall()
            )
            list_index = min(range(list_count), key=lambda i: (counts.get(i, 0), i))
            token = participant_token(request) if cloud else secrets.token_urlsafe(32)
            participant = secrets.token_hex(8)
            seed = digest([protocol["seed"], participant])
            timestamp = now()
            connection.execute(
                "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    participant,
                    digest(token),
                    list_index,
                    seed,
                    mode,
                    protocol_hash,
                    protocol["consent_version"],
                    timestamp,
                    canonical(value.model_dump(exclude_none=True)).decode(),
                    timestamp,
                ),
            )
        set_cookie(response, token, request)
        return {"account_resume": True} if cloud else {"participant_id": participant, "recovery_code": token}

    @app.post("/api/recover")
    def recover(value: Recovery, response: Response, request: Request):
        if cloud:
            raise HTTPException(403, "Reprenez votre session depuis votre compte.")
        with db() as connection:
            if not connection.execute(
                "SELECT 1 FROM sessions WHERE token_hash=?",
                (digest(value.recovery_code),),
            ).fetchone():
                raise HTTPException(401, "Code de reprise introuvable.")
        set_cookie(response, value.recovery_code, request)
        return {"recovered": True}

    @app.get("/api/session")
    def session_status(request: Request):
        with db() as connection:
            session = get_session(request, connection)
            _, count, total = current(connection, session)
            return {
                "participant_id": session["participant_id"],
                "completed": count,
                "total": total,
                **({} if cloud else {"mode": mode}),
            }

    @app.delete("/api/session")
    def withdraw(request: Request, response: Response):
        with db() as connection:
            session = get_session(request, connection)
            connection.execute(
                "DELETE FROM sessions WHERE participant_id=?",
                (session["participant_id"],),
            )
        response.delete_cookie(cookie_name)
        return {"withdrawn": True, "responses_deleted": True}

    def journey_stage(connection, session):
        if not example_journey:
            return "ratings"
        profile = connection.execute("SELECT profile_complete FROM questionnaires WHERE participant_id=?", (session["participant_id"],)).fetchone()
        if not profile or not profile[0]:
            return "profile"
        if not connection.execute("SELECT 1 FROM task_acknowledgements WHERE participant_id=?", (session["participant_id"],)).fetchone():
            return "instructions"
        return "ratings"

    @app.get("/api/journey")
    def journey_status(request: Request):
        with db() as connection:
            session = get_session(request, connection)
            return {"stage": journey_stage(connection, session)}

    @app.post("/api/instructions/acknowledge")
    def acknowledge_instructions(request: Request):
        if not example_journey:
            raise HTTPException(404, "Cette étape n’est pas disponible.")
        with db() as connection:
            session = get_session(request, connection)
            if journey_stage(connection, session) == "profile":
                raise HTTPException(409, "Terminez d’abord les questions sur vos habitudes.")
            connection.execute("INSERT OR IGNORE INTO task_acknowledgements VALUES(?,?,?)", (session["participant_id"], protocol["task"]["version"], now()))
        return {"saved": True}

    def require_ratings_stage(connection, session):
        if journey_stage(connection, session) != "ratings":
            raise HTTPException(409, "Terminez le questionnaire et lisez la consigne avant de commencer les évaluations.")

    @app.get("/api/trial")
    def trial(request: Request):
        with db() as connection:
            session = get_session(request, connection)
            require_ratings_stage(connection, session)
            item, count, total = current(connection, session)
            if item is None:
                return {"done": True, "completed": count, "total": total, "has_questionnaire": bool(questionnaire)}
            connection.execute(
                "INSERT OR IGNORE INTO exposures VALUES (?,?,?)",
                (session["participant_id"], item["trial_id"], now()),
            )
            opened = connection.execute(
                "SELECT opened_at FROM exposures WHERE participant_id=? AND trial_id=?",
                (session["participant_id"], item["trial_id"]),
            ).fetchone()[0]
            visible = {"pair_id": item["pair_id"]}
            for role in ("source", "target"):
                recipe = stimuli[item["pair_id"]][role]
                visible[role] = {"title": recipe["title"]}
                if item["phase"] != "titles":
                    visible[role]["ingredients"] = recipe["ingredients"]
                if item["phase"] == "full":
                    visible[role]["instructions"] = recipe["instructions"]
            delay = (
                debug_delay
                if mode == "debug"
                else protocol["delays_seconds"][item["phase"]]
            )
            return {
                **item,
                "stimulus": visible,
                "completed": count,
                "total": total,
                "remaining_delay_ms": max(0, int((opened + delay - now()) * 1000)),
                "done": False,
            }

    @app.post("/api/responses")
    def save(value: TrialResponse, request: Request):
        encoded = canonical(value.model_dump()).decode()
        with db() as connection:
            session = get_session(request, connection)
            require_ratings_stage(connection, session)
            existing = connection.execute(
                "SELECT response_json FROM responses WHERE participant_id=? AND trial_id=?",
                (session["participant_id"], value.trial_id),
            ).fetchone()
            if existing:
                if existing[0] != encoded:
                    raise HTTPException(
                        409,
                        "Une réponse différente est déjà enregistrée pour cette évaluation.",
                    )
                return {"saved": True, "duplicate": True}
            item, count, total = current(connection, session)
            if not item or value.trial_id != item["trial_id"]:
                raise HTTPException(409, "Cette évaluation n’est pas celle attendue.")
            exposure = connection.execute(
                "SELECT opened_at FROM exposures WHERE participant_id=? AND trial_id=?",
                (session["participant_id"], item["trial_id"]),
            ).fetchone()
            if not exposure:
                raise HTTPException(409, "Ouvrez l’évaluation avant de répondre.")
            delay = (
                debug_delay
                if mode == "debug"
                else protocol["delays_seconds"][item["phase"]]
            )
            timestamp = now()
            if timestamp - exposure[0] < delay:
                raise HTTPException(
                    425, "Le délai minimum de lecture n’est pas écoulé."
                )
            connection.execute(
                "INSERT INTO responses VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    session["participant_id"],
                    value.trial_id,
                    item["pair_id"],
                    item["phase"],
                    value.rating,
                    value.confidence,
                    value.comment,
                    exposure[0],
                    timestamp,
                    encoded,
                ),
            )
        return {"saved": True, "duplicate": False}

    def questionnaire_row(connection, request):
        if not questionnaire:
            raise HTTPException(404, "Cette version ne comporte pas ce questionnaire.")
        session = get_session(request, connection)
        item, _, _ = current(connection, session)
        if item is not None and not example_journey:
            raise HTTPException(409, "Terminez les évaluations avant de continuer.")
        connection.execute("INSERT OR IGNORE INTO questionnaires(participant_id,version,updated_at) VALUES(?,?,?)", (session["participant_id"], questionnaire["version"], now()))
        row = dict(connection.execute("SELECT * FROM questionnaires WHERE participant_id=?", (session["participant_id"],)).fetchone())
        row["answers"], row["familiarity"] = json.loads(row["answers"]), json.loads(row["familiarity"])
        # Unique recipes in frozen list order; never expose unassigned recipes.
        recipes = {}
        if item is not None:
            return row, recipes
        # The original example questionnaire visits displayed B before A.
        # Keep that order when the explanatory roles of the recipes are reversed.
        roles = (protocol.get("task") or {}).get("presentation_roles")
        order = (roles["B"], roles["A"]) if example_journey and roles else ("source", "target")
        for pair_id in protocol["lists"][session["list_index"]]:
            for role in order:
                recipe = stimuli[pair_id][role]
                recipes.setdefault(recipe["recipe_id"], recipe)
        return row, recipes

    @app.get("/api/questionnaire")
    def get_questionnaire(request: Request):
        with db() as connection:
            row, recipes = questionnaire_row(connection, request)
            return dict(instrument=public_questionnaire(questionnaire, row["answers"]), answers=row["answers"], profile_complete=bool(row["profile_complete"]), familiarity=row["familiarity"], recipes=list(recipes.values()), done=row["completed_at"] is not None)

    @app.post("/api/questionnaire/profile")
    def save_profile(value: ProfileSave, request: Request):
        with db() as connection:
            row, _ = questionnaire_row(connection, request)
            try:
                answers = merge_profile(row["answers"], value.answers, value.complete)
            except ValueError as exc:
                raise HTTPException(422, str(exc))
            if row["profile_complete"]:
                if answers != row["answers"]:
                    raise HTTPException(409, "Ces réponses ont déjà été enregistrées.")
                return {"saved": True}
            connection.execute("UPDATE questionnaires SET answers=?,profile_complete=?,updated_at=? WHERE participant_id=?", (canonical(answers).decode(), int(value.complete), now(), row["participant_id"]))
        return {"saved": True}

    @app.post("/api/questionnaire/familiarity")
    def save_familiarity(value: FamiliaritySave, request: Request):
        with db() as connection:
            row, recipes = questionnaire_row(connection, request)
            if example_journey and not recipes:
                raise HTTPException(409, "Terminez les évaluations avant de continuer.")
            if not row["profile_complete"]:
                raise HTTPException(409, "Terminez d’abord les questions sur vos habitudes.")
            if value.recipe_id not in recipes or value.answer not in FAMILIARITY:
                raise HTTPException(422, "Recette ou réponse inconnue.")
            prior = row["familiarity"].get(value.recipe_id)
            if prior and prior != value.answer:
                raise HTTPException(409, "Cette réponse a déjà été enregistrée.")
            row["familiarity"][value.recipe_id] = value.answer
            done = set(row["familiarity"]) == set(recipes)
            connection.execute("UPDATE questionnaires SET familiarity=?,completed_at=COALESCE(completed_at,?),updated_at=? WHERE participant_id=?", (canonical(row["familiarity"]).decode(), now() if done else None, now(), row["participant_id"]))
        return {"saved": True, "done": done}

    def export_data():
        with db() as connection:
            sessions = [
                {k: row[k] for k in row.keys() if k != "token_hash"}
                for row in connection.execute(
                    "SELECT * FROM sessions ORDER BY participant_id"
                )
            ]
            responses = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM responses ORDER BY participant_id, submitted_at, trial_id"
                )
            ]
            profiles = [dict(r) for r in connection.execute("SELECT * FROM questionnaires ORDER BY participant_id")]
            acknowledgements = [dict(r) for r in connection.execute("SELECT * FROM task_acknowledgements ORDER BY participant_id")]
        for row in profiles:
            row["answers"] = json.loads(row["answers"])
            row["familiarity"] = json.loads(row["familiarity"])
        profiles_by_id = {row['participant_id']: row for row in profiles}
        counts = {row['participant_id']: 0 for row in sessions}
        for response in responses:
            counts[response['participant_id']] += 1
        for row in sessions:
            row["profile"] = json.loads(row["profile"])
            row['evaluations_recorded'] = counts[row['participant_id']]
            row['participation_complete'] = complete_participation(counts[row['participant_id']], trial_total, bool(questionnaire), profiles_by_id.get(row['participant_id']))
        cohort = {}
        if example_journey and cloud:
            with cloud.db() as identity:
                record = identity.execute("SELECT campaign FROM direction_cohorts WHERE study=?", (study_id,)).fetchone()
                if record:
                    cohort["campaign_id"] = record["campaign"]
        roles = (protocol.get("task") or {}).get("presentation_roles")
        if roles:
            cohort.update(study_id=study_id, task_version=protocol["task"]["version"],
                          question=protocol["question"], direction="A_to_B" if roles["A"] == "source" else "B_to_A")
        for row in responses:
            if roles:
                pair = stimuli[row["pair_id"]]
                familiar = profiles_by_id.get(row["participant_id"], {}).get("familiarity", {})
                row.update(cohort, recipe_a_id=pair[roles["A"]]["recipe_id"], recipe_b_id=pair[roles["B"]]["recipe_id"])
                for role in ("source", "target"):
                    recipe_id = pair[role]["recipe_id"]
                    row[role + "_recipe_id"] = recipe_id
                    row["familiarity_" + role] = familiar.get(recipe_id)
            row.pop("response_json")
            row["elapsed_ms"] = round((row["submitted_at"] - row["opened_at"]) * 1000)
        return {
            "schema": "pzt-export/2.0" if questionnaire else "pzt-export/1.0",
            "exported_at": now(),
            **({"cohort": cohort} if roles else {}),
            "privacy": {
                "classification": "pseudonymized",
                "anonymous": False,
                "notice": "Restricted research export; participant codes, timestamps and free text may permit re-identification. Not suitable for public release without a separate anonymization review.",
            },
            "manifest": manifest,
            "protocol": protocol,
            "governance": governance or {},
            "sessions": sessions,
            "responses": responses,
            **({"questionnaires": profiles, "stimuli": list(stimuli.values())} if questionnaire else {}),
            **({"task_acknowledgements": acknowledgements} if example_journey else {}),
            "evidence": list(evidence.values()),
        }

    @app.get("/api/admin/export", dependencies=[Depends(authorize)])
    def export(format: Literal["json", "csv", "participants", "familiarity"] = "json"):
        data = export_data()
        if format == "json":
            return data
        sessions = {p["participant_id"]: p for p in data["sessions"]}
        rows = []
        if format in ("participants", "familiarity"):
            profiles = {p["participant_id"]: p for p in data.get("questionnaires", [])}
            for session in data["sessions"]:
                p = profiles.get(session["participant_id"], {})
                if format == "participants":
                    row = dict(participant_id=session["participant_id"], mode=session["mode"], participation_complete=session["participation_complete"], evaluations_recorded=session["evaluations_recorded"], protocol_hash=protocol_hash, questionnaire_version=questionnaire["version"] if questionnaire else "", profile_complete=p.get("profile_complete", 0), questionnaire_completed_at=p.get("completed_at"), legacy_profile=canonical(session["profile"]).decode())
                    answers = p.get("answers", {})
                    active = active_fields(answers)
                    for key in FIELDS:
                        conditional = key in ("professional_years", "professional_days")
                        professional = answers.get("professional", {}).get("value")
                        missing = "not_applicable" if key not in active and professional in ("never", "past") else "not_asked" if conditional and key not in active else "missing"
                        row[key+"_status"] = answers.get(key, {}).get("status", missing)
                        row[key] = answers.get(key, {}).get("value")
                    rows.append(row)
                else:
                    for recipe_id, answer in p.get("familiarity", {}).items():
                        rows.append(dict(participant_id=session["participant_id"], protocol_hash=protocol_hash, questionnaire_version=p["version"], recipe_id=recipe_id, answer=answer))
            fields = (["participant_id", "mode", "participation_complete", "evaluations_recorded", "protocol_hash", "questionnaire_version", "profile_complete", "questionnaire_completed_at", "legacy_profile", *[column for key in FIELDS for column in (key+"_status", key)]] if format == "participants" else ["participant_id", "protocol_hash", "questionnaire_version", "recipe_id", "answer"])
            return csv_response(rows, "pzt-"+format+".csv", fields)
        for response in data["responses"]:
            session = sessions[response["participant_id"]]
            pair = evidence[response["pair_id"]]
            rows.append(
                {
                    **response,
                    **{
                        k: session[k]
                        for k in (
                            "mode",
                            "list_index",
                            "seed",
                            "protocol_hash",
                            "consent_version",
                            "consent_at",
                        )
                    },
                    "profile": canonical(session["profile"]).decode(),
                    **{
                        k: pair[k]
                        for k in (
                            "bucket",
                            "structural_switch_count",
                            "structural_switch_ratio",
                            "retrieved_rank_percentile",
                        )
                    },
                }
            )
        return csv_response(rows, "pzt-responses.csv")

    def csv_response(rows, filename, fields=None):
        out = io.StringIO()
        fields = fields or (
            list(rows[0])
            if rows
            else [
                "participant_id",
                "trial_id",
                "pair_id",
                "phase",
                "rating",
                "confidence",
                "mode",
                "protocol_hash",
            ]
        )
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        # Neutralize spreadsheet formulas in untrusted comments/profile cells.
        writer.writerows(
            {
                k: (
                    "'" + v
                    if isinstance(v, str)
                    and v.lstrip().startswith(("=", "+", "-", "@"))
                    else v
                )
                for k, v in row.items()
            }
            for row in rows
        )
        return Response(
            out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename="+filename},
        )

    @app.get("/api/admin/status", dependencies=[Depends(authorize)])
    def status():
        data = export_data()
        counts = {s["participant_id"]: 0 for s in data["sessions"]}
        for row in data["responses"]:
            counts[row["participant_id"]] += 1
        profiles = {p['participant_id']: p for p in data.get('questionnaires', [])}
        finished = {pid for pid, count in counts.items() if complete_participation(count, trial_total, bool(questionnaire), profiles.get(pid))}
        return {
            "mode": mode,
            "protocol_hash": protocol_hash,
            "manifest": manifest,
            "sessions": len(counts),
            "complete_sessions": len(finished),
            "evaluations_complete_sessions": sum(v == trial_total for v in counts.values()),
            "total_pairs": len(stimuli),
            "pairs_per_participant": len(protocol["lists"][0]),
            "list_count": list_count,
            "total_trials": trial_total,
            "target_per_list": protocol.get("target_per_list", 6),
            "minimum_per_list": protocol.get("minimum_per_list", 4),
            "title": protocol.get("title", "Étude d’adaptation de recettes"),
            "responses": len(data["responses"]),
            "list_counts": [
                sum(s["list_index"] == i for s in data["sessions"])
                for i in range(list_count)
            ],
            "complete_list_counts": [
                sum(
                    s["list_index"] == i and s["participant_id"] in finished
                    for s in data["sessions"]
                )
                for i in range(list_count)
            ],
        }

    @app.get("/api/admin/pool", dependencies=[Depends(authorize)])
    def inspect_pool():
        return [{**stimuli[p], "evidence": evidence[p]} for p in stimuli]

    recipes, neighbors = {}, {}
    if baseline:
        baseline_report = baseline / "detailed_evaluation_report.json"
        if file_hash(baseline_report) != manifest["baseline_report_sha256"]:
            raise ValueError("Explorer baseline does not match frozen pool")
        report = read_json(baseline_report)
        for name, key in (
            ("detailed_recipes.jsonl", "detailed_recipes_sha256"),
            ("detailed_top3_by_recipe.jsonl", "top3_sha256"),
        ):
            if file_hash(baseline / name) != report["artifacts"][key]:
                raise ValueError("Explorer baseline artifact mismatch")
        recipes = {
            p.recipe_id: p
            for p in (
                DetailedRecipe.from_dict(row)
                for row in read_lines(baseline / "detailed_recipes.jsonl")
            )
        }
        for row in read_lines(baseline / "detailed_top3_by_recipe.jsonl"):
            neighbors[row["source"]["recipe_id"]] = [
                {
                    k: n[k]
                    for k in (
                        "target",
                        "structural_switch_count",
                        "structural_switch_ratio",
                        "low_confidence_projections",
                    )
                }
                for n in row["neighbors"]
            ]

    @app.get("/api/admin/recipes", dependencies=[Depends(authorize)])
    def search(q: str = ""):
        if len(q) > 200:
            raise HTTPException(422, "La recherche est trop longue.")
        return [
            {"recipe_id": p.recipe_id, "title": p.title, "completeness": p.completeness}
            for p in recipes.values()
            if q.casefold() in p.title.casefold()
        ][:50]

    @app.get("/api/admin/neighbors/{recipe_id}", dependencies=[Depends(authorize)])
    def retrieve(recipe_id: str):
        if recipe_id not in neighbors:
            raise HTTPException(404, "Recette introuvable dans le corpus figé.")
        return neighbors[recipe_id]

    @app.get("/api/admin/pair", dependencies=[Depends(authorize)])
    def inspect_pair(source: str, target: str):
        if source not in recipes or target not in recipes or source == target:
            raise HTTPException(
                422, "Choisissez deux recettes différentes dans le corpus figé."
            )
        a, b = recipes[source], recipes[target]
        script = generate_detailed_script(a, b)
        replay = apply_detailed_script(a, script)
        return {
            "source": a.to_dict(),
            "target": b.to_dict(),
            "script": script.to_dict(),
            "formulation": render_chef_formulation(a, b, script),
            "replay_equivalent": replay.equivalent,
            "status": "CANDIDATE_NOT_HUMAN_VALIDATED",
        }

    web = Path(__file__).parent / "web"
    # Snapshot bytes at startup. Editing the checkout cannot silently change an
    # instrument already serving enrolled participants.
    assets = {
        p.name: p.read_bytes()
        for p in (web / "assets").iterdir()
        if p.suffix in (".js", ".css")
    }
    pages = {name: (web / name).read_bytes() for name in ("index.html", "admin.html")}
    if cloud:
        from .cloud import cloud_html
        pages = {name:cloud_html(content) for name,content in pages.items()}

    @app.get("/assets/{name}")
    def asset(name: str):
        if cloud and name not in ("app.js", "admin.js", "icons.js", "styles.css"):
            raise HTTPException(404, "Ressource introuvable.")
        if name not in assets:
            raise HTTPException(404, "Asset not found")
        return Response(
            assets[name],
            media_type="text/css" if name.endswith(".css") else "text/javascript",
        )

    @app.get("/")
    def home():
        return Response(pages["index.html"], media_type="text/html")

    @app.get("/admin")
    def admin():
        return Response(pages["admin.html"], media_type="text/html")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

    return app
