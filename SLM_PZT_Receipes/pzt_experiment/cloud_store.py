"""Private identity/access ledger. No identity is stored in scientific exports."""
from __future__ import annotations

from .collection_policy import indefinite_qa

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi import HTTPException


class CloudStore:
    def __init__(self, root: Path, secret: str, now=time.time):
        import base64
        self.root, self.now = root, now
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "identity.sqlite3"
        self.secret = secret.encode()
        self.cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(self.secret).digest()))
        self.lock = threading.RLock()
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS accounts(sub TEXT PRIMARY KEY, username TEXT NOT NULL, email TEXT NOT NULL, last_seen REAL NOT NULL, deleting INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS logins(hash TEXT PRIMARY KEY, sub TEXT NOT NULL, tokens TEXT NOT NULL, expires REAL NOT NULL, csrf TEXT NOT NULL, mfa_verified INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS oauth(hash TEXT PRIMARY KEY, payload TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS studies(id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, closes_at TEXT, governance TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS direction_cohorts(study TEXT PRIMARY KEY REFERENCES studies(id), campaign TEXT NOT NULL UNIQUE, predecessor TEXT UNIQUE REFERENCES studies(id));
            CREATE TABLE IF NOT EXISTS study_successors(source TEXT PRIMARY KEY REFERENCES studies(id), successor TEXT NOT NULL UNIQUE REFERENCES studies(id));
            CREATE TABLE IF NOT EXISTS invitations(hash TEXT PRIMARY KEY, study TEXT NOT NULL, expires REAL NOT NULL, redeemed_by TEXT, revoked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS grants(sub TEXT NOT NULL, study TEXT NOT NULL, PRIMARY KEY(sub,study));
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS deletions(id TEXT PRIMARY KEY, payload TEXT NOT NULL, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS bootstrap(id INTEGER PRIMARY KEY CHECK(id=1), sub TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS admin_mfa(sub TEXT PRIMARY KEY, secret TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0, last_counter INTEGER NOT NULL DEFAULT -1);
            CREATE TABLE IF NOT EXISTS email_flows(hash TEXT PRIMARY KEY, payload TEXT NOT NULL, sent_at REAL NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS email_limits(key TEXT NOT NULL, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS participant_access(sub TEXT PRIMARY KEY REFERENCES accounts(sub), study TEXT NOT NULL REFERENCES studies(id), email TEXT NOT NULL, UNIQUE(study,email));
            CREATE TABLE IF NOT EXISTS direct_invitations(hash TEXT PRIMARY KEY, sub TEXT NOT NULL REFERENCES participant_access(sub) ON DELETE CASCADE, expires REAL NOT NULL, redeemed INTEGER NOT NULL DEFAULT 0, revoked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS participant_logins(hash TEXT PRIMARY KEY, sub TEXT NOT NULL REFERENCES participant_access(sub) ON DELETE CASCADE, invitation TEXT NOT NULL REFERENCES direct_invitations(hash) ON DELETE CASCADE, expires REAL NOT NULL, csrf TEXT NOT NULL, authenticated_at REAL NOT NULL);
            """)
            if "identity_kind" not in {r[1] for r in db.execute("PRAGMA table_info(accounts)")}:
                db.execute("ALTER TABLE accounts ADD COLUMN identity_kind TEXT NOT NULL DEFAULT 'cognito'")
            if "authenticated_at" not in {r[1] for r in db.execute("PRAGMA table_info(logins)")}:
                db.execute("ALTER TABLE logins ADD COLUMN authenticated_at REAL NOT NULL DEFAULT 0")
            if "enabled" not in {r[1] for r in db.execute("PRAGMA table_info(direct_invitations)")}:
                db.execute("ALTER TABLE direct_invitations ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        with self.lock:
            conn = sqlite3.connect(self.path, timeout=30)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    @staticmethod
    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def encrypt(self, value):
        return self.cipher.encrypt(json.dumps(value).encode()).decode()

    def decrypt(self, value):
        return json.loads(self.cipher.decrypt(value.encode()))

    def token(self, sub, study):
        # A verified same-protocol amendment preserves the participant token lineage.
        seen = set()
        with self.db() as db:
            while True:
                if study in seen: raise ValueError("Cyclic study lineage")
                seen.add(study)
                row = db.execute("SELECT source FROM study_successors WHERE successor=?", (study,)).fetchone()
                if not row: break
                study = row[0]
        return hmac.new(self.secret, json.dumps([sub, study]).encode(), hashlib.sha256).hexdigest()

    def audit(self, db, actor, action, target=""):
        db.execute("INSERT INTO audit(at,actor,action,target) VALUES(?,?,?,?)", (self.now(), self.digest(actor), action, target))

    def issue_oauth(self, payload):
        state = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("DELETE FROM oauth WHERE expires<?", (self.now(),))
            db.execute("INSERT INTO oauth VALUES(?,?,?)", (self.digest(state), self.encrypt(payload), self.now()+600))
        return state

    def consume_oauth(self, state):
        with self.db() as db:
            row = db.execute("SELECT * FROM oauth WHERE hash=? AND expires>?", (self.digest(state), self.now())).fetchone()
            db.execute("DELETE FROM oauth WHERE hash=?", (self.digest(state),))
        if not row:
            raise HTTPException(400, "Connexion expirée. Recommencez.")
        return self.decrypt(row["payload"])

    def issue_login(self, claims, tokens):
        cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.db() as db:
            existing = db.execute("SELECT deleting FROM accounts WHERE sub=?", (claims["sub"],)).fetchone()
            if existing and existing["deleting"]:
                raise HTTPException(403, "La suppression du compte est en cours.")
            db.execute("INSERT INTO accounts(sub,username,email,last_seen) VALUES(?,?,?,?) ON CONFLICT(sub) DO UPDATE SET last_seen=excluded.last_seen", (claims["sub"], claims["cognito:username"], claims["email"], self.now()))
            db.execute("INSERT INTO logins(hash,sub,tokens,expires,csrf,authenticated_at) VALUES(?,?,?,?,?,?)", (self.digest(cookie), claims["sub"], self.encrypt(tokens), min(float(claims["exp"]), self.now()+3600), csrf, float(claims.get("auth_time", self.now()))))
            self.audit(db, claims["sub"], "login")
        return cookie

    def login(self, cookie):
        with self.db() as db:
            row = db.execute("SELECT l.*,a.username,a.email FROM logins l JOIN accounts a ON a.sub=l.sub WHERE l.hash=? AND l.expires>? AND a.deleting=0", (self.digest(cookie), self.now())).fetchone()
            if row:
                db.execute("UPDATE accounts SET last_seen=? WHERE sub=?", (self.now(), row["sub"]))
        if not row:
            raise HTTPException(401, "Connectez-vous pour continuer.")
        return dict(row)

    def register_study(self, study, kind="qa"):
        if kind not in ("qa", "research"):
            raise ValueError("Invalid study kind")
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO studies VALUES(?,?,?,NULL,?,?)", (study, kind, "draft", "{}", self.now()))

    def study(self, study):
        with self.db() as db:
            row = db.execute("SELECT * FROM studies WHERE id=?", (study,)).fetchone()
        if not row:
            raise HTTPException(404, "Session introuvable.")
        return dict(row)

    def permitted(self, sub, study):
        row = self.study(study)
        if row["state"] != "open" or (row["closes_at"] and datetime.fromisoformat(row["closes_at"]).timestamp() <= self.now()):
            raise HTTPException(403, "Cette session n’est pas disponible.")
        with self.db() as db:
            if not db.execute("SELECT 1 FROM grants WHERE sub=? AND study=?", (sub, study)).fetchone():
                raise HTTPException(403, "Une invitation est nécessaire.")
        return row

    def invite(self, actor, study, expires):
        row = self.study(study)
        if row["state"] != "open":
            raise HTTPException(409, "Ouvrez la session avant de créer une invitation.")
        if not self.now() < expires <= self.now()+30*86400:
            raise HTTPException(422, "L’invitation doit expirer dans les trente jours.")
        token = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("INSERT INTO invitations VALUES(?,?,?,NULL,0)", (self.digest(token), study, expires))
            self.audit(db, actor, "invite_created", study)
        return token

    def direct_invite(self, actor, study, email, expires, pending=False, connection=None):
        """Admin-addressed bearer access, never proof of email ownership or an admin role."""
        if not isinstance(email, str):
            raise HTTPException(422, "Vérifiez l’adresse email du destinataire.")
        email = email.strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email):
            raise HTTPException(422, "Vérifiez l’adresse email du destinataire.")
        if not self.now() < expires <= self.now()+30*86400:
            raise HTTPException(422, "Choisissez une validité de 1 à 30 jours.")
        token = secrets.token_urlsafe(32)
        with (self.db() if connection is None else nullcontext(connection)) as db:
            row = db.execute("SELECT * FROM studies WHERE id=?", (study,)).fetchone()
            if not row or row["state"] != "open" or (row["closes_at"] and datetime.fromisoformat(row["closes_at"]).timestamp() <= self.now()):
                raise HTTPException(409, "Cette session n’est pas ouverte.")
            if row["closes_at"]:
                expires = min(expires, datetime.fromisoformat(row["closes_at"]).timestamp())
            participant = db.execute("SELECT sub FROM participant_access WHERE study=? AND email=?", (study,email)).fetchone()
            renewed = participant is not None
            sub = participant["sub"] if participant else "invited-"+secrets.token_hex(24)
            if not participant:
                # Deliberately separate from a Cognito account with the same email.
                db.execute("INSERT INTO accounts(sub,username,email,last_seen,identity_kind) VALUES(?,?,?,?,'invitation')", (sub,sub,email,self.now()))
                db.execute("INSERT INTO participant_access VALUES(?,?,?)", (sub,study,email))
            elif db.execute("SELECT deleting FROM accounts WHERE sub=?", (sub,)).fetchone()[0]:
                raise HTTPException(409, "La suppression de cette participation est en cours.")
            if not pending:
                db.execute("UPDATE direct_invitations SET revoked=1 WHERE sub=?", (sub,))
                db.execute("DELETE FROM participant_logins WHERE sub=?", (sub,))
            db.execute("INSERT INTO direct_invitations(hash,sub,expires,enabled) VALUES(?,?,?,?)", (self.digest(token),sub,expires,int(not pending)))
            self.audit(db,actor,"direct_invitation_pending" if pending else "direct_invitation_renewed" if renewed else "direct_invitation_created",study)
        return dict(token=token,email=email,expires=expires,renewed=renewed)

    def activate_invitation(self, token, current_cookie="", qa_only=False):
        """Consume only on explicit POST. Atomic against replay/concurrent redemption."""
        if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",token):
            raise HTTPException(403, "Ce lien n’est plus disponible. Demandez une nouvelle invitation au responsable.")
        with self.db() as db:
            row = db.execute("SELECT i.*,p.study,a.deleting FROM direct_invitations i JOIN participant_access p ON p.sub=i.sub JOIN accounts a ON a.sub=p.sub WHERE i.hash=?", (self.digest(token),)).fetchone()
            if not row or row["revoked"] or not row["enabled"] or row["expires"] <= self.now() or row["deleting"]:
                raise HTTPException(403, "Ce lien n’est plus disponible. Demandez une nouvelle invitation au responsable.")
            study = db.execute("SELECT * FROM studies WHERE id=?", (row["study"],)).fetchone()
            if qa_only and study["kind"] != "qa":
                raise HTTPException(403, "Cette session n’est pas disponible.")
            if study["state"] != "open" or (study["closes_at"] and datetime.fromisoformat(study["closes_at"]).timestamp() <= self.now()):
                raise HTTPException(403, "Cette session n’est pas disponible.")
            existing = db.execute("SELECT * FROM participant_logins WHERE hash=? AND invitation=? AND expires>?", (self.digest(current_cookie),row["hash"],self.now())).fetchone()
            if row["redeemed"]:
                if existing:
                    return dict(cookie=current_cookie,study=row["study"],expires=existing["expires"])
                # The personal link is the recovery credential. Reopening it on
                # another browser rotates the login, but keeps the same subject
                # and therefore the same experiment session and responses.
                db.execute("DELETE FROM participant_logins WHERE sub=?", (row["sub"],))
            cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            expires = self.now()+7*86400
            if study["closes_at"]:
                expires = min(expires, datetime.fromisoformat(study["closes_at"]).timestamp())
            db.execute("UPDATE direct_invitations SET redeemed=1 WHERE hash=?", (row["hash"],))
            db.execute("INSERT OR IGNORE INTO grants VALUES(?,?)", (row["sub"],row["study"]))
            db.execute("INSERT INTO participant_logins VALUES(?,?,?,?,?,?)", (self.digest(cookie),row["sub"],row["hash"],expires,csrf,self.now()))
            self.audit(db,row["sub"],"direct_invitation_resumed" if row["redeemed"] else "direct_invitation_activated",row["study"])
        return dict(cookie=cookie,study=row["study"],expires=expires)

    def participant_identity(self, cookie):
        with self.db() as db:
            row = db.execute("SELECT l.*,p.study,a.email,a.username FROM participant_logins l JOIN participant_access p ON p.sub=l.sub JOIN accounts a ON a.sub=l.sub JOIN direct_invitations i ON i.hash=l.invitation WHERE l.hash=? AND (l.expires>? OR l.expires=-1) AND a.deleting=0 AND a.identity_kind='invitation' AND i.revoked=0 AND i.redeemed=1", (self.digest(cookie),self.now())).fetchone()
            if not row:
                raise HTTPException(401, "Ouvrez votre invitation ou contactez le responsable pour reprendre.")
            db.execute("UPDATE accounts SET last_seen=? WHERE sub=?", (self.now(),row["sub"]))
        return dict(row,admin=False,tester=True,auth_kind="invitation")

    def revoke_direct_invitation(self, actor, identity):
        with self.db() as db:
            db.execute("UPDATE direct_invitations SET revoked=1 WHERE hash=?", (identity,))
            db.execute("DELETE FROM participant_logins WHERE invitation=?", (identity,))
            self.audit(db,actor,"direct_invitation_revoked",identity)

    def redeem(self, sub, token):
        with self.db() as db:
            row = db.execute("SELECT * FROM invitations WHERE hash=? AND expires>? AND revoked=0", (self.digest(token), self.now())).fetchone()
            if not row or row["redeemed_by"] is not None:
                raise HTTPException(403, "Invitation invalide ou déjà utilisée.")
            study = db.execute("SELECT * FROM studies WHERE id=?", (row["study"],)).fetchone()
            if study["state"] != "open" or (study["closes_at"] and datetime.fromisoformat(study["closes_at"]).timestamp() <= self.now()):
                raise HTTPException(403, "Cette session n’est pas disponible.")
            db.execute("UPDATE invitations SET redeemed_by=? WHERE hash=?", (sub, row["hash"]))
            db.execute("INSERT OR IGNORE INTO grants VALUES(?,?)", (sub, row["study"]))
            self.audit(db, sub, "invite_redeemed", row["study"])
        return row["study"]

    def set_study_state(self, actor, study, state, closes_at=None, governance=None):
        row = self.study(study)
        if state not in ("open", "closed"):
            raise HTTPException(422, "État non pris en charge.")
        governance = governance or {}
        if state == "open":
            try:
                if closes_at is None and indefinite_qa(row["kind"], getattr(self, "persistent_experience", False)):
                    pass
                else:
                    closing = datetime.fromisoformat(closes_at)
                    if not closing.tzinfo or not self.now() < closing.timestamp() <= self.now()+366*86400:
                        raise ValueError()
            except (ValueError, TypeError):
                raise HTTPException(422, "Une clôture future avec fuseau horaire est obligatoire (un an maximum).")
            if row["kind"] == "research":
                required = ("controller", "contact", "consent_text", "ethics_review", "corpus_rights_review", "lawful_basis", "retention_justification")
                if governance.get("approved") is not True or any(not isinstance(governance.get(k), str) or len(governance[k].strip()) < 5 for k in required):
                    raise HTTPException(409, "Gouvernance et références des validations manquantes : collecte réelle fermée.")
                if governance.get("retention_years") != 3:
                    raise HTTPException(422, "La politique convenue est de trois ans après clôture.")
        else:
            closes_at = row["closes_at"] or datetime.fromtimestamp(self.now(), timezone.utc).isoformat()
            governance = json.loads(row["governance"])
        with self.db() as db:
            if row["state"] != "draft" and state == "open":
                raise HTTPException(409, "Une version ouverte ou clôturée ne peut pas être réinitialisée.")
            db.execute("UPDATE studies SET state=?,closes_at=?,governance=? WHERE id=?", (state, closes_at, json.dumps(governance), study))
            self.audit(db, actor, "study_"+state, study)

    def study_token(self, request, study):
        user = request.scope.get("chart_user")
        if not user:
            raise HTTPException(401, "Connectez-vous pour continuer.")
        return self.token(user["sub"], study)

    def require_admin(self, request):
        user = request.scope.get("chart_user") or {}
        if not user.get("admin"):
            raise HTTPException(403, "Accès réservé à l’administration.")
        return user

    def require_recent(self, request):
        user = self.require_admin(request)
        if self.now() - user.get("authenticated_at", 0) > 300:
            raise HTTPException(428, "Confirmez à nouveau votre connexion par email, puis réessayez cette opération.")
        return user

    def email_limit(self, email, address):
        with self.db() as db:
            now = self.now()
            db.execute("DELETE FROM email_limits WHERE at<?", (now-3600,))
            for key, limit in (("email:"+self.digest(email),10),("ip:"+self.digest(address),30)):
                if db.execute("SELECT count(*) FROM email_limits WHERE key=?", (key,)).fetchone()[0] >= limit:
                    raise HTTPException(429, "Trop d’envois. Patientez avant de réessayer.")
            key = "email:"+self.digest(email)
            if db.execute("SELECT 1 FROM email_limits WHERE key=? AND at>?", (key, now-60)).fetchone():
                raise HTTPException(429, "Patientez une minute avant de demander un nouveau code.")
            db.executemany("INSERT INTO email_limits VALUES(?,?)", [("email:"+self.digest(email),now),("ip:"+self.digest(address),now)])

    def save_email_flow(self, payload, previous=""):
        token = secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("DELETE FROM email_flows WHERE sent_at<? OR hash=?", (self.now()-86400,self.digest(previous)))
            db.execute("INSERT INTO email_flows VALUES(?,?,?,?,0)", (self.digest(token), self.encrypt(payload), self.now(), self.now()+900))
        return token

    def email_flow(self, token, attempt=False):
        with self.db() as db:
            row = db.execute("SELECT * FROM email_flows WHERE hash=? AND sent_at>?", (self.digest(token),self.now()-86400)).fetchone()
            if not row:
                raise HTTPException(400, "Demandez un nouveau code pour continuer.")
            if attempt:
                if row["expires"] <= self.now() or row["attempts"] >= 5:
                    raise HTTPException(400, "Ce code a expiré. Demandez un nouveau code.")
                db.execute("UPDATE email_flows SET attempts=attempts+1 WHERE hash=?", (row["hash"],))
        return dict(self.decrypt(row["payload"]), sent_at=row["sent_at"], expires=row["expires"])
