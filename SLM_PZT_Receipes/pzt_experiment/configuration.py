"""Editable declarations become immutable, provenance-bound study versions."""

from __future__ import annotations

import random
from collections import Counter
from pathlib import Path
from typing import Dict, List, Literal

from pydantic import Field, StrictInt, model_validator

from pzt_detailed.alignment import generate_detailed_script
from pzt_detailed.rendering import render_chef_formulation
from pzt_detailed.replay import apply_detailed_script
from pzt_detailed.schema import DetailedRecipe
from .build_pool import distinct, eligible
from .io import digest, file_hash, instrument_hash, read_json, read_lines, write_json
from .schema import Record, RecipeStimulus, ExperimentProtocol
from .questionnaire import Questionnaire

BUCKETS = ("strong", "low", "random")
PHASES = ("titles", "ingredients", "full")
QUESTION_FR = "Si vous saviez déjà réaliser la recette A, serait-il facile de l’adapter pour réaliser la recette B ?"
EXAMPLE_QUESTION_FR = "La recette B serait-elle un bon exemple pour expliquer à quelqu’un comment réaliser la recette A ?"
EXAMPLE_TASK = dict(
    version="explanatory-example-fr/2.0",
    presentation_roles={"A": "target", "B": "source"},
    instructions="Vous allez voir deux recettes : une recette A et une recette B. Imaginez que vous souhaitez expliquer à quelqu’un comment réaliser la recette A. Vous envisagez d’utiliser la recette B comme point de départ, puis d’expliquer les ingrédients ou les étapes de préparation à modifier. Votre tâche consiste à juger si la recette B serait un bon exemple pour cette explication.",
    example="Par exemple, pour expliquer comment préparer une tarte Tatin (recette A), on pourrait partir d’une tarte aux pommes (recette B), puis expliquer ce qui change dans les ingrédients et les étapes de préparation.",
    rating_label="Pertinence de l’exemple", rating_low="Pas du tout un bon exemple", rating_high="Un très bon exemple",
)
EXAMPLE_TASK_PAIR_BLOCKED = {
    **EXAMPLE_TASK,
    "version": "explanatory-example-fr/2.1",
    "sequence": "Pour chaque comparaison, vous verrez d’abord le nom et les ingrédients des deux recettes. Après une première évaluation, leurs étapes de préparation seront ajoutées. Vous évaluerez alors une seconde fois la même comparaison avant de passer aux deux recettes suivantes.",
}

SOURCE_FIRST_QUESTION = "La recette A serait-elle un bon exemple pour expliquer à quelqu’un comment réaliser la recette B ?"
SOURCE_FIRST_TASK = {
    **EXAMPLE_TASK_PAIR_BLOCKED,
    "version": "explanatory-example-fr/3.0",
    "presentation_roles": {"A": "source", "B": "target"},
    "instructions": "Imaginez que vous souhaitez expliquer à quelqu’un comment réaliser la recette B. Vous envisagez de partir de la recette A et d’expliquer les ingrédients ou les étapes à modifier. Jugez si la recette A serait un bon exemple pour cette explication.",
    "example": "Par exemple, vous savez préparer une tarte aux pommes (recette A). Serait-ce un bon point de départ pour expliquer à quelqu’un comment préparer une tarte Tatin (recette B) ?",
}


class Settings(Record):
    title: str = Field(default="Adaptation de recettes", min_length=1, max_length=120)
    total_pairs: StrictInt = Field(default=90, ge=3, le=600)
    pairs_per_participant: StrictInt = Field(default=15, ge=3, le=150)
    phases: List[Literal["titles", "ingredients", "full"]] = list(PHASES)
    delays_seconds: Dict[str, StrictInt] = {"titles": 2, "ingredients": 5, "full": 10}
    target_per_list: StrictInt = Field(default=6, ge=1, le=1000)
    minimum_per_list: StrictInt = Field(default=4, ge=1, le=1000)
    seed: str = Field(default="pzt-fr-2026-09-11", min_length=1, max_length=100)
    question: str = Field(default=QUESTION_FR, min_length=10, max_length=500)
    recipe_language: Literal["en", "fr"] = "en"

    @model_validator(mode="after")
    def coherent(self):
        if self.total_pairs % 3 or self.pairs_per_participant % 3:
            raise ValueError(
                "Les nombres de paires doivent être des multiples de 3 pour équilibrer les groupes."
            )
        if self.total_pairs % self.pairs_per_participant:
            raise ValueError(
                "Le total doit être divisible par le nombre de paires par personne."
            )
        if self.minimum_per_list > self.target_per_list:
            raise ValueError("Le minimum ne peut pas dépasser l’objectif par liste.")
        if not self.phases or self.phases != [p for p in PHASES if p in self.phases]:
            raise ValueError(
                "Choisissez au moins une phase, sans doublon, dans l’ordre titres, ingrédients, recettes complètes."
            )
        if set(self.delays_seconds) != set(PHASES) or any(
            not 0 <= v <= 300 for v in self.delays_seconds.values()
        ):
            raise ValueError(
                "Les trois délais doivent être compris entre 0 et 300 secondes."
            )
        return self


class PairChoice(Record):
    source_id: str
    target_id: str
    bucket: Literal["strong", "low", "random"]
    source_title: str = ""
    target_title: str = ""


class Translation(Record):
    title: str = Field(min_length=1)
    ingredients: List[str] = Field(min_length=1)
    instructions: List[str] = Field(min_length=1)
    reviewed_by: str = ""
    translated_by: str = ""
    source_sha256: str = ""

    @model_validator(mode="after")
    def nonempty(self):
        if any(
            not text.strip()
            for text in [
                self.title,
                *self.ingredients,
                *self.instructions,
            ]
        ):
            raise ValueError(
                "Les champs de la traduction ne peuvent pas être vides."
            )
        if not (self.reviewed_by.strip() or self.translated_by.strip()):
            raise ValueError("Indiquez l’origine de la traduction ou la personne ayant relu.")
        if self.translated_by.strip() and len(self.source_sha256) != 64:
            raise ValueError("Une traduction automatique doit être liée à l’empreinte de son original.")
        return self


class Draft(Record):
    schema_version: Literal["pzt-editable/2.0"] = "pzt-editable/2.0"
    source_first: bool = False
    settings: Settings = Field(default_factory=Settings)
    pairs: List[PairChoice] = Field(min_length=3, max_length=3000)
    translations: Dict[str, Translation] = Field(default_factory=dict)
    questionnaire: Questionnaire = Field(default_factory=Questionnaire)
    journey: Literal["adaptation-v3", "example-v4"] = "adaptation-v3"


def selected_pairs(draft):
    counts = Counter(p.bucket for p in draft.pairs)
    needed = draft.settings.total_pairs // 3
    if any(counts[b] < needed for b in BUCKETS):
        raise ValueError(
            f"Il faut au moins {needed} paires dans chacun des trois groupes. Disponibles : {dict(counts)}"
        )
    seen = set()
    for pair in draft.pairs:
        key = tuple(sorted((pair.source_id, pair.target_id)))
        if pair.source_id == pair.target_id or key in seen:
            raise ValueError(
                "Une paire est identique, en double ou inversée dans le fichier."
            )
        seen.add(key)
    # Explicit file order determines the subset, not an undisclosed reranking.
    return [
        p for b in BUCKETS for p in [x for x in draft.pairs if x.bucket == b][:needed]
    ]


def preview(value):
    draft = Draft.model_validate(value)
    selected = selected_pairs(draft)
    s = draft.settings
    lists = s.total_pairs // s.pairs_per_participant
    return dict(
        total_pairs=len(selected),
        recipes_slots=2 * len(selected),
        lists=lists,
        trials_per_participant=s.pairs_per_participant * len(s.phases),
        target_participants=lists * s.target_per_list,
        minimum_participants=lists * s.minimum_per_list,
        recipe_language=s.recipe_language,
    )


def seed_draft(pool):
    manifest = read_json(pool / "manifest.json")
    for name, expected in manifest["artifacts"].items():
        if file_hash(pool / name) != expected:
            raise ValueError("Le lot source a été modifié : " + name)
    stimuli = {p["pair_id"]: p for p in read_json(pool / "stimuli.json")}
    evidence = read_json(pool / "evidence.private.json")
    return Draft(
        pairs=[
            PairChoice(
                source_id=stimuli[e["pair_id"]]["source"]["recipe_id"],
                target_id=stimuli[e["pair_id"]]["target"]["recipe_id"],
                source_title=stimuli[e["pair_id"]]["source"]["title"],
                target_title=stimuli[e["pair_id"]]["target"]["title"],
                bucket=e["bucket"],
            )
            for e in evidence
        ]
    ).model_dump()


def freeze(value, baseline, verification, output, *, reason, parent=None):
    draft = Draft.model_validate(value)
    info = preview(value)
    choices = selected_pairs(draft)
    if output.exists() or not reason.strip():
        raise ValueError(
            "Une nouvelle destination et un motif de version sont obligatoires."
        )
    report = read_json(baseline / "detailed_evaluation_report.json")
    verified = read_json(verification)
    if (
        verified["status"] != "MATCH"
        or verified["validation"]["failed_gates"]
        or verified["artifacts"]["detailed_evaluation_report.json"]["first"]
        != file_hash(baseline / "detailed_evaluation_report.json")
    ):
        raise ValueError("La vérification ne correspond pas au modèle source.")
    if (
        file_hash(baseline / "detailed_recipes.jsonl")
        != report["artifacts"]["detailed_recipes_sha256"]
    ):
        raise ValueError("Les recettes sources ont été modifiées.")
    recipes = {
        r.recipe_id: r
        for r in (
            DetailedRecipe.from_dict(v)
            for v in read_lines(baseline / "detailed_recipes.jsonl")
        )
    }
    if draft.source_first and (draft.journey != "example-v4" or draft.settings.phases != ["ingredients", "full"]):
        raise ValueError("Source-first presentation requires the two-phase example task")
    original_ids = {}
    stimuli, originals, evidence = [], [], []
    for choice in choices:
        if choice.source_id not in recipes or choice.target_id not in recipes:
            raise ValueError(
                "Identifiant de recette absent du corpus : "
                + choice.source_id
                + " / "
                + choice.target_id
            )
        a, b = recipes[choice.source_id], recipes[choice.target_id]
        original_id = digest([a.recipe_id, b.recipe_id])[:20]
        if draft.source_first:
            a, b = b, a
        if not eligible(a) or not eligible(b) or not distinct(a, b):
            raise ValueError(
                "Paire non admissible selon les règles du modèle : "
                + a.title
                + " → "
                + b.title
            )
        script = generate_detailed_script(a, b)
        count = len(script.structural_switches)
        if not count or not apply_detailed_script(a, script).equivalent:
            raise ValueError(
                "La paire doit comporter un changement et une reconstruction exacte."
            )
        pair_id = digest([a.recipe_id, b.recipe_id])[:20]
        original_ids[pair_id] = original_id
        original = dict(pair_id=pair_id)
        shown = dict(pair_id=pair_id)
        for role, recipe in (("source", a), ("target", b)):
            raw = RecipeStimulus(
                recipe_id=recipe.recipe_id,
                title=recipe.title,
                ingredients=list(recipe.raw_ingredients),
                instructions=list(recipe.raw_instructions),
            ).model_dump()
            original[role] = raw
            shown[role] = raw
            if draft.settings.recipe_language == "fr":
                translation = draft.translations.get(recipe.recipe_id)
                if not translation:
                    raise ValueError(
                        "Traduction française manquante : " + recipe.title
                    )
                if translation.source_sha256 and translation.source_sha256 != digest(raw):
                    raise ValueError("La traduction ne correspond plus à l’original : " + recipe.title)
                if len(translation.ingredients) != len(raw["ingredients"]) or len(
                    translation.instructions
                ) != len(raw["instructions"]):
                    raise ValueError(
                        "La traduction doit conserver le nombre de lignes : "
                        + recipe.title
                    )
                shown[role] = dict(
                    recipe_id=recipe.recipe_id,
                    **translation.model_dump(include={"title", "ingredients", "instructions"}),
                )
        originals.append(original)
        stimuli.append(shown)
        ratio = count / max(
            1,
            len(a.ingredients) + len(a.operations),
            len(b.ingredients) + len(b.operations),
        )
        evidence.append(
            dict(
                pair_id=pair_id,
                bucket=choice.bucket,
                structural_switch_count=count,
                structural_switch_ratio=ratio,
                parameter_change_count=len(script.parameter_changes),
                preserved_elements=script.preserved_ingredients
                + script.preserved_operations,
                low_confidence_projections=0,
                replay_equivalent=True,
                v5_ranking_key=[],
                retrieved_rank_percentile=None,
                script=script.to_dict(),
                formulation=render_chef_formulation(a, b, script),
            )
        )
    s = draft.settings
    lists = [[] for _ in range(info["lists"])]
    rng = random.Random(s.seed)
    per_group = s.pairs_per_participant // 3
    for bucket in BUCKETS:
        ids = sorted((e["pair_id"] for e in evidence if e["bucket"] == bucket), key=original_ids.__getitem__)
        rng.shuffle(ids)
        for i, row in enumerate(lists):
            row.extend(ids[i * per_group : (i + 1) * per_group])
    pair_blocked = draft.journey == "example-v4" and s.phases == ["ingredients", "full"]
    protocol = ExperimentProtocol(
        version=("pzt-human-ratings/4.2.0" if pair_blocked else "pzt-human-ratings/4.1.0") if draft.journey == "example-v4" else "pzt-human-ratings/3.0.0",
        title=s.title,
        seed=s.seed,
        lists=lists,
        phases=s.phases,
        trial_order="pair-major/1.0" if pair_blocked else "phase-major/1.0",
        delays_seconds=s.delays_seconds,
        pairs_per_bucket=s.total_pairs // 3,
        question=EXAMPLE_QUESTION_FR if draft.journey == "example-v4" else s.question,
        consent_version="pzt-consent-fr/4.0" if draft.journey == "example-v4" else "pzt-consent-fr/3.0",
        recipe_language=s.recipe_language,
        target_per_list=s.target_per_list,
        minimum_per_list=s.minimum_per_list,
        analysis_plan="exploratory-configurable",
        questionnaire=draft.questionnaire.model_dump(),
        journey=draft.journey,
        task=(EXAMPLE_TASK_PAIR_BLOCKED if pair_blocked else EXAMPLE_TASK) if draft.journey == "example-v4" else None,
        primary_outcome="full_phase_example_suitability_mean_rating" if draft.journey == "example-v4" else "full_phase_pair_mean_rating",
    ).model_dump()
    if draft.source_first:
        protocol.update(version="pzt-human-ratings/4.3.0", question=SOURCE_FIRST_QUESTION, task=SOURCE_FIRST_TASK)
    output.mkdir(parents=True)
    files = {
        "stimuli.json": stimuli,
        "originals.private.json": originals,
        "evidence.private.json": evidence,
        "protocol.json": protocol,
        "experience.json": draft.model_dump(),
    }
    for name, content in files.items():
        write_json(output / name, content)
    manifest = dict(
        status="FROZEN_CANDIDATES_NOT_VALIDATED_TRANSFERS",
        protocol_hash=digest(protocol),
        instrument_sha256=instrument_hash(),
        baseline_reproducible=True,
        baseline_report_sha256=file_hash(baseline / "detailed_evaluation_report.json"),
        verification_sha256=file_hash(verification),
        corpus_sha256=verified["corpus"]["sha256"],
        selection="operator_file_order_not_automatic_ranking",
        amendment_reason=reason,
        parent_version=parent,
        counts=dict(Counter(e["bucket"] for e in evidence)),
        artifacts={n: file_hash(output / n) for n in files},
        non_claims=[
            "Sélection manuelle : analyse exploratoire, pas confirmation du protocole v1.",
            "La reconstruction exacte ne valide pas le transfert humain.",
            "Les traductions déclarées relues nécessitent une vérification humaine.",
        ],
    )
    write_json(output / "manifest.json", manifest)
    return manifest
