import unittest

from social_identity import (
    SocialIdentityConflict,
    reconnect_social_account,
)


class FakeCursor:
    def __init__(self, external_rows=None, username_rows=None, rowcount=1):
        self.external_rows = external_rows or []
        self.username_rows = username_rows or []
        self.rowcount = rowcount
        self.calls = []
        self._all = []

    def execute(self, query, params=None):
        normalized = " ".join(query.split()).lower()
        self.calls.append((normalized, params))

        if normalized.startswith("select id, username"):
            self._all = list(self.external_rows)
        elif normalized.startswith("select id, external_account_id"):
            self._all = list(self.username_rows)

    def fetchall(self):
        return self._all


class SocialIdentityReconnectTests(unittest.TestCase):

    def kwargs(self):
        return {
            "workspace_id": "workspace-1",
            "platform": "Instagram",
            "external_account_id": "17841400000000000",
            "username": "new-brand",
            "display_name": "New Brand",
            "encrypted_token": "new-encrypted-token",
        }

    def update_calls(self, cur):
        return [
            (query, params)
            for query, params in cur.calls
            if query.startswith("update social_accounts")
        ]

    def test_reconnect_updates_existing_row_and_returns_same_id(self):
        cur = FakeCursor(
            external_rows=[
                ("existing-id", "old-brand", False, "connected")
            ]
        )

        result = reconnect_social_account(cur, **self.kwargs())

        self.assertEqual(result, "existing-id")
        updates = self.update_calls(cur)
        self.assertEqual(len(updates), 1)

        query, params = updates[0]
        self.assertIn("access_token = %s", query)
        self.assertIn("is_active = true", query)
        self.assertIn("connection_status = 'connected'", query)
        self.assertNotIn("last_sync_at", query)
        self.assertNotIn("external_account_id =", query)
        self.assertEqual(params[0:3], (
            "new-brand", "New Brand", "new-encrypted-token"
        ))
        self.assertEqual(params[3], "existing-id")

    def test_reconnect_returns_none_when_identity_does_not_exist(self):
        cur = FakeCursor()

        result = reconnect_social_account(cur, **self.kwargs())

        self.assertIsNone(result)
        self.assertEqual(self.update_calls(cur), [])

    def test_reconnect_rejects_duplicate_external_identity(self):
        cur = FakeCursor(
            external_rows=[
                ("id-1", "brand", True, "connected"),
                ("id-2", "brand", True, "connected"),
            ]
        )

        with self.assertRaises(SocialIdentityConflict):
            reconnect_social_account(cur, **self.kwargs())

        self.assertEqual(self.update_calls(cur), [])

    def test_reconnect_rejects_passive_linked_identity(self):
        cur = FakeCursor(
            external_rows=[
                ("passive-id", "brand", False, "linked")
            ]
        )

        with self.assertRaises(SocialIdentityConflict):
            reconnect_social_account(cur, **self.kwargs())

        self.assertEqual(self.update_calls(cur), [])

    def test_reconnect_rejects_username_owned_by_another_identity(self):
        cur = FakeCursor(
            external_rows=[
                ("existing-id", "old-brand", False, "connected")
            ],
            username_rows=[
                ("other-id", "different-external-id")
            ],
        )

        with self.assertRaises(SocialIdentityConflict):
            reconnect_social_account(cur, **self.kwargs())

        self.assertEqual(self.update_calls(cur), [])

    def test_reconnect_requires_encrypted_token(self):
        cur = FakeCursor(
            external_rows=[
                ("existing-id", "old-brand", False, "connected")
            ]
        )
        values = self.kwargs()
        values["encrypted_token"] = ""

        with self.assertRaises(ValueError):
            reconnect_social_account(cur, **values)

        self.assertEqual(self.update_calls(cur), [])

    def test_reconnect_rejects_failed_update(self):
        cur = FakeCursor(
            external_rows=[
                ("existing-id", "old-brand", False, "connected")
            ],
            rowcount=0,
        )

        with self.assertRaises(SocialIdentityConflict):
            reconnect_social_account(cur, **self.kwargs())


    def test_reconnect_rejects_pending_blank_null_and_unknown_statuses(self):
        for status in ("pending", "unknown", "", None):
            with self.subTest(connection_status=status):
                cur = FakeCursor(
                    external_rows=[
                        ("existing-id", "old-brand", False, status)
                    ]
                )

                with self.assertRaises(SocialIdentityConflict):
                    reconnect_social_account(cur, **self.kwargs())

                self.assertEqual(self.update_calls(cur), [])

if __name__ == "__main__":
    unittest.main()
