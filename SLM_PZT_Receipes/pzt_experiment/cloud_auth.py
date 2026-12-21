"""Cognito tokens are verified server-side; legacy OIDC helpers support rollback."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import urlencode

import boto3
import httpx
import jwt
from botocore.exceptions import ClientError
from fastapi import HTTPException


class Cognito:
    def __init__(self, region, pool, client, domain, client_secret, bootstrap_email, store):
        self.region, self.pool, self.client = region, pool, client
        self.domain, self.client_secret = domain.rstrip("/"), client_secret
        self.bootstrap_email, self.store = bootstrap_email.lower(), store
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool}"
        self.jwks = jwt.PyJWKClient(self.issuer + "/.well-known/jwks.json", lifespan=300, timeout=10)
        self.aws = boto3.client("cognito-idp", region_name=region)
        self.cache = {}

    def secret_hash(self, username):
        return base64.b64encode(hmac.new(self.client_secret.encode(), (username+self.client).encode(), hashlib.sha256).digest()).decode()

    def begin_email(self, email):
        """Never confirm a user administratively. Cognito sends the proof code."""
        try:
            try:
                remote = self.aws.admin_get_user(UserPoolId=self.pool, Username=email)
            except self.aws.exceptions.UserNotFoundException:
                remote = None
            if remote is None:
                try:
                    result = self.aws.sign_up(ClientId=self.client, Username=email, SecretHash=self.secret_hash(email), UserAttributes=[{"Name":"email", "Value":email}])
                    if result.get("UserConfirmed"):
                        # Unexpected auto-confirmation must not create a local login.
                        raise HTTPException(503, "Configuration de connexion à vérifier.")
                    return dict(kind="signup", username=email, session=result.get("Session"))
                except self.aws.exceptions.UsernameExistsException:
                    remote = self.aws.admin_get_user(UserPoolId=self.pool, Username=email)
            if not remote.get("Enabled", True):
                # Same public screen as an existing/new address; no login possible.
                return dict(kind="unavailable", username=email)
            username = remote["Username"]
            if remote["UserStatus"] == "UNCONFIRMED":
                self.aws.resend_confirmation_code(ClientId=self.client, Username=username, SecretHash=self.secret_hash(username))
                return dict(kind="signup", username=username)
            result = self.aws.initiate_auth(ClientId=self.client, AuthFlow="USER_AUTH", AuthParameters={"USERNAME":username,"SECRET_HASH":self.secret_hash(username),"PREFERRED_CHALLENGE":"EMAIL_OTP"})
            if result.get("ChallengeName") != "EMAIL_OTP" or not result.get("Session"):
                raise HTTPException(503, "La connexion par email n’est pas disponible pour ce compte. Contactez le responsable.")
            return dict(kind="login", username=result.get("ChallengeParameters", {}).get("USERNAME", username), session=result["Session"])
        except ClientError as exc:
            self.email_error(exc)

    @staticmethod
    def email_error(exc):
        code = exc.response.get("Error", {}).get("Code")
        if code in ("CodeMismatchException", "ExpiredCodeException", "NotAuthorizedException", "UserNotFoundException"):
            raise HTTPException(400, "Code incorrect, expiré ou déjà utilisé. Vous pouvez demander un nouveau code.") from None
        if code in ("TooManyRequestsException", "LimitExceededException", "TooManyFailedAttemptsException"):
            raise HTTPException(429, "Trop de tentatives. Patientez avant de réessayer.") from None
        raise HTTPException(503, "L’envoi ou la vérification du code est momentanément indisponible.") from None

    def verify_email(self, flow, code):
        username = flow["username"]
        try:
            if flow["kind"] == "signup":
                args = dict(ClientId=self.client, Username=username, SecretHash=self.secret_hash(username), ConfirmationCode=code, ForceAliasCreation=False)
                if flow.get("session"):
                    args["Session"] = flow["session"]
                confirmed = self.aws.confirm_sign_up(**args)
                if not confirmed.get("Session"):
                    raise HTTPException(400, "Votre email est confirmé. Demandez un nouveau code pour vous connecter.")
                result = self.aws.initiate_auth(ClientId=self.client, AuthFlow="USER_AUTH", Session=confirmed["Session"], AuthParameters={"USERNAME":username,"SECRET_HASH":self.secret_hash(username),"PREFERRED_CHALLENGE":"EMAIL_OTP"})
            elif flow["kind"] == "login":
                result = self.aws.respond_to_auth_challenge(ClientId=self.client, ChallengeName="EMAIL_OTP", Session=flow["session"], ChallengeResponses={"USERNAME":username,"SECRET_HASH":self.secret_hash(username),"EMAIL_OTP_CODE":code})
            else:
                raise HTTPException(400, "Code incorrect ou expiré. Vous pouvez demander un nouveau code.")
        except ClientError as exc:
            self.email_error(exc)
        raw = result.get("AuthenticationResult", {})
        tokens = {key:raw[value] for key, value in (("id_token","IdToken"),("access_token","AccessToken"),("refresh_token","RefreshToken")) if value in raw}
        try:
            signing = self.jwks.get_signing_key_from_jwt(tokens["id_token"])
            claims = jwt.decode(tokens["id_token"], signing.key, algorithms=["RS256"], audience=self.client, issuer=self.issuer, options={"require":["exp","iat","auth_time","sub","email","cognito:username"]})
            if claims.get("token_use") != "id" or claims.get("email_verified") is not True or claims["email"].casefold() != flow["email"].casefold():
                raise ValueError()
        except (jwt.PyJWTError, KeyError, ValueError):
            raise HTTPException(401, "Connexion non vérifiée.") from None
        return claims, tokens

    def authorization_url(self, state, verifier, nonce, base):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        return self.domain + "/oauth2/authorize?" + urlencode(dict(response_type="code", client_id=self.client, redirect_uri=base+"/auth/callback", scope="openid email aws.cognito.signin.user.admin", state=state, nonce=nonce, code_challenge=challenge, code_challenge_method="S256", lang="fr", prompt="login"))

    def exchange(self, code, verifier, nonce, base):
        try:
            response = httpx.post(self.domain+"/oauth2/token", auth=(self.client, self.client_secret), data=dict(grant_type="authorization_code", client_id=self.client, redirect_uri=base+"/auth/callback", code=code, code_verifier=verifier), timeout=15)
        except httpx.HTTPError:
            raise HTTPException(503,"Connexion momentanément indisponible.") from None
        if response.status_code != 200:
            raise HTTPException(401, "Connexion refusée. Recommencez.")
        tokens = response.json()
        try:
            signing = self.jwks.get_signing_key_from_jwt(tokens["id_token"])
            claims = jwt.decode(tokens["id_token"], signing.key, algorithms=["RS256"], audience=self.client, issuer=self.issuer, options={"require":["exp","iat","auth_time","sub","nonce","email","cognito:username"]})
            if claims.get("token_use") != "id" or not secrets.compare_digest(claims["nonce"], nonce) or claims.get("email_verified") is not True:
                raise ValueError()
        except (jwt.PyJWTError, KeyError, ValueError):
            raise HTTPException(401, "Connexion non vérifiée.")
        return claims, tokens

    def identity(self, user):
        cached = self.cache.get(user["sub"])
        if cached and cached[0] > time.time():
            return dict(user, **cached[1])
        try:
            remote = self.aws.admin_get_user(UserPoolId=self.pool, Username=user["username"])
            attrs = {v["Name"]:v["Value"] for v in remote["UserAttributes"]}
            if not remote.get("Enabled") or attrs.get("sub") != user["sub"] or attrs.get("email_verified") != "true":
                raise HTTPException(401, "Connexion non disponible.")
            # Roles are explicitly assigned in Cognito, never inferred from email.
            groups = self.aws.admin_list_groups_for_user(UserPoolId=self.pool, Username=user["username"])["Groups"]
            names = {g["GroupName"] for g in groups}
            result = dict(admin="administrators" in names, tester=bool(names & {"administrators","testers"}))
            self.cache[user["sub"]] = (time.time()+30, result)
            return dict(user, **result)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "Le service de connexion est momentanément indisponible.")

    def logout(self, tokens):
        if tokens.get("refresh_token"):
            response = httpx.post(self.domain+"/oauth2/revoke", auth=(self.client, self.client_secret), data={"token":tokens["refresh_token"],"client_id":self.client}, timeout=10)
            if response.status_code != 200:
                raise HTTPException(503, "Révocation distante momentanément indisponible.")


def totp(secret, counter):
    key = base64.b32decode(secret)
    hashed = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = hashed[-1] & 15
    return str((struct.unpack(">I", hashed[offset:offset+4])[0] & 0x7fffffff) % 1000000).zfill(6)


def setup_mfa(store, sub):
    with store.db() as db:
        row = db.execute("SELECT * FROM admin_mfa WHERE sub=?", (sub,)).fetchone()
        if row and row["confirmed"]:
            raise HTTPException(409, "Le second facteur est déjà configuré.")
        secret = base64.b32encode(secrets.token_bytes(20)).decode()
        db.execute("INSERT INTO admin_mfa VALUES(?,?,0,-1) ON CONFLICT(sub) DO UPDATE SET secret=excluded.secret", (sub, store.encrypt(secret)))
    return secret


def verify_mfa(store, user, code):
    if not isinstance(code, str) or len(code) != 6 or not code.isdigit():
        raise HTTPException(422, "Saisissez les six chiffres du code.")
    with store.db() as db:
        row = db.execute("SELECT * FROM admin_mfa WHERE sub=?", (user["sub"],)).fetchone()
        if not row:
            raise HTTPException(409, "Configurez d’abord le second facteur.")
        counter = int(store.now()//30)
        secret = store.decrypt(row["secret"])
        matched = next((c for c in (counter-1,counter,counter+1) if c >= 0 and c>row["last_counter"] and secrets.compare_digest(totp(secret,c),code)), None)
        if matched is None:
            raise HTTPException(403, "Code incorrect, expiré ou déjà utilisé.")
        db.execute("UPDATE admin_mfa SET confirmed=1,last_counter=? WHERE sub=?", (matched,user["sub"]))
        db.execute("UPDATE logins SET mfa_verified=1 WHERE hash=?", (user["hash"],))
        store.audit(db, user["sub"], "admin_mfa_verified")
