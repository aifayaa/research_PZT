"""Private backups, enforced retention and deletion replay. Never produces human evidence."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sqlite3
import tarfile
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import boto3
import httpx
from fastapi import HTTPException

from .cloud_store import CloudStore
from .io import digest
from .collection_policy import indefinite_qa


def s3(config):
    return config.get("s3_client") or boto3.client("s3", region_name=config["region"])


def deadline(closes_at, kind):
    value = datetime.fromisoformat(closes_at)
    if kind == "qa":
        return value.timestamp() + 30 * 86400
    try:
        return value.replace(year=value.year + 3).timestamp()
    except ValueError:
        return value.replace(year=value.year + 3, day=28).timestamp()


def study_lineage(store, study):
    if not study: return {None}
    with store.db() as db:
        links = list(db.execute("SELECT source,successor FROM study_successors"))
    lineage = {study}
    while True:
        expanded = lineage | {x for pair in links if set(pair) & lineage for x in pair}
        if expanded == lineage: return lineage
        lineage = expanded


def record_deletion(store, config, sub, study):
    # Separate legacy-compatible tombstones also erase pre-amendment backups.
    result = None
    for sid in sorted(study_lineage(store, study), key=lambda x:x or ''):
        result = _record_one_deletion(store, config, sub, sid)
    return result


def _record_one_deletion(store, config, sub, study):
    identity = uuid.uuid4().hex
    payload = store.encrypt(dict(sub=sub, study=study))
    # Publish tombstone BEFORE acknowledging erasure, so old backups cannot resurrect it.
    try:
        s3(config).put_object(Bucket=config["bucket"], Key="deletions/" + identity + ".json",
                              Body=payload.encode(), ServerSideEncryption="AES256")
    except Exception:
        raise HTTPException(503, "Suppression momentanément indisponible. Réessayez ou contactez le responsable.")
    with store.db() as db:
        db.execute("INSERT INTO deletions VALUES(?,?,?)", (identity, payload, store.now()))
    return identity


def erase_local(store, sub, study=None):
    if study:
        lineage = study_lineage(store, study)
        if len(lineage) > 1:
            for sid in sorted(lineage):
                _erase_one(store, sub, sid)
            return
    _erase_one(store, sub, study)


def _erase_one(store, sub, study=None):
    with store.db() as db:
        studies = [r[0] for r in db.execute("SELECT id FROM studies" + (" WHERE id=?" if study else ""), (study,) if study else ())]
    for sid in studies:
        folder = store.root / "workbench" / "versions" / sid
        if folder.resolve().parent != (store.root / "workbench" / "versions").resolve():
            raise ValueError("Invalid study path")
        for name in ("responses.sqlite3", "draft-preview.sqlite3"):
            path = folder / name
            if path.exists():
                with sqlite3.connect(path) as db:
                    db.execute("PRAGMA foreign_keys=ON")
                    db.execute("PRAGMA secure_delete=ON")
                    db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(store.token(sub, sid)),))
    with store.db() as db:
        db.execute("PRAGMA secure_delete=ON")
        local = db.execute("SELECT sub FROM participant_access WHERE sub=?" + (" AND study=?" if study else ""), (sub,study) if study else (sub,)).fetchone()
        if local:
            # One local identity is scoped to exactly one study; cascade links and sessions.
            db.execute("DELETE FROM participant_access WHERE sub=?", (sub,))
        if study:
            db.execute("DELETE FROM grants WHERE sub=? AND study=?", (sub, study))
            db.execute("DELETE FROM invitations WHERE redeemed_by=? AND study=?", (sub, study))
        else:
            db.execute("DELETE FROM grants WHERE sub=?", (sub,))
            db.execute("DELETE FROM invitations WHERE redeemed_by=?", (sub,))
            for table in ("logins", "admin_mfa", "accounts"):
                db.execute("DELETE FROM " + table + " WHERE sub=?", (sub,))
        db.execute("DELETE FROM audit WHERE actor=?", (store.digest(sub),))
        if local:
            db.execute("DELETE FROM accounts WHERE sub=? AND identity_kind='invitation'", (sub,))


def delete_subject(store, config, provider, sub, study=None):
    record_deletion(store, config, sub, study)
    if study is None:
        with store.db() as db:
            row = db.execute("SELECT username,identity_kind FROM accounts WHERE sub=?", (sub,)).fetchone()
            db.execute("UPDATE accounts SET deleting=1 WHERE sub=?", (sub,))
            db.execute("DELETE FROM logins WHERE sub=?", (sub,))
        if row and row['identity_kind'] == 'cognito':
            try:
                provider.aws.admin_delete_user(UserPoolId=provider.pool, Username=row["username"])
            except provider.aws.exceptions.UserNotFoundException:
                pass
            except Exception:
                raise HTTPException(503, "La suppression est en cours ; elle sera retentée automatiquement.")
        if row and row['identity_kind'] == 'cognito':
            provider.cache.pop(sub, None)
    erase_local(store, sub, study)
    return {"withdrawn": True, "responses_deleted": True}


def maintain(store, config, provider):
    now = store.now()
    with store.db() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM studies")]
        pending = [r[0] for r in db.execute("SELECT sub FROM accounts WHERE deleting=1")]
    for sub in pending:
        delete_subject(store, config, provider, sub)
    expired = 0
    for row in rows:
        if not row["closes_at"]:
            continue
        closing = datetime.fromisoformat(row["closes_at"]).timestamp()
        with store.db() as db:
            if row["state"] == "open" and closing <= now:
                db.execute("UPDATE studies SET state='closed' WHERE id=?", (row["id"],))
            subjects = [r[0] for r in db.execute("SELECT sub FROM grants WHERE study=? UNION SELECT sub FROM participant_access WHERE study=?", (row["id"],row["id"]))]
        if not indefinite_qa(row["kind"], config.get("persistent_experience")) and deadline(row["closes_at"], row["kind"]) <= now:
            for sub in subjects:
                delete_subject(store, config, provider, sub, row["id"])
                expired += 1
    with store.db() as db:
        unused = [r[0] for r in db.execute("SELECT sub FROM accounts WHERE last_seen<? AND sub NOT IN (SELECT sub FROM grants) AND sub NOT IN (SELECT sub FROM bootstrap)", (now - 365*86400,))]
    for sub in ([] if config.get("persistent_experience") else unused):
        # Do not delete delegated administrators automatically.
        with store.db() as db:
            row = dict(db.execute("SELECT * FROM accounts WHERE sub=?", (sub,)).fetchone())
        if row['identity_kind'] == 'invitation' or not provider.identity(row)["admin"]:
            delete_subject(store, config, provider, sub)
    with store.db() as db:
        db.execute("DELETE FROM oauth WHERE expires<?", (now,))
        db.execute("DELETE FROM email_flows WHERE sent_at<?", (now-86400,))
        db.execute("DELETE FROM email_limits WHERE at<?", (now-3600,))
        db.execute("DELETE FROM logins WHERE expires<?", (now,))
        db.execute("DELETE FROM participant_logins WHERE expires>=0 AND expires<?", (now,))
        db.execute("DELETE FROM audit WHERE at<?", (now - 30*86400,))
        db.execute("DELETE FROM deletions WHERE at<?", (now - 35*86400,))
        db.execute("DELETE FROM invitations WHERE expires<? AND redeemed_by IS NULL", (now,))
    return {"expired_participations": expired, "checked_at": datetime.fromtimestamp(now, timezone.utc).isoformat()}


def backup_all(store, config):
    with tempfile.TemporaryDirectory(prefix="chart-backup-") as temp:
        temp = Path(temp)
        snapshot = temp / "snapshot"
        snapshot.mkdir(mode=0o700)
        # Called under the process admission lock: no instrument or identity writes interleave.
        for source in store.root.rglob("*"):
            if not source.is_file() or source.is_symlink() or source.name.endswith(("-wal", "-shm", "-journal")):
                continue
            relative = source.relative_to(store.root)
            destination = snapshot / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if source.suffix == ".sqlite3":
                with sqlite3.connect(source) as original, sqlite3.connect(destination) as copied:
                    original.backup(copied)
                    if copied.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("SQLite backup integrity failure")
            else:
                shutil.copyfile(source, destination)
        hashes = {str(p.relative_to(snapshot)): hashlib.sha256(p.read_bytes()).hexdigest() for p in snapshot.rglob("*") if p.is_file()}
        manifest = dict(schema="chart-backup/1", at=store.now(), files=hashes)
        archive = temp / "backup.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name in hashes:
                tar.add(snapshot / name, arcname=name, recursive=False)
            raw = json.dumps(manifest).encode()
            entry = tarfile.TarInfo("BACKUP_MANIFEST.json")
            entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
        key = "backups/" + datetime.fromtimestamp(store.now(), timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex + ".tar.gz"
        with archive.open("rb") as handle:
            s3(config).put_object(Bucket=config["bucket"], Key=key, Body=handle, ServerSideEncryption="AES256")
    return dict(key=key, files=len(hashes), sha256=hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest())


def restore(config, key, destination):
    destination = Path(destination)
    if destination.exists():
        raise ValueError("Restore requires a new, absent destination")
    client = s3(config)
    raw = client.get_object(Bucket=config["bucket"], Key=key)["Body"].read()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            if not member.isfile() or Path(member.name).is_absolute() or ".." in Path(member.name).parts:
                raise ValueError("Unsafe backup member")
        manifest = json.load(tar.extractfile("BACKUP_MANIFEST.json"))
        if set(m.name for m in members) != set(manifest["files"]) | {"BACKUP_MANIFEST.json"}:
            raise ValueError("Backup inventory mismatch")
        for name, expected in manifest["files"].items():
            if hashlib.sha256(tar.extractfile(name).read()).hexdigest() != expected:
                raise ValueError("Backup digest mismatch")
        destination.mkdir(parents=True, mode=0o700)
        for name in manifest["files"]:
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(tar.extractfile(name).read())
            path.chmod(0o600)
    restored = CloudStore(destination, config["secret"])
    replayed = 0
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=config["bucket"], Prefix="deletions/"):
        for item in page.get("Contents", []):
            value = restored.decrypt(client.get_object(Bucket=config["bucket"], Key=item["Key"])["Body"].read().decode())
            erase_local(restored, value["sub"], value["study"])
            replayed += 1
    # Browser sessions and OAuth states are never revived by disaster recovery.
    with restored.db() as db:
        db.execute("DELETE FROM logins")
        db.execute("DELETE FROM oauth")
        db.execute("DELETE FROM email_flows")
        db.execute("DELETE FROM participant_logins")
        db.execute("UPDATE direct_invitations SET revoked=1")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='shared_campaigns'").fetchone():
            db.execute("UPDATE shared_campaigns SET enabled=0")
            db.execute("DELETE FROM shared_proofs")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='invitation_outbox'").fetchone():
            db.execute("UPDATE invitation_outbox SET state='cancelled',payload='' WHERE state IN ('queued','sending','retryable')")
    return dict(restored_files=len(manifest["files"]), deletions_replayed=replayed)


def main():
    from .cloud import load_config, BASE
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--restore")
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    config = load_config(args.config)
    if args.restore:
        if not args.destination:
            parser.error("--destination required")
        print(json.dumps(restore(config, args.restore, args.destination)))
        return
    ok = False
    try:
        public_base_url = config.get("public_base_url", BASE).rstrip("/")
        public_host = public_base_url.removeprefix("https://").removeprefix("http://").rstrip("/")
        response = httpx.post("http://127.0.0.1:8080/internal/maintenance", headers={"Host":public_host, "Origin":public_base_url, "X-Chart-Ops":config["secret"]}, timeout=300)
        response.raise_for_status()
        print(json.dumps(response.json()))
        ok = True
    finally:
        disk = shutil.disk_usage(config["data"])
        boto3.client("cloudwatch", region_name=config["region"]).put_metric_data(Namespace="Chart/Preprod", MetricData=[dict(MetricName="BackupSuccess", Value=int(ok), Unit="Count"), dict(MetricName="DiskUsedPercent", Value=100*disk.used/disk.total, Unit="Percent")])


if __name__ == "__main__":
    main()
