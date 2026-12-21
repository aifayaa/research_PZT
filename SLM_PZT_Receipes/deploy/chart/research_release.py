"""Create a fresh public research study on an OFFLINE COPY; retain QA archives.

Never execute on the live mount. Discard the entire candidate copy on failure.
No QA responses, consent or identities are converted into research participants.
"""
import argparse
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path

from deploy.chart.research_readiness import inspect


def prepare(root, store, config, source, governance, closes_at, expected_draft_digest):
    from pzt_experiment.configuration import Draft, freeze, preview
    from pzt_experiment.io import digest, file_hash, read_json
    from pzt_experiment.server import create_app
    from pzt_experiment.shared_access import SharedAccess
    from pzt_experiment.workbench import atomic_json

    root=Path(root)
    workspace=root/'workbench'
    catalog_path=workspace/'versions.json'
    receipt_path=root/'research-opening.json'
    if receipt_path.exists(): raise ValueError('Research release already prepared')
    draft_raw=read_json(workspace/'experience.json')
    if digest(draft_raw)!=expected_draft_digest: raise ValueError('Draft changed')
    draft=Draft.model_validate(draft_raw).model_dump()
    report=inspect(config,draft,governance,closes_at)
    if not report['ready']: raise ValueError('; '.join(report['blockers']))
    catalog=read_json(catalog_path)
    if catalog['active']!=source: raise ValueError('Active source changed')
    access=SharedAccess(store,config)
    with store.db() as db:
        old=db.execute('SELECT * FROM studies WHERE id=?',(source,)).fetchone()
        if not old or old['kind']!='qa' or old['state']!='open': raise ValueError('Expected active QA source')
        if db.execute("SELECT 1 FROM studies WHERE kind='research' AND state='open'").fetchone(): raise ValueError('A research collection is already open')
        public=db.execute('SELECT * FROM shared_campaigns WHERE enabled=1 AND public_entry=1').fetchall()
        if len(public)!=1 or public[0]['study']!=source: raise ValueError('Expected the unique public QA campaign')
        campaign_id=public[0]['id']
        tables=[r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        preserved={t:[tuple(r) for r in db.execute('SELECT * FROM "'+t.replace('"','""')+'" ORDER BY rowid')]
                   for t in tables if t not in ('studies','shared_campaigns','audit')}
    historical={p:file_hash(p) for p in (workspace/'versions').rglob('*') if p.is_file()}
    identifier=datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+'-research-'+secrets.token_hex(3)
    folder=workspace/'versions'/identifier
    manifest=freeze(draft,Path(config['baseline']),Path(config['verification']),folder/'pool',
                    reason='Collecte publique SMeLT — nouvelle base scientifique',parent=source)
    store.persistent_experience=config.get('persistent_experience') is True
    store.register_study(identifier,'research')
    store.set_study_state('deployment-operator',identifier,'open',closes_at,governance)
    # Full application checks: reviewed translations, frozen hashes, governance.
    create_app(folder/'pool',folder/'responses.sqlite3',config['secret'],baseline=Path(config['baseline']),
               mode='experiment',governance=dict(governance,retention_days=1096),cloud=store)
    import sqlite3
    with sqlite3.connect(folder/'responses.sqlite3') as db:
        if db.execute('SELECT count(*) FROM sessions').fetchone()[0] or db.execute('SELECT count(*) FROM responses').fetchone()[0]:
            raise ValueError('Research database is not empty')
    # Old versions remain immutable and available with their original image.
    for version in catalog['versions']:
        version['archived']=True
    catalog['versions'].append(dict(id=identifier,title=draft['settings']['title'],
        reason='Collecte publique SMeLT — nouvelle base scientifique',kind='research',
        protocol_hash=manifest['protocol_hash'],**preview(draft)))
    catalog['active']=identifier
    with store.db() as db:
        old_qa_ids=[row[0] for row in db.execute("SELECT id FROM studies WHERE kind='qa' AND state='open'")]
    for old_qa_id in old_qa_ids:
        store.set_study_state('deployment-operator',old_qa_id,'closed')
    access.close('deployment-operator',campaign_id)
    public_result=access.create('deployment-operator',dict(study=identifier,days=None,capacity=None,public_entry=True),False)
    with store.db() as db:
        for table,expected in preserved.items():
            actual=[tuple(r) for r in db.execute('SELECT * FROM "'+table.replace('"','""')+'" ORDER BY rowid')]
            if actual!=expected: raise ValueError('Historical identities or records changed: '+table)
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or db.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('Identity database integrity failed')
    if any(file_hash(p)!=expected for p,expected in historical.items()): raise ValueError('Historical file changed')
    atomic_json(catalog_path,catalog)
    receipt=dict(source=source,target=identifier,protocol_hash=manifest['protocol_hash'],
                 research_sessions=0,research_responses=0,public_campaign=public_result['id'],
                 closes_at=closes_at,retention_years=3,qa_data_imported=False,
                 historical_files_preserved=len(historical),readiness=report)
    atomic_json(receipt_path,receipt)
    return receipt


def main():
    from pzt_experiment.cloud import load_config
    from pzt_experiment.cloud_store import CloudStore
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--governance',type=Path,required=True)
    parser.add_argument('--source',required=True)
    parser.add_argument('--expected-draft-digest',required=True)
    parser.add_argument('--closes-at',required=True)
    parser.add_argument('--offline-copy',action='store_true',required=True)
    args=parser.parse_args()
    config=load_config(args.config)
    root=Path(config['data'])
    result=prepare(root,CloudStore(root,config['secret']),config,args.source,
                   json.loads(args.governance.read_text()),args.closes_at,args.expected_draft_digest)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__': main()
