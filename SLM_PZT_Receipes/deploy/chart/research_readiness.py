"""Read-only research readiness report. Never creates approvals or opens a study."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from pzt_experiment.collection_policy import review_only


def inspect(config, draft, governance, closes_at, now=None):
    blockers = []
    now = now or datetime.now(timezone.utc)
    try:
        if review_only(config):
            blockers.append('Le runtime est encore en mode de revue. Préparer collection_mode=research.')
    except ValueError as error:
        blockers.append(str(error))
    if config.get('participant_access') != 'invitation' or not config.get('shared_access'):
        blockers.append('Configurer l’accès participant sans compte et Turnstile.')
    try:
        closing = datetime.fromisoformat(closes_at)
        if not closing.tzinfo or not 0 < (closing-now).total_seconds() <= 366*86400:
            raise ValueError()
    except (ValueError, TypeError):
        blockers.append('Date de clôture future avec fuseau obligatoire (maximum un an).')
    if governance.get('approved') is not True:
        blockers.append('Le dossier n’a pas été attesté par le responsable.')
    for field in ('controller','contact','consent_text','ethics_review','corpus_rights_review','lawful_basis','retention_justification'):
        if not isinstance(governance.get(field), str) or len(governance[field].strip()) < 5:
            blockers.append('Référence ou information manquante : '+field)
    if governance.get('retention_years') != 3:
        blockers.append('La conservation décidée est de trois ans après clôture.')
    if config.get('research_controller') != governance.get('controller') or config.get('research_contact') != governance.get('contact'):
        blockers.append('Aligner le responsable et le contact des écrans publics avec le dossier.')
    settings = draft['settings']
    selected = [p for bucket in ('strong','low','random') for p in
                [p for p in draft['pairs'] if p['bucket'] == bucket][:settings['total_pairs']//3]]
    used = sorted({p[key] for p in selected for key in ('source_id','target_id')})
    missing = []
    if settings['recipe_language'] == 'fr':
        missing = [rid for rid in used if not draft.get('translations',{}).get(rid,{}).get('reviewed_by','').strip()]
        if missing:
            blockers.append(f'Relecture humaine non documentée pour {len(missing)} recettes utilisées.')
    return dict(ready=not blockers, blockers=blockers, unreviewed_recipes=missing,
                used_recipes=len(used), total_pairs=settings['total_pairs'],
                evaluations_per_participant=settings['pairs_per_participant']*len(settings['phases']),
                target_complete_participations=settings['total_pairs']//settings['pairs_per_participant']*settings['target_per_list'],
                notice='La présence des références ne certifie pas leur validité. Aucun avis ni accord n’est créé par cet outil.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ('config','draft','governance'):
        parser.add_argument('--'+arg,type=Path,required=True)
    parser.add_argument('--closes-at',required=True)
    args=parser.parse_args()
    report=inspect(*(json.loads(p.read_text()) for p in (args.config,args.draft,args.governance)),args.closes_at)
    print(json.dumps(report,ensure_ascii=False,indent=2))
    raise SystemExit(0 if report['ready'] else 2)


if __name__=='__main__': main()
