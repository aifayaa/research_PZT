"""Prepare a NEW release from a verified backup; archive old scientific versions."""
import argparse
from datetime import datetime, timezone, timedelta
import copy
from pathlib import Path

from pzt_experiment.cloud import load_config
from pzt_experiment.cloud_ops import restore
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.configuration import Draft, freeze, preview
from pzt_experiment.io import read_json
from pzt_experiment.workbench import atomic_json


def amend(root, store, baseline, verification, review_sub=None, example_journey=False, direct_invitations=False, email_invitations=False, ui_refactor=False, ui_revision=1, pair_blocked_two_phase=False):
    """After restore to an absent destination. Original manifests remain byte-identical."""
    workspace=root/'workbench'
    catalog=read_json(workspace/'versions.json')
    reason='Exemple explicatif et profil initial v4' if example_journey else 'Connexion email et profil culinaire v1'
    if direct_invitations:
        if not example_journey:
            raise ValueError('Les invitations directes exigent le parcours example-v4')
        reason='Invitations personnelles sans compte v1'
    if email_invitations:
        if not direct_invitations:
            raise ValueError('Email invitations require the direct invitation journey')
        reason='Invitations email : aperçu, confirmation et livraison v1'
    if ui_refactor:
        if not email_invitations:
            raise ValueError('UI refactor requires the existing email invitation journey')
        if type(ui_revision) is not int or ui_revision<1:
            raise ValueError('UI revision must be a positive integer')
        reason='Parcours administration et participant : clarté UI v'+str(ui_revision)
    if pair_blocked_two_phase and (not ui_refactor or not example_journey):
        raise ValueError('The pair-blocked two-phase instrument requires an example-journey UI release')
    if any(v.get('reason')==reason for v in catalog['versions']):
        raise ValueError('Cet amendement existe déjà ; ne pas le dupliquer')
    with store.db() as db:
        if db.execute("SELECT 1 FROM studies WHERE kind='research' AND state='open'").fetchone():
            raise ValueError('Clôturez la collecte réelle avant toute migration')
        if review_sub and not db.execute("SELECT 1 FROM accounts WHERE sub=? AND deleting=0",(review_sub,)).fetchone():
            raise ValueError('Le compte de revue doit déjà exister dans la sauvegarde')
    draft=Draft.model_validate(read_json(workspace/'experience.json')).model_dump()
    if example_journey:
        from pzt_experiment.configuration import EXAMPLE_QUESTION_FR
        draft['journey']='example-v4'
        draft['settings']['question']=EXAMPLE_QUESTION_FR
    if pair_blocked_two_phase:
        draft['settings']['phases']=['ingredients','full']
    identifier=datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+('-example-v4' if example_journey else '-email-profile')
    if direct_invitations:
        identifier+='-invitations'
    if ui_refactor:
        identifier+='-ui-v'+str(ui_revision)
    manifest=freeze(draft,baseline,verification,workspace/'versions'/identifier/'pool',reason=reason,parent=catalog['active'])
    with store.db() as db:
        db.execute('DELETE FROM logins')
        db.execute('DELETE FROM oauth')
        db.execute('DELETE FROM email_flows')
        db.execute('DELETE FROM participant_logins')
        db.execute('UPDATE direct_invitations SET revoked=1')
        # Retired app-level TOTP keys must not survive in the new active data space.
        db.execute('DELETE FROM admin_mfa')
        for v in catalog['versions']:
            v['archived']=True
            db.execute("UPDATE studies SET state='closed',closes_at=COALESCE(closes_at,?) WHERE id=?",(datetime.now(timezone.utc).isoformat(),v['id']))
    version=dict(id=identifier,title=draft['settings']['title'],reason=reason,protocol_hash=manifest['protocol_hash'],kind='research',**preview(draft))
    catalog['versions'].append(version);catalog['active']=identifier
    atomic_json(workspace/'experience.json',draft)
    atomic_json(workspace/'versions.json',catalog)
    store.register_study(identifier,'research')
    result = dict(study=identifier,state='draft',archived_versions=len(catalog['versions'])-1,non_claim='No human collection opened; archived versions require their original image for runtime replay')
    if review_sub:
        review_id=identifier+'-review'
        review_draft=copy.deepcopy(draft)
        review_draft['settings'].update(total_pairs=6,pairs_per_participant=3,phases=['ingredients','full'] if pair_blocked_two_phase else ['titles','ingredients','full'],minimum_per_list=1,target_per_list=1)
        review_manifest=freeze(review_draft,baseline,verification,workspace/'versions'/review_id/'pool',reason='Revue privée : profil culinaire',parent=identifier)
        catalog['versions'].append(dict(id=review_id,title='Revue privée : parcours court',reason='Revue privée : profil culinaire',protocol_hash=review_manifest['protocol_hash'],kind='qa',**preview(review_draft)))
        catalog['active']=review_id
        atomic_json(workspace/'versions.json',catalog)
        store.register_study(review_id,'qa')
        store.set_study_state('deployment-operator',review_id,'open',(datetime.now(timezone.utc)+timedelta(days=7)).isoformat())
        token=store.invite('deployment-operator',review_id,store.now()+3600)
        store.redeem(review_sub,token)
        result.update(review_study=review_id,review_url='/etudes/'+review_id+'/',review_trials=review_draft['settings']['pairs_per_participant']*len(review_draft['settings']['phases']))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--backup',required=True)
    parser.add_argument('--destination',type=Path,required=True)
    parser.add_argument('--review-sub',help='Existing Cognito administrator subject, checked by operator before migration')
    parser.add_argument('--example-journey',action='store_true')
    parser.add_argument('--direct-invitations',action='store_true')
    parser.add_argument('--email-invitations',action='store_true')
    parser.add_argument('--ui-refactor',action='store_true',help='Freeze a distinct UI instrument; preserve scientific settings and archive previous versions')
    parser.add_argument('--ui-revision',type=int,default=1,help='Explicit immutable UI revision; never rewrite an existing frozen instrument')
    parser.add_argument('--pair-blocked-two-phase',action='store_true',help='For the new example journey only: titles remain visible, but trials are ingredients then full within each pair')
    args=parser.parse_args()
    config=load_config(args.config)
    restore(config,args.backup,args.destination)
    store=CloudStore(args.destination,config['secret'])
    print(amend(args.destination,store,Path(config['baseline']),Path(config['verification']),args.review_sub,args.example_journey,args.direct_invitations,args.email_invitations,args.ui_refactor,args.ui_revision,args.pair_blocked_two_phase))


if __name__=='__main__':main()
