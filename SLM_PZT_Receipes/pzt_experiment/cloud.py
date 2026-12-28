"""Dedicated HTTPS entrypoint; Cognito identity and invitation gates precede the instrument."""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import secrets
import time
from contextlib import asynccontextmanager
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlencode, urlparse

import boto3
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from .cloud_auth import Cognito
from .cloud_store import CloudStore
from .shared_access import SharedAccess, BROWSER_COOKIE, ACTION, NO_EXPIRY, BROWSER_MAX_AGE
from .io import read_json
from .collection_policy import review_only

BASE = "https://example.invalid"
COOKIE = "__Host-chart_session"
STATE_COOKIE = "__Host-chart_state"
EMAIL_COOKIE = "__Host-chart_email"
PARTICIPANT_COOKIE = "__Host-chart_participant"


def safe_next(value):
    return value if isinstance(value, str) and re.fullmatch(r"/(?:compte|admin(?:/[^?#]*)?|etudes/[a-zA-Z0-9-]+/?)", value) else "/compte"


def cloud_html(html):
    if b'id="login"' in html:
        html = re.sub(rb'<main\b[^>]*>.*?</main>', b'<main id="main" class="shell py-10"><p class="note">Chargement...</p></main>', html, flags=re.S)
    return html.replace(b'<script src=', b'<script src="/assets/cloud-client.js" defer></script><script src=', 1)


def create_cloud(config, store=None, provider=None):
    base = config.get("public_base_url", BASE).rstrip("/")
    parsed_base = urlparse(base)
    if parsed_base.scheme not in ("http", "https") or not parsed_base.netloc:
        raise ValueError("A valid public_base_url is required")
    if not config.get("local_test") and parsed_base.scheme != "https":
        raise ValueError("Hosted application URLs must use HTTPS")
    public_host = parsed_base.netloc
    auth_mode = config.get("auth_mode", "email_otp")
    if auth_mode not in ("email_otp", "hosted_review", "email_otp_review"):
        raise ValueError("Mode de connexion non pris en charge")
    root = Path(config["data"])
    store = store or CloudStore(root, config["secret"])
    store.persistent_experience = config.get("persistent_experience") is True
    review_mode = review_only(config)
    direct_access = config.get("participant_access") == "invitation"
    shared = SharedAccess(store, config) if config.get('shared_access') else None
    if shared and not direct_access:
        raise ValueError('Shared access requires participant_access=invitation')
    review_recipients = config.get("review_recipients", [])
    if auth_mode == "email_otp_review" and (not isinstance(review_recipients, list) or not review_recipients or any(not isinstance(e, str) or e != e.strip().lower() or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", e) for e in review_recipients)):
        raise ValueError("Une liste explicite d’adresses de revue est requise")
    if review_mode:
        with store.db() as db:
            if db.execute("SELECT 1 FROM studies WHERE kind='research' AND state='open'").fetchone():
                raise ValueError("Le mode de revue interdit une collecte de recherche ouverte")
    provider = provider or Cognito(config["region"], config["pool"], config["client"], config["domain"], config["client_secret"], config["admin_email"], store)
    delivery = None
    if config.get('invitation_delivery'):
        if not direct_access:
            raise ValueError('Invitation delivery requires direct participant access')
        from .invitation_delivery import InvitationDelivery
        delivery = InvitationDelivery(store, config, base, config.get('invitation_sender'))
    @asynccontextmanager
    async def lifespan(app):
        task = None
        if delivery:
            async def worker():
                while True:
                    await run_in_threadpool(delivery.process_one)
                    await asyncio.sleep(2)
            task = asyncio.create_task(worker())
            app.state.invitation_worker = task
        try:
            yield
        finally:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store = store
    app.state.config = config
    app.state.invitation_delivery = delivery
    # Bind to the serving event loop (also works on the local Python 3.9 runtime).
    barrier = None
    limits = defaultdict(deque)
    web = Path(__file__).parent / "web"
    public_html = (web / "cloud.html").read_bytes()
    public_assets = {name:(web / "assets" / name).read_bytes() for name in ("cloud-client.js","icons.js","cloud-portal.js","styles.css")}

    def rate(key, limit, period=60):
        now = time.monotonic()
        queue = limits[key]
        while queue and queue[0] < now-period:
            queue.popleft()
        if len(queue) >= limit:
            raise HTTPException(429, "Trop de tentatives. Réessayez dans quelques instants.")
        queue.append(now)
        if len(limits) > 5000:
            for k in list(limits):
                if not limits[k] or limits[k][-1] < now-3600:
                    limits.pop(k, None)

    @app.middleware("http")
    async def boundary(request, call_next):
        path = request.url.path
        # Same-origin redirects preserve existing bookmarks after a verified protocol-identical amendment.
        predecessor = re.match(r"^/etudes/([a-zA-Z0-9-]+)(/.*)?$", path)
        if predecessor:
            with store.db() as db:
                successor = db.execute("SELECT successor FROM study_successors WHERE source=?", (predecessor[1],)).fetchone()
            if successor:
                target = '/etudes/'+successor[0]+(predecessor[2] or '/')
                if request.url.query: target += '?' + request.url.query
                return RedirectResponse(target,status_code=307,headers={"Cache-Control":"no-store"})
        try:
            if request.headers.get("host") != public_host and not config.get("local_test"):
                raise HTTPException(400, "Adresse non autorisée.")
            if len(request.scope.get("query_string", b"")) > 8000:
                raise HTTPException(413, "Requête trop longue.")
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                origin = request.headers.get("origin")
                if origin != base and path != '/webhooks/invitations':
                    raise HTTPException(403, "Origine non autorisée.")
                data = bytearray()
                async for part in request.stream():
                    data.extend(part)
                    if len(data) > 2_000_000:
                        raise HTTPException(413, "Le document dépasse 2 Mo.")
                    if path == '/webhooks/invitations' and len(data)>65536:
                        raise HTTPException(413, 'Notification trop longue.')
                request._body = bytes(data)
            public = path == "/internal/maintenance" or path in ("/", "/compte", "/confidentialite", "/participer", "/participer/espace", "/participer/activer", "/participer/code", "/participer/acces", "/auth/login", "/auth/callback", "/auth/email", "/auth/email/start", "/auth/email/resend", "/auth/email/verify", "/api/account", "/healthz", "/favicon.ico") or path in {"/assets/"+n for n in public_assets}
            if path == "/api/account" and request.method != "GET":
                public = False
            if path == '/webhooks/invitations':
                public = True
                rate('invitation-webhooks', 360)
            if path == "/internal/maintenance":
                if not request.client or request.client.host not in ("127.0.0.1", "::1") or not secrets.compare_digest(request.headers.get("x-chart-ops", ""), config["secret"]):
                    raise HTTPException(404, "Ressource introuvable.")
            # Keep bookmarked participant entry links usable after a direction change.
            entry = re.fullmatch(r"/etudes/([a-zA-Z0-9-]+)/?", path)
            if entry and request.method in ("GET", "HEAD"):
                with store.db() as db:
                    retired = db.execute("SELECT 1 FROM direction_cohorts WHERE predecessor=?", (entry[1],)).fetchone()
                if retired:
                    return RedirectResponse("/participer", status_code=303)
            # The public home always leads to participants, even if team identity is unavailable.
            cookie = None if path == "/" else request.cookies.get(COOKIE)
            user = None
            admin_route = path == "/admin" or path.startswith("/admin/") or path.startswith("/api/settings") or path.startswith("/api/management") or re.search(r"/etudes/[^/]+/(admin|api/admin)(/|$)",path) or path.endswith(("/assets/admin.js","/assets/settings.js"))
            participant_context = not admin_route and (path.startswith("/participer") or path.startswith("/etudes/") or (path == "/api/account" and request.query_params.get("participant") == "1"))
            # Separate credentials and identities: an invitation can never borrow admin rights.
            participant_cookie = request.cookies.get(PARTICIPANT_COOKIE)
            if direct_access and participant_cookie and participant_context:
                try:
                    user = store.participant_identity(participant_cookie)
                except HTTPException:
                    pass
            if cookie and not user and not participant_context:
                try:
                    user = await run_in_threadpool(lambda: provider.identity(store.login(cookie)))
                except HTTPException as exc:
                    if exc.status_code == 503 or (not public and exc.status_code != 401):
                        raise
            # Existing Cognito study grants remain usable when no invitation cookie is present.
            if cookie and not user and participant_context and not participant_cookie and not path.startswith('/participer'):
                try:
                    user = await run_in_threadpool(lambda: provider.identity(store.login(cookie)))
                except HTTPException as exc:
                    if exc.status_code == 503 or (not public and exc.status_code != 401):
                        raise
            if direct_access and participant_cookie and not user and not admin_route and not path.startswith('/auth/'):
                try:
                    user = store.participant_identity(participant_cookie)
                except HTTPException:
                    pass
            if user:
                request.scope["chart_user"] = user
            if not public and not user:
                if request.method == "GET" and not path.startswith("/api/") and "/api/" not in path:
                    if direct_access and path.startswith('/etudes/') and not admin_route:
                        return RedirectResponse('/participer',status_code=303)
                    return RedirectResponse("/auth/login?"+urlencode({"next":safe_next(path)}), status_code=303)
                raise HTTPException(401, "Connectez-vous pour continuer.")
            if admin_route:
                store.require_admin(request)
                if path.endswith("/api/admin/export") or request.method == "DELETE" or (path.startswith('/api/management/invitation-emails') and path != '/api/management/invitation-emails/preview' and request.method != 'GET') or path.startswith("/api/management/shared-campaigns") or path in ("/api/management/maintenance", "/api/management/backup", "/api/management/direct-invitations"):
                    store.require_recent(request)
            if user and request.method not in ("GET", "HEAD", "OPTIONS") and path != '/webhooks/invitations':
                if not secrets.compare_digest(request.headers.get("x-chart-csrf", ""), user["csrf"]):
                    raise HTTPException(403, "La page a expiré. Rechargez-la.")
                rate("writes:"+user["sub"], 120)
            match = re.match(r"^/etudes/([a-zA-Z0-9-]+)(?:/|$)",path)
            if match and not admin_route:
                if user.get('auth_kind') == 'invitation' and user['study'] != match[1]:
                    raise HTTPException(403, "Cette session n’est pas disponible.")
                study = store.study(match[1])
                if review_mode and study["kind"] != "qa" and request.method != "DELETE":
                    raise HTTPException(403, "Cette session n’est pas disponible.")
                if study["kind"] == "qa" and not user.get("tester"):
                    raise HTTPException(403, "Cette session n’est pas disponible.")
                if request.method == "DELETE" and path.endswith("/api/session"):
                    with store.db() as db:
                        allowed = db.execute("SELECT 1 FROM grants WHERE sub=? AND study=?",(user["sub"],match[1])).fetchone()
                    if not allowed:
                        raise HTTPException(403, "Session non autorisée.")
                    from .cloud_ops import delete_subject
                    return JSONResponse(await run_in_threadpool(delete_subject, store, config, provider, user["sub"], match[1]))
                else:
                    store.permitted(user["sub"], match[1])
            # One admission barrier also makes cross-database backups coherent.
            response = await call_next(request)
            if user and user['sub'].startswith('shared-') and participant_cookie and response.status_code < 400 and request.method != 'DELETE' and path not in ('/auth/logout','/participer/quitter'):
                if user.get('expires') == NO_EXPIRY:
                    response.set_cookie(PARTICIPANT_COOKIE,participant_cookie,secure=True,httponly=True,samesite='lax',max_age=BROWSER_MAX_AGE,path='/')
                admission=request.cookies.get(BROWSER_COOKIE,'')
                if re.fullmatch(r'[A-Za-z0-9_-]{43}',admission):
                    response.set_cookie(BROWSER_COOKIE,admission,secure=True,httponly=True,samesite='strict',max_age=BROWSER_MAX_AGE,path='/')
        except (json.JSONDecodeError, AttributeError, TypeError):
            response = JSONResponse({"detail":"Document JSON invalide."}, status_code=422)
        except HTTPException as exc:
            response = JSONResponse({"detail":exc.detail}, status_code=exc.status_code)
        response.headers.update({"Cache-Control":"no-store", "Referrer-Policy":"no-referrer", "X-Content-Type-Options":"nosniff", "X-Robots-Tag":"noindex, nofollow", "Strict-Transport-Security":"max-age=31536000", "Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})
        if shared and path == '/participer':
            policy = response.headers['Content-Security-Policy']
            response.headers['Content-Security-Policy'] = policy.replace("script-src 'self'", "script-src 'self' https://challenges.cloudflare.com").replace("connect-src 'self'", "connect-src 'self' https://challenges.cloudflare.com") + "; frame-src https://challenges.cloudflare.com"
        return response

    @app.middleware("http")
    async def admission(request, call_next):
        nonlocal barrier
        # Admission writes only the identity ledger in one transaction. Do not hold
        # the cross-database experiment/backup barrier during external bot checks.
        if request.url.path in ('/participer/code', '/participer/acces'):
            return await call_next(request)
        if barrier is None:
            barrier = asyncio.Lock()
        async with barrier:
            response = await call_next(request)
        response.headers.update({"Cache-Control":"no-store", "Referrer-Policy":"no-referrer", "X-Content-Type-Options":"nosniff", "Strict-Transport-Security":"max-age=31536000", "X-Robots-Tag":"noindex, nofollow"})
        return response

    @app.post("/internal/maintenance")
    def scheduled():
        from .cloud_ops import maintain, backup_all
        return {"maintenance":maintain(store,config,provider), "backup":backup_all(store,config)}

    @app.get("/healthz")
    def health():
        if delivery and hasattr(app.state,'invitation_worker') and app.state.invitation_worker.done():
            raise HTTPException(503, 'Le relais d’invitations nécessite une intervention.')
        return {"status":"ok"}

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.api_route("/", methods=["GET", "HEAD"])
    def participant_home():
        return RedirectResponse("/participer", status_code=303)

    @app.get("/compte")
    @app.get("/confidentialite")
    @app.api_route("/participer", methods=["GET", "HEAD"])
    @app.get("/participer/espace")
    def landing():
        return HTMLResponse(public_html)

    @app.post('/participer/activer')
    async def activate(request: Request):
        if not direct_access:
            raise HTTPException(404, "Ressource introuvable.")
        rate('direct-invitation:'+(request.client.host if request.client else 'unknown'),20)
        value = await request.json()
        result = store.activate_invitation(value.get('token'),request.cookies.get(PARTICIPANT_COOKIE,''),qa_only=review_mode)
        response = JSONResponse({'url':'/etudes/'+result['study']+'/'})
        response.set_cookie(PARTICIPANT_COOKIE,result['cookie'],secure=True,httponly=True,samesite='lax',max_age=BROWSER_MAX_AGE if result['expires']==NO_EXPIRY else max(1,int(result['expires']-store.now())),path='/')
        return response

    @app.get('/participer/acces')
    @app.get('/participer/code')
    def shared_configuration(request: Request):
        if not shared:
            raise HTTPException(404, 'Accès indisponible.')
        browser = request.cookies.get(BROWSER_COOKIE, '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', browser):
            browser = secrets.token_urlsafe(32)
        public_config = shared.public_configuration(review_mode) if request.url.path == '/participer/acces' else {}
        response = JSONResponse(dict(site_key=shared.site_key,action=ACTION,cdata=shared.keyed(browser),**public_config))
        response.set_cookie(BROWSER_COOKIE,browser,secure=True,httponly=True,samesite='strict',max_age=BROWSER_MAX_AGE,path='/')
        return response

    @app.post('/participer/acces')
    @app.post('/participer/code')
    async def shared_join(request: Request):
        if not shared:
            raise HTTPException(404, 'Accès indisponible.')
        browser = request.cookies.get(BROWSER_COOKIE, '')
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', browser):
            raise HTTPException(403, 'Rechargez la page pour continuer.')
        shared.throttle(browser,request.client.host if request.client else 'unknown')
        value = await request.json()
        if not isinstance(value, dict):
            raise HTTPException(422, 'Document invalide.')
        # Neither client success nor knowing the shared code grants access.
        await run_in_threadpool(shared.verify,value.get('proof'),browser)
        if request.url.path == '/participer/acces':
            result = shared.join_public(value.get('campaign'),browser,request.cookies.get(PARTICIPANT_COOKIE,''),review_mode)
        else:
            result = shared.join(value.get('code'),browser,request.cookies.get(PARTICIPANT_COOKIE,''),review_mode)
        response = JSONResponse({'url':'/etudes/'+result['study']+'/'})
        response.set_cookie(PARTICIPANT_COOKIE,result['cookie'],secure=True,httponly=True,samesite='lax',max_age=BROWSER_MAX_AGE if result['expires']==NO_EXPIRY else max(1,int(result['expires']-store.now())),path='/')
        return response

    @app.post('/api/management/shared-campaigns')
    async def shared_create(request: Request):
        if not shared:
            raise HTTPException(409, 'La protection antibot doit être configurée avant ouverture.')
        value = shared.create(request.scope['chart_user']['sub'],await request.json(),review_mode)
        value['url'] = base+'/participer' + ('' if value['public_entry'] else '?acces=code')
        access = 'Aucun code ni compte à créer.' if value['public_entry'] else 'Saisissez le code : '+value['code']
        value['message'] = 'Bonjour,\n\nPour participer à l’étude, ouvrez '+value['url']+'\n'+access+'\n\nConservez le même navigateur pour retrouver votre progression. Votre accord sera demandé avant toute réponse.'
        return value

    @app.delete('/api/management/shared-campaigns/{identity}')
    def shared_close(identity: str, request: Request):
        if not shared:
            raise HTTPException(404, 'Accès indisponible.')
        return shared.close(request.scope['chart_user']['sub'],identity)

    @app.post('/participer/quitter')
    def participant_logout(request: Request):
        with store.db() as db:
            db.execute('DELETE FROM participant_logins WHERE hash=?',(store.digest(request.cookies.get(PARTICIPANT_COOKIE,'')),))
        response = JSONResponse({'logout_url':'/participer'})
        response.delete_cookie(PARTICIPANT_COOKIE,secure=True,httponly=True,samesite='lax',path='/')
        response.delete_cookie(BROWSER_COOKIE,secure=True,httponly=True,samesite='strict',path='/')
        return response

    @app.get("/assets/{name}")
    def asset(name):
        if name == "settings.js":
            return Response((web/"assets"/name).read_bytes(), media_type="text/javascript")
        if name not in public_assets:
            raise HTTPException(404, "Ressource introuvable.")
        return Response(public_assets[name], media_type="text/css" if name.endswith(".css") else "text/javascript")

    @app.get("/auth/login")
    def login(request: Request, next: str="/compte"):
        if auth_mode == "hosted_review":
            rate("oauth:"+(request.client.host if request.client else "unknown"), 30)
            verifier, nonce = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
            user = request.scope.get("chart_user")
            state = store.issue_oauth(dict(verifier=verifier, nonce=nonce, next=safe_next(next), expected_sub=user["sub"] if user else None))
            response = RedirectResponse(provider.authorization_url(state, verifier, nonce, base), status_code=303)
            response.set_cookie(STATE_COOKIE,state,secure=True,httponly=True,samesite="lax",max_age=600,path="/")
            return response
        return RedirectResponse("/compte?"+urlencode({"login":"1", "next":safe_next(next)}), status_code=303)

    @app.get("/auth/callback")
    def callback(request: Request, state: str="", code: str="", error: str=""):
        response = RedirectResponse("/compte?login=1&expired=1",status_code=303)
        if auth_mode == "hosted_review" and not error and code and state and secrets.compare_digest(state, request.cookies.get(STATE_COOKIE,"")):
            try:
                flow = store.consume_oauth(state)
                claims, tokens = provider.exchange(code, flow["verifier"], flow["nonce"], base)
                current = request.scope.get("chart_user")
                expected = flow.get("expected_sub") or (current["sub"] if current else None)
                if expected and claims["sub"] != expected:
                    raise HTTPException(403,"Utilisez votre compte actuel.")
                cookie = store.issue_login(claims,tokens)
                with store.db() as db:
                    db.execute("DELETE FROM logins WHERE hash=?", (store.digest(request.cookies.get(COOKIE,"")),))
                response = RedirectResponse(safe_next(flow.get("next")),status_code=303)
                response.set_cookie(COOKIE,cookie,secure=True,httponly=True,samesite="lax",max_age=3600,path="/")
            except HTTPException:
                # No provider details, tokens or code are exposed on recovery.
                pass
        response.delete_cookie(STATE_COOKIE,secure=True,httponly=True,samesite="lax",path="/")
        return response

    @app.get("/auth/email")
    def email_status(request: Request):
        if auth_mode not in ("email_otp", "email_otp_review"):
            return {"pending":False,"available":False}
        try:
            flow = store.email_flow(request.cookies.get(EMAIL_COOKIE, ""))
            return dict(pending=True, email=flow["email"], retry_after=max(0,int(flow["sent_at"]+60-store.now()+1)), expired=flow["expires"]<=store.now())
        except HTTPException:
            return {"pending":False}

    async def start_email(request, resend=False):
        if auth_mode not in ("email_otp", "email_otp_review"):
            raise HTTPException(409,"Utilisez la connexion disponible sur l’accueil.")
        value = await request.json()
        if not isinstance(value, dict):
            raise HTTPException(422, "Document JSON invalide.")
        old = request.cookies.get(EMAIL_COOKIE, "")
        if resend:
            saved = store.email_flow(old)
            email, next_url, expected_sub = saved["email"], saved["next"], saved.get("expected_sub")
        else:
            email = value.get("email", "")
            if not isinstance(email, str):
                raise HTTPException(422, "Vérifiez votre adresse email.")
            email = email.strip().lower()
            if len(email)>254 or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email):
                raise HTTPException(422, "Vérifiez votre adresse email.")
            next_url = safe_next(value.get("next"))
            user = request.scope.get("chart_user")
            expected_sub = user["sub"] if user else None
            if user and email != user["email"].lower():
                raise HTTPException(409, "Déconnectez-vous avant d’utiliser une autre adresse.")
        if auth_mode == "email_otp_review" and email not in review_recipients:
            raise HTTPException(403, "Cette adresse n’est pas autorisée pour cet accès privé. Contactez le responsable.")
        store.email_limit(email, request.client.host if request.client else "unknown")
        flow = await run_in_threadpool(provider.begin_email, email)
        token = store.save_email_flow(dict(flow, email=email, next=next_url, expected_sub=expected_sub), old)
        response = JSONResponse(dict(pending=True,email=email,retry_after=60))
        response.set_cookie(EMAIL_COOKIE,token,secure=True,httponly=True,samesite="strict",max_age=86400,path="/")
        return response

    @app.post("/auth/email/start")
    async def email_start(request: Request):
        return await start_email(request)

    @app.post("/auth/email/resend")
    async def email_resend(request: Request):
        return await start_email(request, True)

    @app.post("/auth/email/verify")
    async def email_verify(request: Request):
        if auth_mode not in ("email_otp", "email_otp_review"):
            raise HTTPException(409,"Utilisez la connexion disponible sur l’accueil.")
        value = await request.json()
        code = value.get("code", "")
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6,8}", code):
            raise HTTPException(422, "Saisissez le code reçu par email.")
        token = request.cookies.get(EMAIL_COOKIE, "")
        flow = store.email_flow(token, attempt=True)
        if auth_mode == "email_otp_review" and flow["email"] not in review_recipients:
            raise HTTPException(403, "Cette adresse n’est pas autorisée pour cet accès privé.")
        claims, tokens = await run_in_threadpool(provider.verify_email, flow, code)
        if flow.get("expected_sub") and flow["expected_sub"] != claims["sub"]:
            raise HTTPException(403, "Utilisez l’adresse de votre compte actuel.")
        current_user = request.scope.get("chart_user")
        if current_user and current_user["sub"] != claims["sub"]:
            raise HTTPException(403, "Déconnectez-vous avant d’utiliser un autre compte.")
        with store.db() as db:
            db.execute("DELETE FROM email_flows WHERE hash=?", (store.digest(token),))
            db.execute("DELETE FROM logins WHERE hash=?", (store.digest(request.cookies.get(COOKIE,"")),))
        cookie = store.issue_login(claims,tokens)
        response = JSONResponse({"url":flow["next"]})
        response.set_cookie(COOKIE,cookie,secure=True,httponly=True,samesite="lax",max_age=3600,path="/")
        response.delete_cookie(EMAIL_COOKIE,secure=True,httponly=True,samesite="strict",path="/")
        return response

    @app.get("/api/account")
    def account(request: Request):
        user=request.scope.get("chart_user")
        public_study = shared.public_target(review_mode) if shared else None
        if not user:
            return {"public_study":public_study,"authenticated":False,"auth_mode":auth_mode,"participant_access":direct_access,"shared_access":bool(shared),"persistent_experience":store.persistent_experience,"controller":config.get("research_controller", ""),"contact":config.get("research_contact", "")}
        with store.db() as db:
            studies=[dict(r) for r in db.execute("SELECT s.id,s.state,s.closes_at FROM studies s JOIN grants g ON g.study=s.id WHERE g.sub=? ORDER BY (s.state='open') DESC,s.created DESC",(user["sub"],))]
        return dict(public_study=public_study,authenticated=True,auth_mode=auth_mode,participant_access=direct_access,shared_access=bool(shared),persistent_experience=store.persistent_experience,shared_participant=user['sub'].startswith('shared-'),auth_kind=user.get('auth_kind','cognito'),email=user["email"],admin=user["admin"],recent=store.now()-user["authenticated_at"]<=300,csrf=user["csrf"],sessions=studies,controller=config.get('research_controller', ''),contact=config.get('research_contact', ''))

    @app.post("/auth/logout")
    def logout(request: Request):
        user=request.scope["chart_user"]
        tokens=store.decrypt(user["tokens"])
        with store.db() as db:
            db.execute("DELETE FROM logins WHERE hash=?",(user["hash"],))
        try:
            provider.logout(tokens)
            revoked=True
        except Exception:
            revoked=False
        response=JSONResponse({"logout_url":"/", "remote_revoked":revoked})
        response.delete_cookie(COOKIE,secure=True,httponly=True,samesite="lax",path="/")
        with store.db() as db:
            db.execute("DELETE FROM email_flows WHERE hash=?", (store.digest(request.cookies.get(EMAIL_COOKIE,"")),))
        response.delete_cookie(EMAIL_COOKIE,secure=True,httponly=True,samesite="strict",path="/")
        return response

    @app.post("/api/invitations/redeem")
    async def redeem(request: Request):
        user=request.scope["chart_user"]
        rate("invite:"+user["sub"],10)
        value=await request.json()
        token=value.get("code","")
        if not isinstance(token,str) or not 32 <= len(token) <= 128:
            raise HTTPException(422,"Vérifiez votre code d’invitation.")
        # QA invitations never recruit ordinary self-registered accounts.
        with store.db() as db:
            row=db.execute("SELECT s.kind FROM invitations i JOIN studies s ON s.id=i.study WHERE i.hash=?",(store.digest(token),)).fetchone()
        if row and row["kind"]=="qa" and not user.get("tester"):
            raise HTTPException(403,"Cette session n’est pas disponible.")
        study=store.redeem(user["sub"],token)
        return {"url":"/etudes/"+study+"/"}

    @app.delete("/api/account")
    async def delete_account(request: Request):
        user=request.scope["chart_user"]
        value=await request.json()
        if value.get("confirmation") != "SUPPRIMER":
            raise HTTPException(422,"Confirmez la suppression du compte.")
        if user["admin"]:
            raise HTTPException(409,"Transférez d’abord l’administration ; contactez le responsable pour supprimer ce compte.")
        from .cloud_ops import delete_subject
        await run_in_threadpool(delete_subject,store,config,provider,user["sub"],None)
        response=JSONResponse({"deleted":True})
        response.delete_cookie(COOKIE,secure=True,httponly=True,samesite="lax",path="/")
        if user.get('auth_kind') == 'invitation':
            response.delete_cookie(PARTICIPANT_COOKIE,secure=True,httponly=True,samesite='lax',path='/')
        return response

    @app.get("/admin/operations")
    def operations():
        return HTMLResponse((web/"operations.html").read_bytes())

    @app.get("/admin/assets/operations.js")
    def operations_asset():
        return Response((web/"assets/operations.js").read_bytes(),media_type="text/javascript")

    @app.get("/api/management")
    def management():
        catalog = read_json(root/'workbench'/'versions.json')
        versions = {v['id']: v for v in catalog['versions']}
        with store.db() as db:
            studies=[dict(r) for r in db.execute("SELECT * FROM studies ORDER BY created DESC")]
            invites=[dict(r) for r in db.execute("SELECT hash,study,expires,revoked,(redeemed_by IS NOT NULL) AS used FROM invitations ORDER BY expires DESC LIMIT 200")]
            direct=[dict(r) for r in db.execute("SELECT i.hash,p.study,p.email,i.expires,i.revoked,i.enabled,i.redeemed AS used FROM direct_invitations i JOIN participant_access p ON p.sub=i.sub WHERE p.sub NOT LIKE 'shared-%' ORDER BY i.expires DESC LIMIT 200")]
            emails = [delivery.status(r['id'], db) for r in db.execute('SELECT id FROM invitation_outbox ORDER BY created DESC LIMIT 200')] if delivery else []
        for study in studies:
            version = versions.get(study['id'], {})
            study.update(title=version.get('title'), archived=bool(version.get('archived', False)))
        return dict(shared_access=bool(shared),persistent_experience=store.persistent_experience,shared_campaigns=shared.list() if shared else [],studies=studies,invitations=invites,direct_invitations=direct,invitation_emails=emails,email_invitations=bool(delivery),participant_access=direct_access,review_mode=review_mode,controller=config.get("research_controller", ""),contact=config.get("research_contact", ""),retention_years=config.get("retention_years"))

    def invitation_relay():
        if not delivery:
            raise HTTPException(409, 'L’envoi des invitations n’est pas activé.')
        return delivery

    @app.post('/api/management/invitation-emails/preview')
    async def invitation_preview(request: Request):
        return invitation_relay().preview(request.scope['chart_user']['sub'], await request.json())

    @app.post('/api/management/invitation-emails/confirm')
    async def invitation_confirm(request: Request):
        return invitation_relay().confirm(request.scope['chart_user']['sub'], await request.json())

    @app.get('/api/management/invitation-emails/{identity}')
    def invitation_status(identity: str):
        return invitation_relay().status(identity)

    @app.post('/api/management/invitation-emails/{identity}/retry')
    def invitation_retry(identity: str, request: Request):
        return invitation_relay().retry(request.scope['chart_user']['sub'], identity)

    @app.post('/webhooks/invitations')
    async def invitation_webhook(request: Request):
        return invitation_relay().webhook(await request.body(), request.headers)

    @app.post('/api/management/direct-invitations')
    async def direct_invitation(request: Request):
        if not direct_access:
            raise HTTPException(409, "Les invitations directes ne sont pas activées.")
        value = await request.json()
        if type(value.get('days')) is not int or not 1 <= value['days'] <= 30:
            raise HTTPException(422, "Choisissez de 1 à 30 jours.")
        if review_mode and store.study(value.get('study'))['kind'] != 'qa':
            raise HTTPException(409, "Seuls les tests privés sont disponibles.")
        result = store.direct_invite(request.scope['chart_user']['sub'],value.get('study'),value.get('email'),store.now()+value['days']*86400)
        url = base+'/participer#invitation='+result.pop('token')
        contact=config.get('research_contact', '')
        support=("\n\nPour toute question, contactez le responsable de l’étude." if not contact else "\n\nPour toute question : "+contact)
        controller=config.get('research_controller', 'L’équipe de recherche')
        return dict(result,url=url,message="Bonjour,\n\nVous êtes invité(e) à une session d’évaluation de recettes. Pour consulter les informations et décider de participer, ouvrez ce lien personnel :\n\n"+url+"\n\nCe lien vous est réservé : ne le transférez pas. Aucun compte, mot de passe ou code n’est nécessaire."+support+"\n\nMerci,\n"+controller,sent=False)

    @app.delete('/api/management/direct-invitations/{identity}')
    def revoke_direct(identity: str,request: Request):
        store.revoke_direct_invitation(request.scope['chart_user']['sub'],identity)
        return {'revoked':True}

    @app.post("/api/management/studies/{study}/state")
    async def study_state(study: str, request: Request):
        value=await request.json()
        previous = store.study(study)
        if review_mode and previous["kind"] == "research" and value.get("state") == "open":
            raise HTTPException(409,"Seules les sessions de test peuvent être ouvertes dans cette version de revue.")
        store.set_study_state(request.scope["chart_user"]["sub"],study,value.get("state"),value.get("closes_at"),value.get("governance"))
        try:
            app.state.workbench.state.mount_study(study)
        except Exception:
            with store.db() as db:
                db.execute("UPDATE studies SET state=?,closes_at=?,governance=? WHERE id=?", (previous["state"],previous["closes_at"],previous["governance"],study))
                store.audit(db,request.scope["chart_user"]["sub"],"study_mount_failed",study)
            raise HTTPException(409,"Version non ouverte : vérification des artefacts ou de la gouvernance nécessaire.")
        return {"updated":True}

    @app.post("/api/management/invitations")
    async def invitation(request: Request):
        value=await request.json()
        if type(value.get("days")) is not int or not 1<=value["days"]<=30:
            raise HTTPException(422,"Choisissez de 1 à 30 jours.")
        token=store.invite(request.scope["chart_user"]["sub"],value.get("study"),time.time()+value["days"]*86400)
        return {"code":token, "url":base+"/compte#invitation="+token}

    @app.delete("/api/management/invitations/{identity}")
    def revoke_invitation(identity: str, request: Request):
        with store.db() as db:
            db.execute("UPDATE invitations SET revoked=1 WHERE hash=?",(identity,))
            store.audit(db,request.scope["chart_user"]["sub"],"invite_revoked",identity)
        return {"revoked":True}

    @app.post("/api/management/backup")
    def backup(request: Request):
        from .cloud_ops import backup_all
        return backup_all(store,config)

    @app.post("/api/management/maintenance")
    def maintenance(request: Request):
        from .cloud_ops import maintain
        return maintain(store,config,provider)

    from .workbench import create_workbench
    workbench=create_workbench(root/"workbench",Path(config["baseline"]),Path(config["verification"]),config["secret"],seed_pool=Path(config["seed_pool"]),cloud=store)
    app.state.workbench=workbench
    # Mounted last: protected operational routes and account routes own the public surface.
    app.mount("/",workbench)
    return app


def load_config(path):
    config=read_json(path)
    aws=boto3.client("secretsmanager",region_name=config["region"])
    config["secret"]=aws.get_secret_value(SecretId=config["secret_arn"])["SecretString"]
    if config.get('shared_access'):
        config['turnstile_secret']=aws.get_secret_value(SecretId=config['shared_access']['secret_arn'])['SecretString']
    if config.get('invitation_delivery'):
        config['invitation_webhook_secret']=json.loads(aws.get_secret_value(
            SecretId=config['invitation_delivery']['webhook_secret_arn'])['SecretString'])['signing_secret']
    client=boto3.client("cognito-idp",region_name=config["region"]).describe_user_pool_client(UserPoolId=config["pool"],ClientId=config["client"])
    config["client_secret"]=client["UserPoolClient"]["ClientSecret"]
    return config


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--config",type=Path,required=True)
    parser.add_argument("--port",type=int,default=8080)
    args=parser.parse_args()
    uvicorn.run(create_cloud(load_config(args.config)),host="0.0.0.0",port=args.port,access_log=False,proxy_headers=True,forwarded_allow_ips="127.0.0.1")


if __name__=="__main__":
    main()
