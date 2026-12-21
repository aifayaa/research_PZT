"""Enable the explicitly selected QA campaign on an OFFLINE COPY of live data.

Run after taking a quiescent copy, never on the live data mount. An instrument
amendment preserves scientific artifacts, responses, cookies and old URLs. Only
the designated campaign's public_entry flag changes; quotas and expiry remain.
Discard the candidate copy on failure: filesystem and SQLite are not one transaction.
"""
from pathlib import Path

from pzt_experiment.shared_access import SharedAccess

REASON = 'Accès public sans saisie de code - 29 novembre 2026'
RECEIPT = 'public-entry-migration.json'


def enable_public_entry(store, campaign_id, study_id):
    """Explicit, atomic admission-policy change; never opens a study."""
    with store.db() as db:
        campaign = db.execute('SELECT * FROM shared_campaigns WHERE id=?', (campaign_id,)).fetchone()
        study = db.execute('SELECT * FROM studies WHERE id=?', (study_id,)).fetchone()
        if not campaign or campaign['study'] != study_id or not campaign['enabled']:
            raise ValueError('Expected the enabled campaign of the amended study')
        if not study or study['kind'] != 'qa' or study['state'] != 'open' or study['closes_at'] is not None:
            raise ValueError('Expected the open permanent QA study')
        if campaign['expires'] != -1 and campaign['expires'] <= store.now():
            raise ValueError('Campaign expired; do not reopen implicitly')
        if db.execute("SELECT 1 FROM studies WHERE kind='research' AND state='open'").fetchone():
            raise ValueError('Research must remain closed')
        if db.execute('SELECT 1 FROM shared_campaigns WHERE public_entry=1 AND enabled=1 AND id!=?', (campaign_id,)).fetchone():
            raise ValueError('Another public campaign already exists')
        before = dict(campaign)
        db.execute('UPDATE shared_campaigns SET public_entry=1 WHERE id=?', (campaign_id,))
        after = dict(db.execute('SELECT * FROM shared_campaigns WHERE id=?', (campaign_id,)).fetchone())
        if after != dict(before, public_entry=1):
            raise ValueError('Unexpected campaign change')
        store.audit(db, 'deployment-operator', 'campaign_public_entry_enabled', campaign_id)
    return {'campaign': campaign_id, 'study': study_id, 'public_entry': True,
            'capacity': after['capacity'], 'admitted': after['admitted'], 'expires': after['expires']}


def prepare(root, store, config, source):
    from deploy.chart import access_entry_release as amendment
    from pzt_experiment.workbench import atomic_json

    access = SharedAccess(store, config)  # Adds default-private column on the copy.
    with store.db() as db:
        campaigns = db.execute('SELECT * FROM shared_campaigns WHERE study=? AND enabled=1', (source,)).fetchall()
        if len(campaigns) != 1:
            raise ValueError('Expected exactly one enabled source campaign')
        campaign = campaigns[0]
        access.open_study(db.execute('SELECT * FROM studies WHERE id=?', (source,)).fetchone(), True)
        if campaign['expires'] != -1 and campaign['expires'] <= store.now():
            raise ValueError('Campaign expired')
        if db.execute('SELECT 1 FROM shared_campaigns WHERE public_entry=1 AND enabled=1 AND id!=?', (campaign['id'],)).fetchone():
            raise ValueError('Another public campaign already exists')
        campaign_id = campaign['id']
    receipt = amendment.prepare(root, store, config, source, reason=REASON, receipt_name=RECEIPT)
    receipt['public_access'] = enable_public_entry(store, campaign_id, receipt['target'])
    receipt['campaign_codes_and_policies_preserved'] = False
    receipt['campaign_limits_counters_and_private_codes_preserved'] = True
    receipt['research_open'] = False
    atomic_json(Path(root) / RECEIPT, receipt)
    return receipt


def main():
    import argparse
    import json
    from pzt_experiment.cloud import load_config
    from pzt_experiment.cloud_store import CloudStore

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--offline-copy', action='store_true', required=True)
    args = parser.parse_args()
    config = load_config(args.config)
    root = Path(config['data'])
    print(json.dumps(prepare(root, CloudStore(root, config['secret']), config, args.source)))


if __name__ == '__main__':
    main()
