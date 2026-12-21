"""Amend the UI instrument on a disposable, quiescent copy of the live data.

The two entry-page assets are part of the instrument fingerprint. A new frozen
QA version is therefore required even though every scientific artifact stays
identical. Never run this operator against the live data mount, and discard the
candidate copy if any check fails; file and SQLite updates are not one transaction.
"""
import argparse
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from deploy.chart.create_qa_session import create_qa_session
from pzt_experiment.cloud import load_config
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.io import digest, file_hash, read_json
from pzt_experiment.server import load_pool
from pzt_experiment.workbench import atomic_json


REASON = 'Accès email et code de l’étude sur un même écran - 17 octobre 2026'
RECEIPT = 'access-entry-migration.json'


def rows(db, table):
    identifier = '"' + table.replace('"', '""') + '"'
    return [tuple(row) for row in db.execute('SELECT * FROM ' + identifier + ' ORDER BY rowid')]


def prepare(root, store, config, source, *, reason=None, receipt_name=None):
    reason = REASON if reason is None else reason
    receipt_name = RECEIPT if receipt_name is None else receipt_name
    root = Path(root)
    workspace = root / 'workbench'
    catalog_path = workspace / 'versions.json'
    catalog = read_json(catalog_path)
    if config.get('persistent_experience') is not True:
        raise ValueError('Existing persistent policy required; this release does not change it')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,160}', source) or catalog['active'] != source:
        raise ValueError('Unexpected active version')
    if (root / receipt_name).exists() or any(v.get('reason') == reason for v in catalog['versions']):
        raise ValueError('Access-entry amendment already exists')
    source_versions = [v for v in catalog['versions'] if v['id'] == source]
    if len(source_versions) != 1 or source_versions[0].get('kind') != 'qa':
        raise ValueError('Expected one active QA catalog entry')
    draft_bytes = (workspace / 'experience.json').read_bytes()
    original_manifests = {path: path.read_bytes() for path in (workspace / 'versions').glob('*/pool/manifest.json')}
    old_folder = workspace / 'versions' / source
    old_manifest = read_json(old_folder / 'pool/manifest.json')
    for name, expected in old_manifest['artifacts'].items():
        if file_hash(old_folder / 'pool' / name) != expected:
            raise ValueError('Original scientific artifact does not match its manifest')

    with store.db() as db:
        study = db.execute('SELECT * FROM studies WHERE id=?', (source,)).fetchone()
        if not study or study['kind'] != 'qa' or study['state'] != 'open' or study['closes_at'] is not None:
            raise ValueError('Expected the open permanent QA study')
        if db.execute("SELECT 1 FROM studies WHERE kind='research' AND state='open'").fetchone():
            raise ValueError('Research must remain closed')
        if db.execute('SELECT 1 FROM study_successors WHERE source=?', (source,)).fetchone():
            raise ValueError('Source already amended')
        # Legacy account invitations bind the study directly. Do not silently
        # invalidate a usable pending invitation when closing its source study.
        if db.execute('SELECT 1 FROM invitations WHERE study=? AND redeemed_by IS NULL AND revoked=0 AND expires>?', (source, store.now())).fetchone():
            raise ValueError('Pending legacy account invitations require an explicit migration')
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        unchanged = {name: rows(db, name) for name in tables if name not in {'studies', 'study_successors', 'grants', 'participant_access', 'shared_campaigns', 'audit'}}
        before_grants = rows(db, 'grants')
        before_participants = [dict(r) for r in db.execute('SELECT * FROM participant_access ORDER BY rowid')]
        before_campaigns = [dict(r) for r in db.execute('SELECT * FROM shared_campaigns ORDER BY rowid')]
        before_successors = rows(db, 'study_successors')
        before_studies = [dict(r) for r in db.execute('SELECT * FROM studies ORDER BY rowid')]
        before_audit = rows(db, 'audit')

    original = old_folder / 'responses.sqlite3'
    if original.exists():
        with sqlite3.connect(original.resolve().as_uri() + '?mode=ro', uri=True) as db:
            metadata = dict(db.execute('SELECT key,value FROM metadata'))
            if metadata.get('protocol_hash') != old_manifest['protocol_hash'] or metadata.get('pool_manifest_hash') != digest(old_manifest):
                raise ValueError('Source participant database binding mismatch')
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Invalid source participant database')

    store.persistent_experience = True
    result = create_qa_session(root, store, Path(config['baseline']), Path(config['verification']),
                               expected_draft_digest=digest(read_json(workspace / 'experience.json')),
                               closes_at=None, reason=reason)
    target = result['study']
    new_folder = workspace / 'versions' / target
    new_manifest = read_json(new_folder / 'pool/manifest.json')
    if old_manifest['artifacts'] != new_manifest['artifacts'] or old_manifest['protocol_hash'] != new_manifest['protocol_hash']:
        raise ValueError('Scientific artifacts changed; progress cannot be carried forward')
    for name in old_manifest['artifacts']:
        if (old_folder / 'pool' / name).read_bytes() != (new_folder / 'pool' / name).read_bytes():
            raise ValueError('Scientific artifact bytes changed')
    load_pool(new_folder / 'pool')
    counts = {}
    if original.exists():
        destination = new_folder / 'responses.sqlite3'
        with sqlite3.connect(original.resolve().as_uri() + '?mode=ro', uri=True) as before, sqlite3.connect(destination) as after:
            before.backup(after)
            after.execute('UPDATE metadata SET value=? WHERE key=?', (digest(new_manifest), 'pool_manifest_hash'))
            expected_metadata = dict(before.execute('SELECT key,value FROM metadata'))
            expected_metadata['pool_manifest_hash'] = digest(new_manifest)
            if dict(after.execute('SELECT key,value FROM metadata')) != expected_metadata:
                raise ValueError('Unexpected participant database metadata change')
            for name, in before.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='metadata'"):
                old_rows = rows(before, name)
                if old_rows != rows(after, name):
                    raise ValueError('Participant data changed during amendment')
                counts[name] = len(old_rows)
            if after.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Invalid copied participant database')

    with store.db() as db:
        db.execute('INSERT INTO study_successors VALUES(?,?)', (source, target))
        db.execute("UPDATE studies SET state='closed' WHERE id=?", (source,))
        db.execute('INSERT OR IGNORE INTO grants SELECT sub,? FROM grants WHERE study=?', (target, source))
        db.execute('UPDATE participant_access SET study=? WHERE study=?', (target, source))
        db.execute('UPDATE shared_campaigns SET study=? WHERE study=?', (target, source))
        for name, expected in unchanged.items():
            if rows(db, name) != expected:
                raise ValueError('Existing identity, invitation or session rows changed: ' + name)
        for table, previous in [('participant_access', before_participants), ('shared_campaigns', before_campaigns)]:
            expected = [dict(row, study=target if row['study'] == source else row['study']) for row in previous]
            if [dict(r) for r in db.execute('SELECT * FROM ' + table + ' ORDER BY rowid')] != expected:
                raise ValueError('Unexpected admission policy or identity change: ' + table)
        expected_grants = set(before_grants) | {(sub, target) for sub, sid in before_grants if sid == source}
        if set(rows(db, 'grants')) != expected_grants:
            raise ValueError('Permissions changed beyond the amended study')
        if rows(db, 'study_successors') != before_successors + [(source, target)]:
            raise ValueError('Study history changed')
        expected_studies = [dict(row, state='closed') if row['id'] == source else row for row in before_studies]
        if [dict(r) for r in db.execute('SELECT * FROM studies WHERE id!=? ORDER BY rowid', (target,))] != expected_studies:
            raise ValueError('An existing study changed unexpectedly')
        if rows(db, 'audit')[:len(before_audit)] != before_audit:
            raise ValueError('Audit history changed')
        store.audit(db, 'deployment-operator', 'access_entry_amended', target)
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('Identity database integrity failure')

    updated = read_json(catalog_path)
    expected_versions = [dict(v, archived=True) if v['id'] == source else v for v in catalog['versions']]
    for version in updated['versions']:
        if version['id'] == source:
            version['archived'] = True
    if updated['active'] != target or updated['versions'][:-1] != expected_versions or updated['versions'][-1]['id'] != target:
        raise ValueError('Unexpected catalog history change')
    atomic_json(catalog_path, updated)
    if (workspace / 'experience.json').read_bytes() != draft_bytes or any(path.read_bytes() != content for path, content in original_manifests.items()):
        raise ValueError('An original draft or frozen manifest changed')
    receipt = dict(source=source, target=target, reason=reason, protocol_hash=new_manifest['protocol_hash'],
                   previous_instrument_sha256=old_manifest.get('instrument_sha256'),
                   instrument_sha256=new_manifest.get('instrument_sha256'), scientific_artifacts_identical=True,
                   existing_sessions_and_permissions_preserved=True, campaign_codes_and_policies_preserved=True,
                   copied_tables=counts, closes_at=None, created_at=datetime.now(timezone.utc).isoformat())
    atomic_json(root / receipt_name, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--config', type=Path, default=Path('/config/runtime.json'))
    args = parser.parse_args()
    config = load_config(args.config)
    root = Path(config['data'])
    print(json.dumps(prepare(root, CloudStore(root, config['secret']), config, args.source)))


if __name__ == '__main__':
    main()
