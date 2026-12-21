from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Dict, Iterable

from pzt_core.semantic_memory import normalize_alias

from .schema import ProjectionDecision, PromotionRecord, Resolution


NON_TRANSFORMATION_PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"^\d+$",
        r"^empty$",
        r"^(yield|yields|makes|serves)\b",
        r"^(notes?|nutrition|protein|monounsaturated|trans)\b",
        r"^enjoy$",
        r"^preheat\b",
        r"^heat oven\b",
        r"^set aside\b",
        r"^remove from (the )?(heat|oven|pan|pans|skillet)\b",
        r"^store\b",
        r"^keep refrigerated\b",
        r"^salt and pepper to taste$",
        r"\b(calories?|cholesterol|carbohydrates?|dietary fiber|sodium|vitamin [a-z]|nutrition facts|dietary exchanges)\b",
        r"^(photograph|copyright|https?://|for the full post)\b",
        r"^(good for|great with|keeps indefinitely|consume)\b",
        r"^repeat$",
    )
]


class SemanticRegistry:
    def __init__(self, *, version: str, records: Iterable[PromotionRecord] = ()) -> None:
        self.version = version
        self._records: Dict[tuple[str, str], PromotionRecord] = {
            (record.kind, record.normalized_surface): record for record in records
        }

    def resolve(self, kind: str, surface: str) -> Resolution:
        normalized = normalize_alias(surface)
        record = self._records.get((kind, normalized))
        if record and record.status == "ACTIVE":
            return Resolution(
                kind=kind,
                surface=surface,
                concept_id=record.concept_id,
                relation=record.relation,
                ignored=record.relation == "IGNORE",
            )
        if kind == "operation" and is_non_transformation(normalized):
            return Resolution(kind, surface, None, "IGNORE", True)
        return Resolution(kind, surface, None, "UNRESOLVED", False)

    def add_projection(self, decision: ProjectionDecision) -> PromotionRecord:
        if decision.status != "AUTO_ACCEPTED" or not decision.concept_id:
            raise ValueError("only auto-accepted projections may be promoted")
        record = PromotionRecord(
            kind=decision.kind,
            surface=decision.surface,
            normalized_surface=decision.normalized_surface,
            concept_id=decision.concept_id,
            relation="ALIAS_OF",
            status="ACTIVE",
            evidence=decision.to_dict(),
        )
        self._records[(record.kind, record.normalized_surface)] = record
        return record

    def add_singleton(self, surface: str) -> PromotionRecord:
        normalized = normalize_alias(surface)
        concept_id = "ING_PROVISIONAL_" + hashlib.sha256(
            normalized.encode("utf-8")
        ).hexdigest()[:16].upper()
        record = PromotionRecord(
            kind="ingredient",
            surface=surface,
            normalized_surface=normalized,
            concept_id=concept_id,
            relation="SINGLETON",
            status="ACTIVE",
            evidence={"rule": "distinct_provisional_singleton", "registry_version": self.version},
        )
        self._records[(record.kind, record.normalized_surface)] = record
        return record

    def add_known(self, kind: str, surface: str, concept_id: str) -> PromotionRecord:
        normalized = normalize_alias(surface)
        record = PromotionRecord(
            kind=kind,
            surface=surface,
            normalized_surface=normalized,
            concept_id=concept_id,
            relation="ALIAS_OF",
            status="ACTIVE",
            evidence={"rule": "existing_semantic_memory", "registry_version": self.version},
        )
        self._records[(kind, normalized)] = record
        return record

    def add_ignored_operation(self, surface: str, *, rule: str) -> PromotionRecord:
        normalized = normalize_alias(surface)
        record = PromotionRecord(
            kind="operation",
            surface=surface,
            normalized_surface=normalized,
            concept_id=None,
            relation="IGNORE",
            status="ACTIVE",
            evidence={"rule": rule, "registry_version": self.version},
        )
        self._records[(record.kind, record.normalized_surface)] = record
        return record

    def records(self) -> list[PromotionRecord]:
        return [self._records[key] for key in sorted(self._records)]

    def concept_labels(self) -> dict[str, str]:
        labels: dict[str, str] = {}
        for record in self.records():
            if record.status != "ACTIVE" or not record.concept_id:
                continue
            if record.relation == "SINGLETON" or record.concept_id not in labels:
                labels[record.concept_id] = record.normalized_surface
        return labels

    def revoke(self, kind: str, surface: str, *, reason: str) -> PromotionRecord:
        key = (kind, normalize_alias(surface))
        if key not in self._records:
            raise KeyError(f"unknown registry surface: {kind}:{surface}")
        current = self._records[key]
        evidence = dict(current.evidence)
        evidence["revocation_reason"] = reason
        revoked = replace(current, status="REVOKED", evidence=evidence)
        self._records[key] = revoked
        return revoked

    def write(self, path: Path) -> None:
        payload = {
            "version": self.version,
            "records": [record.to_dict() for record in self.records()],
        }
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    @classmethod
    def read(
        cls, path: Path, *, expected_model_revision: str | None = None
    ) -> "SemanticRegistry":
        payload = json.loads(path.read_text(encoding="utf-8"))
        registry = cls(
            version=str(payload["version"]),
            records=[PromotionRecord(**item) for item in payload.get("records", [])],
        )
        if expected_model_revision:
            mismatches = [
                record.normalized_surface
                for record in registry.records()
                if record.relation == "ALIAS_OF"
                and record.evidence.get("model_revision")
                and record.evidence.get("model_revision") != expected_model_revision
            ]
            if mismatches:
                raise ValueError(
                    f"registry model revision mismatch for {len(mismatches)} promotions"
                )
        return registry


def is_non_transformation(normalized: str) -> bool:
    return any(pattern.search(normalized) for pattern in NON_TRANSFORMATION_PATTERNS)
