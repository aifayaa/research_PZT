"""Explicit collection policy, independent of administrator authentication."""
from datetime import datetime


def review_only(config):
    mode = config.get('collection_mode')
    if mode is None:
        # Preserve existing installations; opening research is an operator action.
        return config.get('auth_mode', 'email_otp') in ('hosted_review', 'email_otp_review')
    if mode not in ('review', 'research'):
        raise ValueError('collection_mode must be review or research')
    if mode == 'research' and config.get('auth_mode') == 'hosted_review':
        raise ValueError('Research requires email OTP administrator authentication')
    return mode == 'review'


def indefinite_qa(kind, persistent_experience):
    return kind == 'qa' and persistent_experience is True


def retention_notice(kind, persistent_experience, closes_at):
    if kind == 'research':
        date = datetime.fromisoformat(closes_at).strftime('%d/%m/%Y') if closes_at else None
        return 'Conservation : trois ans après la clôture de cette étude'+(' prévue le '+date if date else '')+'.'
    if indefinite_qa(kind, persistent_experience):
        return 'Données de test conservées sans échéance automatique, jusqu’à suppression à votre demande ou par le responsable.'
    return 'Conservation : 30 jours après clôture pour cette session de test.'


def complete_participation(response_count, total_trials, has_questionnaire, profile):
    return response_count == total_trials and (not has_questionnaire or bool(
        profile and profile.get('profile_complete') and profile.get('completed_at') is not None
    ))
