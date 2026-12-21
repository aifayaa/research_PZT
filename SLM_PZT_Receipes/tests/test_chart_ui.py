"""Keep presentation invariants in the existing check gate, without a new framework."""
import shutil
import subprocess
import unittest
from pathlib import Path


class ChartPresentationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is required for the frontend check gate')
    def test_invitation_access_is_independent_of_latest_email(self):
        subprocess.run(['node', 'tests/test_chart_ui.js'], cwd=Path(__file__).resolve().parents[1], check=True)

    @unittest.skipUnless(shutil.which('node'), 'Node is required for the frontend check gate')
    def test_shared_entry_and_email_authentication_remain_independent(self):
        for script in ('test_chart_shared_access_ui.js', 'test_chart_access_entry_ui.js', 'test_chart_auth_context_ui.js', 'test_chart_collection_ui.js'):
            with self.subTest(script=script):
                subprocess.run(['node', 'tests/' + script], cwd=Path(__file__).resolve().parents[1], check=True)
