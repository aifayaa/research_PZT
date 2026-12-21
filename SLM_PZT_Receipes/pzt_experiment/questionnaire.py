"""Versioned factual profile: no inferred expertise score or psychometric claim."""
from copy import deepcopy
from typing import Dict, Literal

from pydantic import Field, model_validator

from .schema import Record


FIELDS = {
    "occupation": ("Quelle est votre activité principale actuelle ?", "choice", {"employed": "En emploi", "student": "En études ou en formation", "seeking": "En recherche d’emploi", "retired": "À la retraite", "other": "Autre"}),
    "job_title": ("Quel est votre métier ? Facultatif, sans nom d’employeur.", "text", {}),
    "professional": ("Préparez-vous, ou avez-vous préparé, des aliments dans le cadre d’une activité professionnelle ? Le service en salle seul ne compte pas.", "choice", {"current": "Actuellement", "past": "Auparavant", "never": "Jamais"}),
    "professional_years": ("Pendant combien d’années au total avez-vous exercé cette activité ? Vous pouvez indiquer une fraction d’année.", "years", {}),
    "regular_years": ("Pendant combien d’années au total avez-vous cuisiné au moins une fois par semaine, à domicile ou au travail ? Indiquez 0 si jamais, ou une fraction d’année si moins d’un an.", "years", {}),
    "home_preparations": ("Au cours des sept derniers jours, combien de fois avez-vous personnellement préparé un repas ou un plat hors activité professionnelle ? Comptez les occasions, pas les portions ; excluez le simple réchauffage.", "count", {}),
    "professional_days": ("Au cours des sept derniers jours, combien de jours avez-vous préparé des aliments dans votre activité professionnelle ?", "days", {}),
    "training": ("Avez-vous suivi une formation en cuisine ou en pâtisserie ? Choisissez la formation la plus avancée.", "choice", {"none": "Aucune", "leisure": "Ateliers ou cours de loisir", "ongoing": "Formation professionnelle en cours", "completed": "Formation professionnelle terminée"}),
    "self_skill": ("Globalement, comment évaluez-vous votre capacité à préparer des plats à partir d’ingrédients ?", "choice", {str(i): label for i, label in enumerate(["Très faible", "Faible", "Plutôt faible", "Moyenne", "Plutôt élevée", "Élevée", "Très élevée"], 1)}),
}
FAMILIARITY = {"never": "Jamais", "once_twice": "Une ou deux fois", "three_plus": "Trois fois ou plus", "unknown": "Je ne sais pas", "declined": "Je préfère ne pas répondre"}


class Questionnaire(Record):
    version: Literal["culinary-profile-fr/1.0"] = "culinary-profile-fr/1.0"
    title: str = Field(default="Vos habitudes de préparation", min_length=1, max_length=150)
    labels: Dict[str, str] = Field(default_factory=lambda: {k: v[0] for k, v in FIELDS.items()})
    familiarity_question: str = Field(default="Avant cette session, aviez-vous déjà préparé ce plat ou une version très proche ?", min_length=10, max_length=600)

    @model_validator(mode="after")
    def labels_complete(self):
        if set(self.labels) != set(FIELDS) or any(not 5 <= len(v.strip()) <= 600 for v in self.labels.values()):
            raise ValueError("Conservez les identifiants du questionnaire et des libellés de 5 à 600 caractères.")
        return self


def active_fields(answers):
    professional = answers.get("professional", {}).get("value")
    return [k for k in FIELDS if not (
        k == "professional_years" and professional not in ("current", "past")
        or k == "professional_days" and professional != "current"
    )]


def merge_profile(previous, updates, complete=False):
    if not isinstance(updates, dict) or set(updates) - set(FIELDS):
        raise ValueError("Question inconnue.")
    answers = deepcopy(previous)
    for key, answer in updates.items():
        if not isinstance(answer, dict) or set(answer) != {"status", "value"}:
            raise ValueError("Chaque réponse doit indiquer son statut et sa valeur.")
        status, value = answer["status"], answer["value"]
        if status == "declined":
            if value is not None:
                raise ValueError("Une non-réponse ne contient pas de valeur.")
        elif status == "answered":
            kind, options = FIELDS[key][1:]
            if kind == "choice" and (not isinstance(value, str) or value not in options):
                raise ValueError("Choisissez une réponse proposée.")
            if kind == "text" and (not isinstance(value, str) or not 1 <= len(value.strip()) <= 100 or any(ord(c) < 32 for c in value)):
                raise ValueError("Indiquez un métier en 100 caractères maximum, sans employeur.")
            if kind in ("years", "count", "days"):
                maximum = {"years": 100, "count": 1000, "days": 7}[kind]
                if type(value) not in (int, float) or not 0 <= value <= maximum or (kind != "years" and int(value) != value):
                    raise ValueError("Vérifiez le nombre saisi.")
        else:
            raise ValueError("Statut de réponse inconnu.")
        answers[key] = answer
    active = active_fields(answers)
    for key in set(FIELDS) - set(active):
        if key in updates:
            raise ValueError("Cette question ne s’applique pas à votre réponse actuelle.")
        answers.pop(key, None)
    if complete and any(k not in answers for k in active if k != "job_title"):
        raise ValueError("Répondez aux questions affichées ou choisissez de ne pas répondre.")
    return answers


def public_questionnaire(config, answers):
    return dict(**config, fields=[dict(id=k, label=config["labels"][k], kind=FIELDS[k][1], options=FIELDS[k][2]) for k in active_fields(answers)], familiarity_options=FAMILIARITY)
