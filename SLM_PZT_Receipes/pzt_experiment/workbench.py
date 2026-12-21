"""Local, authenticated configuration workbench with immutable study versions."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

import uvicorn
from pydantic import ValidationError
from fastapi import FastAPI, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .configuration import Draft, freeze, preview, seed_draft
from .io import digest, read_json, write_json
from .server import create_app
from .questionnaire import FIELDS


def french_error(exc):
    if not isinstance(exc, ValidationError):
        return str(exc)
    messages = []
    for error in exc.errors():
        field = ".".join(str(p) for p in error["loc"]) or "configuration"
        message = str(
            error.get("ctx", {}).get(
                "error",
                "Valeur invalide : vérifiez le format, les limites et les champs obligatoires.",
            )
        )
        messages.append(field + " : " + message)
    return "Paramètres invalides. " + " / ".join(messages)


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp-" + secrets.token_hex(6))
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    write_json(temporary, value)
    os.replace(temporary, path)


def create_workbench(
    workspace,
    baseline,
    verification,
    token,
    *,
    seed_pool=None,
    mode="debug",
    governance=None,
    cloud=None,
):
    if len(token) < 32:
        raise ValueError("Clé privée trop courte.")
    workspace.mkdir(parents=True, exist_ok=True)
    draft_path, catalog_path = (
        workspace / "experience.json",
        workspace / "versions.json",
    )
    if not draft_path.exists():
        if not seed_pool:
            raise ValueError(
                "Un lot initial est requis pour créer le fichier éditable."
            )
        atomic_json(draft_path, seed_draft(seed_pool))
    if not catalog_path.exists():
        atomic_json(catalog_path, {"active": None, "versions": []})
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    lock = threading.RLock()
    web = Path(__file__).parent / "web"
    html = (web / "settings.html").read_bytes()
    if cloud:
        from .cloud import cloud_html
        html = cloud_html(html)
    assets = {
        p.name: p.read_bytes()
        for p in (web / "assets").iterdir()
        if p.suffix in (".js", ".css")
    }

    def authorize(request: Request, authorization: str = Header(default="")):
        if cloud:
            return cloud.require_admin(request)
        if not secrets.compare_digest(authorization, "Bearer " + token):
            raise HTTPException(401, "Clé d’administration incorrecte.")

    @app.middleware("http")
    async def local_headers(request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(
            "origin"
        ) not in (None, request.url.scheme + "://" + request.url.netloc):
            return Response("Origine non autorisée.", status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    mounted = {}

    def mount_version(version):
        if version.get("archived"):
            return
        child_mode, child_governance = mode, governance
        database_name = "responses.sqlite3"
        if cloud:
            cloud.register_study(version["id"], version.get("kind", "research"))
            study = cloud.study(version["id"])
            if study["kind"] == "research":
                if study["state"] == "draft" or not json.loads(study["governance"]).get("approved"):
                    child_mode = "debug"
                    database_name = "draft-preview.sqlite3"
                else:
                    child_mode = "experiment"
                    child_governance = json.loads(study["governance"])
                    child_governance["retention_days"] = 1096
            else:
                child_mode = "debug"
        folder = workspace / "versions" / version["id"]
        if mounted.get(version["id"]) == (child_mode, database_name):
            return
        child = create_app(
            folder / "pool",
            folder / database_name,
            token,
            baseline=baseline,
            mode=child_mode,
            governance=child_governance,
            cloud=cloud,
        )
        route_path = "/etudes/" + version["id"]
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != route_path]
        app.mount(route_path, child)
        mounted[version["id"]] = (child_mode, database_name)

    def mount_study(study):
        version = next(v for v in read_json(catalog_path)["versions"] if v["id"] == study)
        mount_version(version)

    app.state.mount_study = mount_study

    for version in read_json(catalog_path)["versions"]:
        mount_version(version)

    @app.get("/")
    def index():
        active = read_json(catalog_path)["active"]
        return RedirectResponse(
            "/etudes/" + active + "/" if active else "/admin", status_code=303
        )

    @app.get("/admin")
    def admin():
        return HTMLResponse(html)

    @app.get("/assets/{name}")
    def asset(name: str):
        if name not in assets:
            raise HTTPException(404, "Ressource introuvable.")
        return Response(
            assets[name],
            media_type="text/css" if name.endswith(".css") else "text/javascript",
        )

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    def state():
        value = read_json(draft_path)
        return dict(
            draft=Draft.model_validate(value).model_dump(),
            revision=digest(value),
            preview=preview(value),
            catalog=read_json(catalog_path),
            mode=mode,
            file=str(draft_path.resolve()),
            cloud=bool(cloud),
            questionnaire_order=list(FIELDS),
        )

    @app.get("/api/settings", dependencies=[Depends(authorize)])
    def settings():
        try:
            with lock:
                return state()
        except (ValueError, KeyError) as exc:
            raise HTTPException(
                422, "Fichier experience.json invalide : " + french_error(exc)
            )

    async def body(request):
        raw = await request.body()
        if len(raw) > 2_000_000:
            raise HTTPException(413, "Le fichier dépasse 2 Mo.")
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except ValueError:
            raise HTTPException(422, "Document JSON invalide.")

    @app.put("/api/settings", dependencies=[Depends(authorize)])
    async def save_settings(request: Request):
        value = await body(request)
        with lock:
            if value.get("revision") != digest(read_json(draft_path)):
                raise HTTPException(
                    409,
                    "Le fichier a changé. Rechargez le brouillon avant d’enregistrer.",
                )
            try:
                draft = Draft.model_validate(value.get("draft")).model_dump()
                preview(draft)
            except ValueError as exc:
                raise HTTPException(422, french_error(exc))
            atomic_json(draft_path, draft)
            return state()

    @app.post("/api/settings/publish", dependencies=[Depends(authorize)])
    async def publish(request: Request):
        value = await body(request)
        # Do not run expensive freeze under an async event-loop block.
        from starlette.concurrency import run_in_threadpool

        return await run_in_threadpool(publish_sync, value)

    def publish_sync(value):
        with lock:
            draft = read_json(draft_path)
            if value.get("revision") != digest(draft):
                raise HTTPException(
                    409,
                    "Le brouillon a changé. Rechargez-le avant de créer la version.",
                )
            reason = value.get("reason", "")
            if not isinstance(reason, str) or not 3 <= len(reason.strip()) <= 1000:
                raise HTTPException(
                    422, "Indiquez un motif de version de 3 à 1 000 caractères."
                )
            catalog = read_json(catalog_path)
            kind = value.get("kind", "research") if cloud else None
            if cloud and kind not in ("qa", "research"):
                raise HTTPException(422, "Choisissez une version de recette ou de recherche.")
            version_id = (
                datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
                + "-"
                + secrets.token_hex(4)
            )
            folder = workspace / "versions" / version_id
            try:
                manifest = freeze(
                    draft,
                    baseline,
                    verification,
                    folder / "pool",
                    reason=reason,
                    parent=catalog["active"],
                )
                version = dict(
                    id=version_id,
                    title=draft["settings"]["title"],
                    reason=reason,
                    protocol_hash=manifest["protocol_hash"],
                    **preview(draft),
                    **({"kind": kind} if cloud else {}),
                )
                mount_version(version)
            except (ValueError, KeyError) as exc:
                # Unpublished partial artifacts remain inspectable, never active.
                raise HTTPException(422, french_error(exc))
            catalog["versions"].append(version)
            catalog["active"] = version_id
            atomic_json(catalog_path, catalog)
            return dict(
                version=version,
                participant_url="/etudes/" + version_id + "/",
                researcher_url="/etudes/" + version_id + "/admin",
            )

    return app


def main():
    parser = argparse.ArgumentParser(
        description="Atelier PZT : configurations éditables et versions françaises."
    )
    for name in ("workspace", "baseline", "verification"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--seed-pool", type=Path)
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--mode", choices=("debug", "experiment"), default="debug")
    parser.add_argument("--governance", type=Path)
    args = parser.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)
    key_path = args.workspace / "admin_token.txt"
    if not key_path.exists():
        fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_urlsafe(32))
    app = create_workbench(
        args.workspace,
        args.baseline,
        args.verification,
        key_path.read_text().strip(),
        seed_pool=args.seed_pool,
        mode=args.mode,
        governance=read_json(args.governance) if args.governance else None,
    )
    print(
        f"Administration : http://127.0.0.1:{args.port}/admin\nClé privée : {key_path}\nConfiguration : {args.workspace / 'experience.json'}",
        flush=True,
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
