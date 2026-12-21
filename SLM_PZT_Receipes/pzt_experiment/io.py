from __future__ import annotations

import hashlib
import json
from pathlib import Path


def canonical(value) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hash(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value):
    path.write_bytes(canonical(value) + b"\n")


def read_lines(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def instrument_hash() -> str:
    root = Path(__file__).parent
    names = [
        "__init__.py",
        "io.py",
        "server.py",
        "schema.py",
        "questionnaire.py",
        "profile_analysis.py",
        "profile_analysis.R",
        "build_pool.py",
        "analyze.py",
        "ordinal_analysis.R",
        "configuration.py",
        "workbench.py",
        "cloud.py",
        "cloud_auth.py",
        "cloud_store.py",
        "invitation_delivery.py",
        "cloud_ops.py",
        "shared_access.py",
        "collection_policy.py",
        "web/cloud.html",
        "web/operations.html",
        "web/assets/cloud-client.js",
        "web/assets/icons.js",
        "web/assets/cloud-portal.js",
        "web/assets/operations.js",
        "web/index.html",
        "web/admin.html",
        "web/settings.html",
        "web/assets/app.js",
        "web/assets/admin.js",
        "web/assets/settings.js",
        "web/assets/styles.css",
    ]
    hashes = {"pzt_experiment/" + name: file_hash(root / name) for name in names}
    # The instrument's explorer and pool builder import the scientific model.
    # Bind those dependencies too, so a model-only edit cannot silently change
    # what a code-bound experiment means.
    for directory in (
        "pzt_core",
        "pzt_transfer_v2",
        "pzt_semantic",
        "pzt_exploratory",
        "pzt_detailed",
    ):
        for path in sorted((root.parent / directory).glob("*.py")):
            hashes[str(path.relative_to(root.parent))] = file_hash(path)
    for name in (
        "requirements-baseline.lock",
        "requirements-experiment.lock",
        "requirements-analysis.R",
        "requirements-cloud.lock",
    ):
        hashes[name] = file_hash(root.parent / name)
    return digest(hashes)
