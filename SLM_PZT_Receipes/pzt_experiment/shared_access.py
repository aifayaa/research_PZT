"""Campaign admission: explicit public entry or shared code, verified Turnstile.

No email, external identity provisioning or consent is implied by admission.
"""
import hashlib
import hmac
import re
import secrets
from datetime import datetime

import httpx
from fastapi import HTTPException

BROWSER_COOKIE = '__Host-chart_admission'
ACTION = 'chart_join'
# Explicit storage sentinels: -1 = no expiry, 0 capacity = no admission ceiling.
NO_EXPIRY = -1
BROWSER_MAX_AGE = 400 * 86400


class SharedAccess:
    def __init__(self, store, config):
        self.store = store
        self.config = config
        settings = config.get('shared_access', {})
        self.site_key = settings.get('site_key', '')
        self.secret = config.get('turnstile_secret', '')
        self.hostname = settings.get('hostname', '')
        if not all(isinstance(v, str) and v for v in (self.site_key, self.secret, self.hostname)):
            raise ValueError('Shared access requires Turnstile site key, server secret and hostname')
        if not config.get('local_test') and any(v.startswith(('1x0000000000', '2x0000000000', '3x0000000000')) for v in (self.site_key, self.secret)):
            raise ValueError('Turnstile test keys are forbidden outside local tests')
        with store.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS shared_campaigns(
              id TEXT PRIMARY KEY,study TEXT NOT NULL REFERENCES studies(id),
              code_hash TEXT NOT NULL UNIQUE,expires REAL NOT NULL,enabled INTEGER NOT NULL,
              capacity INTEGER NOT NULL,created REAL NOT NULL,admitted INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS shared_members(
              campaign TEXT NOT NULL REFERENCES shared_campaigns(id),
              browser_hash TEXT NOT NULL,sub TEXT NOT NULL REFERENCES participant_access(sub) ON DELETE CASCADE,
              PRIMARY KEY(campaign,browser_hash));
            CREATE TABLE IF NOT EXISTS shared_limits(key TEXT NOT NULL,at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS shared_limits_key_at ON shared_limits(key,at);
            CREATE TABLE IF NOT EXISTS shared_proofs(hash TEXT PRIMARY KEY,expires REAL NOT NULL);
            ''')
            if 'admitted' not in {r[1] for r in db.execute('PRAGMA table_info(shared_campaigns)')}:
                db.execute('ALTER TABLE shared_campaigns ADD COLUMN admitted INTEGER NOT NULL DEFAULT 0')
                db.execute('UPDATE shared_campaigns SET admitted=(SELECT count(*) FROM shared_members WHERE campaign=shared_campaigns.id)')
            if 'public_entry' not in {r[1] for r in db.execute('PRAGMA table_info(shared_campaigns)')}:
                db.execute('ALTER TABLE shared_campaigns ADD COLUMN public_entry INTEGER NOT NULL DEFAULT 0 CHECK(public_entry IN (0,1))')

    def keyed(self, value):
        return hmac.new(self.store.secret, ('shared-access:'+value).encode(), hashlib.sha256).hexdigest()

    def normalize(self, code):
        if not isinstance(code, str) or len(code) > 64:
            raise HTTPException(403, 'Accès indisponible. Contactez le responsable de l’étude.')
        value = code.strip().upper()
        if not re.fullmatch(r'[A-Z0-9-]{8,32}', value):
            raise HTTPException(403, 'Accès indisponible. Contactez le responsable de l’étude.')
        return value

    def create(self, actor, value, qa_only):
        if not isinstance(value, dict) or 'days' not in value or 'capacity' not in value:
            raise HTTPException(422, 'Précisez la durée et le nombre d’accès, ou choisissez sans limite.')
        if value['days'] is not None and (type(value['days']) is not int or not 1 <= value['days'] <= 30):
            raise HTTPException(422, 'Durée invalide.')
        if value['capacity'] is not None and (type(value['capacity']) is not int or not 1 <= value['capacity'] <= 10000):
            raise HTTPException(422, 'Nombre d’accès invalide.')
        public_entry = value.get('public_entry', False)
        if type(public_entry) is not bool:
            raise HTTPException(422, 'Mode d’accès invalide.')
        # Generated once, never logged or returned in subsequent listings.
        code = '-'.join(''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(4)) for _ in range(3))
        sid = value.get('study')
        if not isinstance(sid, str):
            raise HTTPException(422, 'Choisissez une session.')
        with self.store.db() as db:
            study = db.execute('SELECT * FROM studies WHERE id=?', (sid,)).fetchone()
            self.open_study(study, qa_only)
            expires = self.store.now()+value['days']*86400 if value['days'] is not None else NO_EXPIRY
            if study['closes_at']:
                closing = datetime.fromisoformat(study['closes_at']).timestamp()
                expires = min(expires, closing) if expires != NO_EXPIRY else closing
            capacity = value['capacity'] if value['capacity'] is not None else 0
            if public_entry and db.execute('SELECT 1 FROM shared_campaigns WHERE public_entry=1 AND enabled=1 AND study!=?', (sid,)).fetchone():
                raise HTTPException(409, 'Fermez l’autre campagne publique avant d’en ouvrir une nouvelle.')
            # Rotation closes admissions without revoking existing participant sessions.
            db.execute('UPDATE shared_campaigns SET enabled=0 WHERE study=?', (sid,))
            identity = secrets.token_hex(16)
            db.execute('INSERT INTO shared_campaigns(id,study,code_hash,expires,enabled,capacity,created) VALUES(?,?,?,?,1,?,?)', (identity,sid,self.keyed(code),expires,capacity,self.store.now()))
            db.execute('UPDATE shared_campaigns SET public_entry=? WHERE id=?', (int(public_entry),identity))
            self.store.audit(db,actor,'shared_campaign_created',identity)
        result = dict(id=identity,study=sid,expires=expires,capacity=capacity,public_entry=public_entry)
        if not public_entry:
            result['code'] = code
        return result

    def list(self):
        with self.store.db() as db:
            return [dict(r) for r in db.execute('SELECT c.id,c.study,c.expires,c.enabled,c.capacity,c.admitted,c.public_entry FROM shared_campaigns c ORDER BY c.created DESC LIMIT 200')]

    def close(self, actor, identity):
        with self.store.db() as db:
            if not db.execute('UPDATE shared_campaigns SET enabled=0 WHERE id=?', (identity,)).rowcount:
                raise HTTPException(404, 'Accès introuvable.')
            self.store.audit(db,actor,'shared_campaign_closed',identity)
        return {'closed':True}

    def throttle(self, browser, peer):
        now = self.store.now()
        # Durable across worker processes/restarts. Broad IP budget permits shared campus NAT.
        budgets = [(self.keyed('browser:'+browser),10), (self.keyed('peer:'+peer),600), ('all',3000)]
        with self.store.db() as db:
            db.execute('DELETE FROM shared_limits WHERE at<=?', (now-600,))
            for key, limit in budgets:
                if db.execute('SELECT count(*) FROM shared_limits WHERE key=?', (key,)).fetchone()[0] >= limit:
                    raise HTTPException(429, 'Trop de tentatives. Réessayez dans quelques minutes.')
            db.executemany('INSERT INTO shared_limits VALUES(?,?)', [(k,now) for k,_ in budgets])

    def verify(self, token, browser):
        if not isinstance(token, str) or not 1 <= len(token) <= 2048:
            raise HTTPException(403, 'La vérification antibot est nécessaire.')
        with self.store.db() as db:
            db.execute('DELETE FROM shared_proofs WHERE expires<=?', (self.store.now(),))
            key = self.store.digest(token)
            if db.execute('SELECT 1 FROM shared_proofs WHERE hash=?', (key,)).fetchone():
                raise HTTPException(403, 'Recommencez la vérification antibot.')
            db.execute('INSERT INTO shared_proofs VALUES(?,?)', (key,self.store.now()+600))
        try:
            response = httpx.post('https://challenges.cloudflare.com/turnstile/v0/siteverify',
                                  data={'secret':self.secret,'response':token}, timeout=5)
            response.raise_for_status()
            proof = response.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, 'Vérification antibot indisponible. Réessayez plus tard.') from None
        if not isinstance(proof, dict) or proof.get('success') is not True or proof.get('hostname') != self.hostname or proof.get('action') != ACTION or proof.get('cdata') != self.keyed(browser):
            raise HTTPException(403, 'La vérification antibot a échoué. Recommencez.')

    def open_study(self, study, qa_only):
        if not study or study['state'] != 'open' or (study['closes_at'] and datetime.fromisoformat(study['closes_at']).timestamp() <= self.store.now()) or (qa_only and study['kind'] != 'qa'):
            raise HTTPException(403, 'Accès indisponible. Contactez le responsable de l’étude.')

    def public_campaign(self, db, qa_only, expected_id=None):
        campaigns = db.execute('SELECT * FROM shared_campaigns WHERE public_entry=1 AND enabled=1').fetchall()
        # Never guess a campaign or open a private study implicitly.
        if len(campaigns) != 1:
            raise HTTPException(403, 'Aucune campagne publique unique n’est disponible. Contactez le responsable.')
        campaign = campaigns[0]
        if expected_id is not None and campaign['id'] != expected_id:
            raise HTTPException(403, 'La campagne a changé. Rechargez la page avant de continuer.')
        if campaign['expires'] != NO_EXPIRY and campaign['expires'] <= self.store.now():
            raise HTTPException(403, 'Les nouvelles participations sont fermées.')
        self.open_study(db.execute('SELECT * FROM studies WHERE id=?', (campaign['study'],)).fetchone(), qa_only)
        return campaign

    def public_target(self, qa_only):
        """Admission target for the portal; closed admissions do not hide resumption."""
        with self.store.db() as db:
            campaigns = db.execute('SELECT * FROM shared_campaigns WHERE public_entry=1 AND enabled=1').fetchall()
            if len(campaigns) > 1:
                raise HTTPException(409, 'Plusieurs campagnes publiques sont ouvertes. Contactez le responsable.')
            if not campaigns:
                return None
            campaign = campaigns[0]
            study = db.execute('SELECT * FROM studies WHERE id=?', (campaign['study'],)).fetchone()
            if not study or study['state'] != 'open' or (campaign['expires'] != NO_EXPIRY and campaign['expires'] <= self.store.now()):
                return None
            self.open_study(study, qa_only)
            return study['id']

    def public_configuration(self, qa_only):
        with self.store.db() as db:
            return {'campaign': self.public_campaign(db, qa_only)['id']}

    def join_public(self, campaign_id, browser, current_cookie, qa_only):
        if not isinstance(campaign_id, str) or not re.fullmatch(r'[a-f0-9]{32}', campaign_id):
            raise HTTPException(403, 'Rechargez la page pour continuer.')
        return self._join(browser, current_cookie, qa_only, public_id=campaign_id)

    def join(self, code, browser, current_cookie, qa_only):
        return self._join(browser, current_cookie, qa_only, code_hash=self.keyed(self.normalize(code)))

    def _join(self, browser, current_cookie, qa_only, *, public_id=None, code_hash=None):
        with self.store.db() as db:
            campaign = (self.public_campaign(db, qa_only, public_id) if public_id is not None
                        else db.execute('SELECT * FROM shared_campaigns WHERE code_hash=?', (code_hash,)).fetchone())
            if not campaign or not campaign['enabled'] or (campaign['expires'] != NO_EXPIRY and campaign['expires'] <= self.store.now()):
                raise HTTPException(403, 'Accès indisponible. Contactez le responsable de l’étude.')
            study = db.execute('SELECT * FROM studies WHERE id=?', (campaign['study'],)).fetchone()
            self.open_study(study,qa_only)
            # Existing browser identity survives campaign rotation and lost participant cookie.
            member = db.execute('SELECT m.sub FROM shared_members m JOIN shared_campaigns c ON c.id=m.campaign JOIN accounts a ON a.sub=m.sub WHERE c.study=? AND m.browser_hash=? AND a.deleting=0', (study['id'],self.keyed(browser))).fetchone()
            # A returning browser stays in its original public research cohort.
            if not member and public_id is not None:
                prior = db.execute(
                    "SELECT m.sub,c.study FROM direction_cohorts n JOIN direction_cohorts p ON p.study=n.predecessor "
                    "JOIN shared_campaigns c ON c.id=p.campaign JOIN shared_members m ON m.campaign=c.id "
                    "JOIN accounts a ON a.sub=m.sub WHERE n.campaign=? AND m.browser_hash=? AND a.deleting=0",
                    (public_id, self.keyed(browser)),
                ).fetchone()
                if prior:
                    member = prior
                    study = db.execute("SELECT * FROM studies WHERE id=?", (prior["study"],)).fetchone()
                    self.open_study(study, qa_only)
            if member:
                sub = member['sub']
                invitation = db.execute('SELECT hash FROM direct_invitations WHERE sub=? AND redeemed=1 AND revoked=0 AND enabled=1', (sub,)).fetchone()
                if not invitation:
                    raise HTTPException(403, 'Cet accès a été retiré. Contactez le responsable.')
                invite_hash = invitation['hash']
            else:
                if campaign['capacity'] and campaign['admitted'] >= campaign['capacity']:
                    raise HTTPException(403, 'Accès indisponible. Contactez le responsable de l’étude.')
                sub = 'shared-'+secrets.token_hex(24)
                db.execute("INSERT INTO accounts(sub,username,email,last_seen,identity_kind) VALUES(?,?,?,?,'invitation')", (sub,sub,'',self.store.now()))
                # Internal key, not an address and never sent to an email provider.
                db.execute('INSERT INTO participant_access VALUES(?,?,?)', (sub,study['id'],sub))
                invite_hash = self.store.digest(secrets.token_urlsafe(32))
                db.execute('INSERT INTO direct_invitations(hash,sub,expires,redeemed) VALUES(?,?,?,1)', (invite_hash,sub,datetime.fromisoformat(study['closes_at']).timestamp() if study['closes_at'] else NO_EXPIRY))
                db.execute('INSERT INTO shared_members VALUES(?,?,?)', (campaign['id'],self.keyed(browser),sub))
                db.execute('UPDATE shared_campaigns SET admitted=admitted+1 WHERE id=?', (campaign['id'],))
                db.execute('INSERT INTO grants VALUES(?,?)', (sub,study['id']))
                self.store.audit(db,sub,'shared_admitted',campaign['id'])
            existing = db.execute('SELECT * FROM participant_logins WHERE hash=? AND sub=? AND (expires>? OR expires=-1)', (self.store.digest(current_cookie),sub,self.store.now())).fetchone()
            if existing:
                return dict(cookie=current_cookie,study=study['id'],expires=existing['expires'])
            cookie = secrets.token_urlsafe(32)
            expires = min(self.store.now()+30*86400,datetime.fromisoformat(study['closes_at']).timestamp()) if study['closes_at'] else NO_EXPIRY
            db.execute('DELETE FROM participant_logins WHERE sub=?', (sub,))
            db.execute('INSERT INTO participant_logins VALUES(?,?,?,?,?,?)', (self.store.digest(cookie),sub,invite_hash,expires,secrets.token_urlsafe(32),self.store.now()))
            return dict(cookie=cookie,study=study['id'],expires=expires)
