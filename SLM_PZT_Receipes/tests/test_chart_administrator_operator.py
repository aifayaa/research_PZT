import unittest
import json
from pathlib import Path

from deploy.chart.manage_administrators import Refused, grant, list_administrators, plan_add, revoke


def user(name, email, *, confirmed=True, enabled=True, verified=True):
    return {
        "Username": name,
        "Enabled": enabled,
        "UserStatus": "CONFIRMED" if confirmed else "UNCONFIRMED",
        "Attributes": [
            {"Name": "email", "Value": email},
            {"Name": "email_verified", "Value": "true" if verified else "false"},
        ],
    }


class FakeCognito:
    def __init__(self, users, admins=()):
        self.users = {item["Username"]: item for item in users}
        self.admins = set(admins)
        self.added = []
        self.removed = []

    def list_users(self, **kwargs):
        email = kwargs["Filter"].split('"')[1]
        return {"Users": [item for item in self.users.values() if dict((a["Name"], a["Value"]) for a in item["Attributes"])["email"] == email]}

    def admin_list_groups_for_user(self, **kwargs):
        return {"Groups": [{"GroupName": "administrators"}] if kwargs["Username"] in self.admins else []}

    def list_users_in_group(self, **kwargs):
        return {"Users": [self.users[name] for name in sorted(self.admins)]}

    def admin_add_user_to_group(self, **kwargs):
        self.added.append(kwargs)
        self.admins.add(kwargs["Username"])

    def admin_remove_user_from_group(self, **kwargs):
        self.removed.append(kwargs)
        self.admins.remove(kwargs["Username"])


class AdministratorOperatorTests(unittest.TestCase):
    def test_sender_allowlist_change_versions_the_review_alias(self):
        template = json.loads((Path(__file__).parents[1] / "deploy/chart/resend-stack.json").read_text())
        description = template["Resources"]["SenderVersion"]["Properties"]["Description"]["Fn::Sub"]
        self.assertIn("${ReviewRecipients}", description)
        self.assertLessEqual(template["Parameters"]["ReviewRecipients"]["MaxLength"], 200)

    def test_plan_requires_confirmed_verified_enabled_identity(self):
        missing = FakeCognito([])
        self.assertEqual(plan_add(missing, "new@example.com")["next_action"], "allowlist_then_email_code_login")
        pending = FakeCognito([user("new", "new@example.com", confirmed=False)])
        self.assertFalse(plan_add(pending, "new@example.com")["ready_to_promote"])
        unverified = FakeCognito([user("new", "new@example.com", verified=False)])
        self.assertEqual(plan_add(unverified, "new@example.com")["next_action"], "complete_email_verification")

    def test_grant_is_explicit_and_idempotent(self):
        client = FakeCognito([user("owner", "owner@example.com"), user("new", "new@example.com")], {"owner"})
        result = grant(client, "new@example.com", "new@example.com")
        self.assertTrue(result["changed"])
        self.assertTrue(result["administrator"])
        self.assertEqual(len(client.added), 1)
        result = grant(client, "new@example.com", "new@example.com")
        self.assertFalse(result["changed"])
        self.assertEqual(len(client.added), 1)

    def test_grant_refuses_unverified_or_wrong_confirmation(self):
        client = FakeCognito([user("new", "new@example.com", verified=False)])
        with self.assertRaisesRegex(Refused, "complete_email_verification"):
            grant(client, "new@example.com", "new@example.com")
        with self.assertRaisesRegex(Refused, "confirmation_email_mismatch"):
            grant(client, "new@example.com", "other@example.com")

    def test_revoke_refuses_last_active_administrator(self):
        client = FakeCognito([user("owner", "owner@example.com")], {"owner"})
        with self.assertRaisesRegex(Refused, "last_active_administrator"):
            revoke(client, "owner@example.com", "owner@example.com")

    def test_revoke_preserves_another_active_administrator(self):
        client = FakeCognito([user("owner", "owner@example.com"), user("other", "other@example.com")], {"owner", "other"})
        result = revoke(client, "other@example.com", "other@example.com")
        self.assertTrue(result["changed"])
        self.assertFalse(result["administrator"])
        self.assertEqual([item["email"] for item in list_administrators(client)], ["owner@example.com"])


if __name__ == "__main__":
    unittest.main()
