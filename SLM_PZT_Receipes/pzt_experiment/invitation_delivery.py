"""Durable invitation outbox. Provider acceptance is not recipient/inbox proof."""
from __future__ import annotations

import base64
from datetime import datetime
import hashlib
import hmac
import json
import re
import uuid

import boto3
from botocore.config import Config
from fastapi import HTTPException

SUBJECT = 'Votre invitation personnelle · Chart'
PLACEHOLDER = '[lien personnel créé après confirmation]'
WINDOW = 23 * 3600  # strictly inside Resend's 24h idempotency retention


def message(link, reply_to=''):
    return ('Bonjour,\n\nVous êtes invité(e) à une session d’évaluation de recettes. '
            'Pour consulter les informations et décider de participer, ouvrez ce lien personnel :\n\n'
            + link + '\n\nCe lien vous est réservé : ne le transférez pas. Aucun compte, mot de passe '
            'ou code n’est nécessaire.' + ('\n\nPour toute question : '+reply_to if reply_to else '') + '\n\nMerci,\nL’équipe de recherche')


class InvitationDelivery:
    def __init__(self, store, config, base, sender=None):
        self.store, self.config, self.base = store, config, base
        self.settings = config['invitation_delivery']
        if not self.settings.get('from') or not self.settings.get('reply_to'):
            raise ValueError('Configured invitation sender and reply-to are required')
        if self.settings.get('mode') != 'qa' or not re.fullmatch(
                r'arn:aws:lambda:[a-z0-9-]+:\d{12}:function:[A-Za-z0-9-_]+:[A-Za-z0-9-_]+',
                self.settings.get('function_arn', '')):
            raise ValueError('Explicit dedicated QA invitation relay required')
        self.sender = sender or self.invoke
        with store.db() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS invitation_outbox(
              id TEXT PRIMARY KEY, actor TEXT NOT NULL, request_id TEXT NOT NULL,
              draft_hash TEXT NOT NULL, invitation TEXT NOT NULL REFERENCES direct_invitations(hash) ON DELETE CASCADE,
              payload TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL,
              first_attempt REAL, lease REAL, attempts INTEGER NOT NULL DEFAULT 0,
              message_id TEXT, reason TEXT, UNIQUE(actor,request_id));
            CREATE TABLE IF NOT EXISTS invitation_events(
              id TEXT PRIMARY KEY, message_id TEXT NOT NULL, state TEXT NOT NULL,
              occurred REAL NOT NULL, received REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS invitation_event_message ON invitation_events(message_id);
            ''')

    def validate(self, study, email, expires, db):
        if not isinstance(email, str) or len(email) > 254 or not re.fullmatch(
                r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+', email.strip().lower()):
            raise HTTPException(422, 'Vérifiez l’adresse email du destinataire.')
        row = db.execute('SELECT * FROM studies WHERE id=?', (study,)).fetchone()
        if not row or row['kind'] != 'qa' or row['state'] != 'open':
            raise HTTPException(409, 'Seuls les tests techniques ouverts peuvent recevoir des invitations.')
        if row['closes_at']:
            expires = min(expires, datetime.fromisoformat(row['closes_at']).timestamp())
        if not self.store.now() < expires <= self.store.now()+30*86400:
            raise HTTPException(409, 'Cette session ou cette invitation a expiré.')
        return email.strip().lower(), expires

    def preview(self, actor, value):
        if type(value.get('days')) is not int or not 1 <= value['days'] <= 30:
            raise HTTPException(422, 'Choisissez de 1 à 30 jours.')
        with self.store.db() as db:
            email, expires = self.validate(value.get('study'), value.get('email'),
                                           self.store.now()+value['days']*86400, db)
            renewed = bool(db.execute('SELECT 1 FROM participant_access WHERE study=? AND email=?',
                                      (value['study'], email)).fetchone())
        draft = self.store.encrypt(dict(actor=actor, study=value['study'], email=email,
                                       expires=expires, until=self.store.now()+600))
        return dict(draft=draft, email=email, study=value['study'], expires=expires,
                    renewed=renewed, sender=self.settings['from'], reply_to=self.settings['reply_to'], subject=SUBJECT,
                    message=message(PLACEHOLDER, self.settings['reply_to']), sent=False)

    def confirm(self, actor, value):
        try:
            draft = self.store.decrypt(value['draft'])
            request_id = str(uuid.UUID(value['request_id']))
        except Exception:
            raise HTTPException(422, 'L’aperçu est invalide. Préparez une nouvelle invitation.')
        if draft['actor'] != actor:
            raise HTTPException(403, 'Cet aperçu appartient à une autre session administrateur.')
        actor_hash = self.store.digest(actor)
        draft_hash = self.store.digest(value['draft'])
        with self.store.db() as db:
            previous = db.execute('SELECT * FROM invitation_outbox WHERE actor=? AND request_id=?',
                                  (actor_hash, request_id)).fetchone()
            if previous:
                if previous['draft_hash'] != draft_hash:
                    raise HTTPException(409, 'Cette confirmation a déjà été utilisée pour un autre aperçu.')
                return self.status(previous['id'], db)
            if draft['until'] <= self.store.now():
                raise HTTPException(409, 'L’aperçu a expiré. Préparez une nouvelle invitation.')
            email, expires = self.validate(draft['study'], draft['email'], draft['expires'], db)
            pending = db.execute('''SELECT 1 FROM invitation_outbox o JOIN direct_invitations i ON i.hash=o.invitation
                 JOIN participant_access p ON p.sub=i.sub WHERE p.study=? AND p.email=? AND i.revoked=0
                 AND o.state IN ('queued','sending','retryable')''', (draft['study'], email)).fetchone()
            if pending:
                raise HTTPException(409, 'Un envoi est déjà en cours pour cette adresse. Consultez son état ou réessayez cet envoi.')
            if db.execute('SELECT count(*) FROM invitation_outbox WHERE actor=? AND created>?',
                          (actor_hash, self.store.now()-86400)).fetchone()[0] >= 90:
                raise HTTPException(429, 'Limite quotidienne de 90 invitations atteinte.')
            invitation = self.store.direct_invite(actor, draft['study'], email, expires,
                                                  pending=True, connection=db)
            identity = uuid.uuid4().hex
            payload = self.store.encrypt(dict(kind='qa', expires=expires, email=email,
                token=invitation['token'], sender=self.settings['from'], reply_to=self.settings.get('reply_to', ''), subject=SUBJECT,
                text=message(self.base+'/participer#invitation='+invitation['token'], self.settings.get('reply_to', ''))))
            db.execute('''INSERT INTO invitation_outbox(id,actor,request_id,draft_hash,invitation,payload,state,created)
                       VALUES(?,?,?,?,?,?,'queued',?)''', (identity, actor_hash, request_id, draft_hash,
                           self.store.digest(invitation['token']), payload, self.store.now()))
            self.store.audit(db, actor, 'invitation_email_queued', draft['study'])
            return self.status(identity, db)

    def invoke(self, identity, payload):
        client = boto3.client('lambda', region_name=self.config['region'], config=Config(
            connect_timeout=3, read_timeout=25, retries={'total_max_attempts':1}))
        response = client.invoke(FunctionName=self.settings['function_arn'], InvocationType='RequestResponse',
                                 Payload=json.dumps(dict(job_id=identity, payload=payload)).encode())
        if response.get('FunctionError'):
            raise RuntimeError('invitation_relay_failed')
        return json.loads(response['Payload'].read())

    def process_one(self):
        now = self.store.now()
        with self.store.db() as db:
            # Payloads do not survive cancellation/expiry or disaster recovery.
            db.execute("UPDATE invitation_outbox SET state='cancelled',payload='' WHERE state IN ('queued','sending','retryable') AND invitation IN (SELECT hash FROM direct_invitations WHERE revoked=1 OR expires<=?)", (now,))
            db.execute("UPDATE invitation_outbox SET state='expired',payload='' WHERE state IN ('queued','sending','retryable') AND ((first_attempt IS NOT NULL AND first_attempt<?) OR attempts>=5)", (now-WINDOW,))
            db.execute("UPDATE direct_invitations SET revoked=1 WHERE enabled=0 AND hash IN (SELECT invitation FROM invitation_outbox WHERE state IN ('expired','cancelled','rejected'))")
            db.execute("DELETE FROM invitation_events WHERE received<?", (now-7*86400,))
            row = db.execute("SELECT * FROM invitation_outbox WHERE state='queued' OR (state='sending' AND lease<?) ORDER BY created LIMIT 1", (now-90,)).fetchone()
            if not row:
                return False
            invitation = db.execute('SELECT i.*,p.study,p.email FROM direct_invitations i JOIN participant_access p ON p.sub=i.sub WHERE i.hash=?', (row['invitation'],)).fetchone()
            try:
                self.validate(invitation['study'], invitation['email'], invitation['expires'], db)
            except HTTPException:
                db.execute("UPDATE invitation_outbox SET state='cancelled',payload='' WHERE id=?", (row['id'],))
                db.execute('UPDATE direct_invitations SET revoked=1 WHERE hash=?', (row['invitation'],))
                return True
            db.execute("UPDATE invitation_outbox SET state='sending',lease=?,first_attempt=COALESCE(first_attempt,?),attempts=attempts+1 WHERE id=?", (now, now, row['id']))
        try:
            result = self.sender(row['id'], row['payload'])
            if result.get('status') == 'accepted' and re.fullmatch(r'[a-fA-F0-9-]{36}', result.get('message_id','')):
                state, reason = 'accepted', None
            elif result.get('status') == 'rejected':
                state, reason = 'rejected', 'provider_rejected'
            else:
                state, reason = 'retryable', 'delivery_unconfirmed'
        except Exception:
            state, reason = 'retryable', 'delivery_unconfirmed'
        with self.store.db() as db:
            active = db.execute('SELECT revoked FROM direct_invitations WHERE hash=?', (row['invitation'],)).fetchone()
            if not active:
                return True  # participation erased while network request was running
            if state == 'accepted' and not active['revoked']:
                # Commit replacement only after provider acceptance, preserving the subject/answers.
                db.execute('UPDATE direct_invitations SET revoked=1 WHERE sub=? AND hash<>?', (invitation['sub'],row['invitation']))
                db.execute('DELETE FROM participant_logins WHERE sub=?', (invitation['sub'],))
                db.execute('UPDATE direct_invitations SET enabled=1 WHERE hash=?', (row['invitation'],))
            db.execute('UPDATE invitation_outbox SET state=?,reason=?,message_id=?,payload=? WHERE id=?',
                       (state,reason,result.get('message_id') if state=='accepted' else None,
                        row['payload'] if state=='retryable' and not active['revoked'] else '',row['id']))
            self.store.audit(db, 'invitation-worker', 'invitation_email_'+state, row['id'])
        return True

    def status(self, identity, db=None):
        if db is None:
            with self.store.db() as connection:
                return self.status(identity, connection)
        row = db.execute('''SELECT o.id,o.state,o.reason,o.message_id,o.attempts,o.first_attempt,o.created,
                i.hash,i.expires,i.revoked,i.enabled,i.redeemed,p.study,p.email FROM invitation_outbox o
                JOIN direct_invitations i ON i.hash=o.invitation JOIN participant_access p ON p.sub=i.sub WHERE o.id=?''', (identity,)).fetchone()
        if not row:
            raise HTTPException(404, 'Envoi introuvable.')
        value = dict(row)
        event = db.execute("SELECT state FROM invitation_events WHERE message_id=? ORDER BY occurred DESC, CASE state WHEN 'bounced' THEN 4 WHEN 'complained' THEN 3 WHEN 'delivered' THEN 2 ELSE 1 END DESC LIMIT 1", (value.pop('message_id'),)).fetchone()
        value['delivery'] = event['state'] if event else value['state']
        value['retry_allowed'] = (value['state']=='retryable' and not value['revoked'] and value['expires']>self.store.now()
                                   and value['attempts']<5 and (value['first_attempt'] or 0)>self.store.now()-WINDOW)
        return value

    def retry(self, actor, identity):
        with self.store.db() as db:
            value = self.status(identity, db)
            if not value['retry_allowed']:
                raise HTTPException(409, 'Cet envoi ne peut pas être réessayé. Préparez une nouvelle invitation si nécessaire.')
            db.execute("UPDATE invitation_outbox SET state='queued',reason=NULL WHERE id=?", (identity,))
            self.store.audit(db, actor, 'invitation_email_retry', identity)
            return self.status(identity, db)

    def webhook(self, body, headers):
        secret = self.config['invitation_webhook_secret']
        try:
            identity, timestamp = headers['svix-id'], headers['svix-timestamp']
            if len(identity)>200 or abs(int(timestamp)-self.store.now())>300:
                raise ValueError()
            key = base64.b64decode(secret.removeprefix('whsec_'), validate=True)
            signature = base64.b64encode(hmac.new(key, identity.encode()+b'.'+timestamp.encode()+b'.'+body, hashlib.sha256).digest()).decode()
            if not any(hmac.compare_digest(signature, part[3:]) for part in headers['svix-signature'].split() if part.startswith('v1,')):
                raise ValueError()
            value = json.loads(body)
            state = {'email.sent':'accepted','email.delivered':'delivered','email.bounced':'bounced',
                     'email.complained':'complained','email.failed':'failed','email.delivery_delayed':'delayed'}.get(value['type'])
            occurred = datetime.fromisoformat(value['created_at'].replace('Z','+00:00')).timestamp()
            message_id = str(uuid.UUID(value['data']['email_id']))
        except Exception:
            raise HTTPException(401, 'Signature de notification invalide.')
        if state:
            with self.store.db() as db:
                db.execute('INSERT OR IGNORE INTO invitation_events VALUES(?,?,?,?,?)', (identity,message_id,state,occurred,self.store.now()))
        return {'received':True}
