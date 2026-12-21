"""Verified protocol-identical amendment on a quiescent copy; preserves admission and progression."""
import argparse
import json
import shutil
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from pzt_experiment.cloud import load_config
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.io import digest, read_json
from pzt_experiment.workbench import atomic_json
from deploy.chart.create_qa_session import create_qa_session


def prepare(root,store,config,source):
    workspace=root/'workbench'
    catalog=read_json(workspace/'versions.json')
    if catalog['active']!=source: raise ValueError('Unexpected active version')
    with store.db() as db:
        if db.execute("SELECT 1 FROM studies WHERE kind='research' AND state='open'").fetchone(): raise ValueError('Research must remain closed')
        if db.execute('SELECT 1 FROM study_successors WHERE source=?',(source,)).fetchone(): raise ValueError('Already amended')
        if db.execute('SELECT kind FROM studies WHERE id=?',(source,)).fetchone()[0]!='qa': raise ValueError('QA migration only')
        before_campaigns=[tuple(r) for r in db.execute('SELECT id,code_hash,enabled,admitted FROM shared_campaigns ORDER BY id')]
    store.persistent_experience=True
    result=create_qa_session(root,store,Path(config['baseline']),Path(config['verification']),
        expected_draft_digest=digest(read_json(workspace/'experience.json')),closes_at=None,
        reason='Disponibilite permanente et acces commun sans quota - octobre 2026')
    target=result['study']
    old_folder=workspace/'versions'/source
    new_folder=workspace/'versions'/target
    old_manifest=read_json(old_folder/'pool/manifest.json')
    new_manifest=read_json(new_folder/'pool/manifest.json')
    # No stimulus, question, scheduling, consent, questionnaire or scientific configuration may change.
    if old_manifest['artifacts']!=new_manifest['artifacts'] or old_manifest['protocol_hash']!=new_manifest['protocol_hash']:
        raise ValueError('Scientific artifacts changed; progress cannot be carried forward')
    for name in old_manifest['artifacts']:
        if (old_folder/'pool'/name).read_bytes()!=(new_folder/'pool'/name).read_bytes(): raise ValueError('Artifact bytes differ')
    counts={}
    original=old_folder/'responses.sqlite3'
    if original.exists():
        destination=new_folder/'responses.sqlite3'
        shutil.copy2(original,destination)
        with sqlite3.connect(original) as before,sqlite3.connect(destination) as after:
            metadata=dict(before.execute('SELECT key,value FROM metadata'))
            if metadata['protocol_hash']!=new_manifest['protocol_hash'] or metadata['pool_manifest_hash']!=digest(old_manifest): raise ValueError('Source database binding mismatch')
            after.execute('UPDATE metadata SET value=? WHERE key=?',(digest(new_manifest),'pool_manifest_hash'))
            tables=[r[0] for r in before.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='metadata'")]
            for table in tables:
                # Identifiers come from the app-owned SQLite schema; quote them defensively.
                ident='"'+table.replace('"','""')+'"'
                a=before.execute('SELECT * FROM '+ident+' ORDER BY rowid').fetchall()
                b=after.execute('SELECT * FROM '+ident+' ORDER BY rowid').fetchall()
                if a!=b: raise ValueError('Participant data changed during migration')
                counts[table]=len(a)
            if after.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('Invalid copied database')
    with store.db() as db:
        db.execute('INSERT INTO study_successors VALUES(?,?)',(source,target))
        db.execute("UPDATE studies SET state='closed' WHERE id=?",(source,))
        db.execute('INSERT OR IGNORE INTO grants SELECT sub,? FROM grants WHERE study=?',(target,source))
        db.execute('UPDATE participant_access SET study=? WHERE study=?',(target,source))
        db.execute('UPDATE shared_campaigns SET study=?,expires=-1,capacity=0 WHERE study=?',(target,source))
        db.execute("UPDATE direct_invitations SET expires=-1 WHERE sub IN (SELECT sub FROM participant_access WHERE study=? AND sub LIKE 'shared-%')",(target,))
        db.execute("UPDATE participant_logins SET expires=-1 WHERE sub IN (SELECT sub FROM participant_access WHERE study=? AND sub LIKE 'shared-%')",(target,))
        after_campaigns=[tuple(r) for r in db.execute('SELECT id,code_hash,enabled,admitted FROM shared_campaigns ORDER BY id')]
        if before_campaigns!=after_campaigns: raise ValueError('Campaign identity or admission count changed')
        store.audit(db,'deployment-operator','permanent_experience_amended',target)
    catalog=read_json(workspace/'versions.json')
    for version in catalog['versions']:
        if version['id']!=target: version['archived']=True
    atomic_json(workspace/'versions.json',catalog)
    receipt=dict(source=source,target=target,protocol_hash=new_manifest['protocol_hash'],scientific_artifacts_identical=True,
                 campaign_codes_and_counts_preserved=True,copied_tables=counts,closes_at=None,capacity=0,expires=-1,
                 created_at=datetime.now(timezone.utc).isoformat())
    atomic_json(root/'persistent-experience-migration.json',receipt)
    return receipt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True)
    args=parser.parse_args()
    config=load_config(Path('/config/runtime.json'))
    if config.get('persistent_experience') is not True: raise ValueError('Explicit persistent policy required')
    root=Path(config['data']);store=CloudStore(root,config['secret'])
    print(json.dumps(prepare(root,store,config,args.source)))

if __name__=='__main__':main()
