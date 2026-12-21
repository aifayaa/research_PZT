"""Collection gates and calendar retention, using a real SQLite ledger."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from fastapi import HTTPException
from pzt_experiment.collection_policy import review_only, complete_participation, retention_notice
from pzt_experiment.cloud_store import CloudStore
from pzt_experiment.cloud_ops import maintain, deadline
from pzt_experiment.shared_access import SharedAccess
from deploy.chart.research_readiness import inspect
from deploy.chart.apply_translation_corrections import corrected


class CollectionPolicyTests(unittest.TestCase):
    def test_existing_review_stays_closed_explicit_research_preserves_auth_config(self):
        config={'auth_mode':'email_otp_review','review_recipients':['admin@example.invalid']}
        self.assertTrue(review_only(config))
        self.assertFalse(review_only(dict(config,collection_mode='research')))
        self.assertEqual(config['auth_mode'],'email_otp_review')
        for mode in ('',False,'production'):
            with self.assertRaises(ValueError):review_only(dict(config,collection_mode=mode))
        with self.assertRaises(ValueError):review_only({'auth_mode':'hosted_review','collection_mode':'research'})

    def test_complete_participation_requires_final_questionnaire(self):
        self.assertFalse(complete_participation(30,30,True,None))
        self.assertFalse(complete_participation(30,30,True,{'profile_complete':1,'completed_at':None}))
        self.assertFalse(complete_participation(29,30,True,{'profile_complete':1,'completed_at':123}))
        self.assertTrue(complete_participation(30,30,True,{'profile_complete':1,'completed_at':123}))
        self.assertTrue(complete_participation(30,30,False,None))

    def test_research_notice_does_not_inherit_permanent_qa_policy(self):
        self.assertIn('trois ans',retention_notice('research',True,None))
        self.assertIn('sans échéance',retention_notice('qa',True,None))
        self.assertEqual(deadline('2024-02-29T00:00:00+00:00','research'),datetime(2027,2,28,tzinfo=timezone.utc).timestamp())

    def test_research_requires_closing_even_when_qa_is_permanent(self):
        with tempfile.TemporaryDirectory() as root:
            store=CloudStore(Path(root),'synthetic-secret');store.persistent_experience=True
            store.register_study('research','research')
            with self.assertRaises(HTTPException) as error:store.set_study_state('operator','research','open',None,{})
            self.assertEqual(error.exception.status_code,422)
            self.assertEqual(store.study('research')['state'],'draft')
            store.register_study('qa','qa');store.set_study_state('operator','qa','open',None)
            self.assertEqual(store.study('qa')['state'],'open')

    def test_maintenance_erases_expired_research_but_preserves_legacy_qa(self):
        with tempfile.TemporaryDirectory() as root:
            store=CloudStore(Path(root),'synthetic-secret')
            store.now=lambda:datetime(2030,1,2,tzinfo=timezone.utc).timestamp()
            config={'persistent_experience':True,'s3_client':Mock(),'bucket':'synthetic',
                    'shared_access':{'site_key':'synthetic','hostname':'chart.example.invalid'},'turnstile_secret':'synthetic'}
            access=SharedAccess(store,config)
            for sid,kind in (('research','research'),('qa','qa')):
                store.register_study(sid,kind)
                with store.db() as db:db.execute("UPDATE studies SET state='open' WHERE id=?",(sid,))
                campaign=access.create('operator',{'study':sid,'days':None,'capacity':None},False)
                access.join(campaign['code'],'browser-'+sid,'',False)
                with store.db() as db:db.execute("UPDATE studies SET state='closed',closes_at='2026-01-01T00:00:00+00:00' WHERE id=?",(sid,))
            maintain(store,config,Mock())
            with store.db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM grants WHERE study='research'").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT count(*) FROM grants WHERE study='qa'").fetchone()[0],1)
            self.assertTrue(config['s3_client'].put_object.called)

    def test_public_target_switch_does_not_convert_qa_identity(self):
        with tempfile.TemporaryDirectory() as root:
            store=CloudStore(Path(root),'synthetic-secret')
            access=SharedAccess(store,{'shared_access':{'site_key':'synthetic','hostname':'chart.example.invalid'},'turnstile_secret':'synthetic'})
            for sid,kind in (('qa','qa'),('research','research')):
                store.register_study(sid,kind)
                with store.db() as db:db.execute("UPDATE studies SET state='open' WHERE id=?",(sid,))
            qa=access.create('operator',dict(study='qa',days=None,capacity=None,public_entry=True),True)
            old=access.join_public(qa['id'],'same-browser','',True)
            old_sub=store.participant_identity(old['cookie'])['sub']
            access.close('operator',qa['id'])
            research=access.create('operator',dict(study='research',days=None,capacity=None,public_entry=True),False)
            self.assertEqual(access.public_target(False),'research')
            new=access.join_public(research['id'],'same-browser',old['cookie'],False)
            self.assertNotEqual(store.participant_identity(new['cookie'])['sub'],old_sub)
            self.assertEqual(store.participant_identity(old['cookie'])['study'],'qa')

    def test_readiness_lists_missing_decisions_and_never_approves_them(self):
        draft={'settings':{'total_pairs':3,'pairs_per_participant':3,'phases':['ingredients','full'],'target_per_list':6,'recipe_language':'fr'},
               'pairs':[dict(source_id='a',target_id='b',bucket=b) for b in ('strong','low','random')], 'translations':{}}
        gov={'controller':'Université Paris 8 — CHArt','contact':'test@example.invalid','approved':False,'retention_years':3}
        report=inspect({'auth_mode':'email_otp_review'},draft,gov,None)
        self.assertFalse(report['ready']);self.assertEqual(report['unreviewed_recipes'],['a','b'])
        self.assertFalse(gov['approved'])

    def test_translation_correction_rejects_drift_and_requires_new_review(self):
        draft={'translations':{'recipe':dict(title='Old',ingredients=['a'],instructions=['b'],source_sha256='hash',reviewed_by='Prior reviewer',translated_by='Prior translation')}}
        changes=[dict(recipe_id='recipe',source_sha256='hash',changes={'title':dict(before='Old',after='Corrected')})]
        output=corrected(draft,changes)
        self.assertEqual(output['translations']['recipe']['title'],'Corrected')
        self.assertEqual(output['translations']['recipe']['reviewed_by'],'')
        self.assertEqual(draft['translations']['recipe']['reviewed_by'],'Prior reviewer')
        with self.assertRaises(ValueError):corrected(output,changes)
        changes[0]['source_sha256']='different'
        with self.assertRaises(ValueError):corrected(draft,changes)


if __name__=='__main__':unittest.main()
