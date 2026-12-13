
import os
import unittest
from unittest.mock import patch

import payments


class PaymentConfigurationTests(unittest.TestCase):

    @patch.dict(os.environ, {"PAYMENT_AUTOMATION_ENABLED": "true"}, clear=True)
    def test_automation_enabled(self):
        self.assertTrue(payments._enabled())

    @patch.dict(os.environ, {}, clear=True)
    def test_automation_disabled_by_default(self):
        self.assertFalse(payments._enabled())

    @patch.dict(
        os.environ,
        {
            "PAYPAL_CHECKOUT_ENABLED": "true",
            "PAYPAL_MODE": "sandbox",
        },
        clear=True,
    )
    def test_checkout_enabled_in_sandbox(self):
        self.assertTrue(payments._checkout_enabled())

    @patch.dict(
        os.environ,
        {
            "PAYPAL_CHECKOUT_ENABLED": "true",
            "PAYPAL_MODE": "live",
        },
        clear=True,
    )
    def test_checkout_not_enabled_in_live_without_automation(self):
        self.assertFalse(payments._checkout_enabled())

    @patch.dict(os.environ, {"PAYPAL_MODE": "sandbox"}, clear=True)
    def test_sandbox_api_url(self):
        self.assertEqual(
            payments._api_base(),
            "https://api-m.sandbox.paypal.com",
        )

    @patch.dict(os.environ, {"PAYPAL_MODE": "live"}, clear=True)
    def test_live_api_url(self):
        self.assertEqual(
            payments._api_base(),
            "https://api-m.paypal.com",
        )

    @patch.dict(os.environ, {"PAYPAL_MODE": "invalid"}, clear=True)
    def test_invalid_api_mode_is_rejected(self):
        with self.assertRaises(RuntimeError):
            payments._api_base()

    @patch.dict(
        os.environ,
        {"PAYPAL_PLAN_STARTER_ID": "TEST-STARTER-ID"},
        clear=True,
    )
    def test_starter_plan_id(self):
        self.assertEqual(
            payments._plan_id("starter"),
            "TEST-STARTER-ID",
        )

    @patch.dict(os.environ, {}, clear=True)
    def test_missing_plan_id_is_rejected(self):
        with self.assertRaises(RuntimeError):
            payments._plan_id("starter")


class FakePaymentCursor:
    def __init__(self, rows):
        self.rows = list(rows)
        self.queries = []
        self.params = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        self.queries.append(query)
        self.params.append(params)

        if query.lstrip().upper().startswith("UPDATE"):
            self.rowcount = 1

    def fetchone(self):
        if self.rows:
            return self.rows.pop(0)
        return None


class FakePaymentConnection:
    def __init__(self, rows):
        self.fake_cursor = FakePaymentCursor(rows)
        self.commits = 0
        self.rollbacks = 0
        self.closed = 0

    def cursor(self):
        return self.fake_cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed += 1


class PaymentActivationTests(unittest.TestCase):

    def setUp(self):
        self.env_patch = patch.dict(
            os.environ,
            {"PAYPAL_PLAN_STARTER_ID": "TEST-STARTER-ID"},
            clear=True,
        )
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()

    def test_valid_subscription_is_activated(self):
        conn = FakePaymentConnection([
            ("workspace-id",),
            None,
        ])

        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "plan_id": "TEST-STARTER-ID",
            "custom_id": "test-workspace",
            "status": "ACTIVE",
        }

        result = payments._set_active(
            subscription,
            "test-workspace",
            conn=conn,
        )

        self.assertTrue(result)
        self.assertEqual(len(conn.fake_cursor.queries), 4)
        self.assertIn(
            "UPDATE workspaces",
            conn.fake_cursor.queries[3],
        )
        self.assertEqual(conn.commits, 0)
        self.assertEqual(conn.rollbacks, 0)
        self.assertEqual(conn.closed, 0)

    def test_subscription_with_invalid_plan_is_rejected(self):
        conn = FakePaymentConnection([])

        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "plan_id": "UNKNOWN-PLAN",
            "custom_id": "test-workspace",
            "status": "ACTIVE",
        }

        self.assertFalse(
            payments._set_active(
                subscription,
                "test-workspace",
                conn=conn,
            )
        )
        self.assertEqual(len(conn.fake_cursor.queries), 0)

    def test_subscription_without_id_is_rejected(self):
        conn = FakePaymentConnection([])

        subscription = {
            "plan_id": "TEST-STARTER-ID",
            "custom_id": "test-workspace",
            "status": "ACTIVE",
        }

        self.assertFalse(
            payments._set_active(
                subscription,
                "test-workspace",
                conn=conn,
            )
        )
        self.assertEqual(len(conn.fake_cursor.queries), 0)

    def test_missing_workspace_is_rejected(self):
        conn = FakePaymentConnection([None])

        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "plan_id": "TEST-STARTER-ID",
            "custom_id": "test-workspace",
            "status": "ACTIVE",
        }

        self.assertFalse(
            payments._set_active(
                subscription,
                "test-workspace",
                conn=conn,
            )
        )
        self.assertEqual(len(conn.fake_cursor.queries), 2)

    def test_subscription_already_claimed_by_another_workspace_is_rejected(self):
        conn = FakePaymentConnection([
            ("workspace-id",),
            ("another-workspace-id",),
        ])

        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "plan_id": "TEST-STARTER-ID",
            "custom_id": "test-workspace",
            "status": "ACTIVE",
        }

        self.assertFalse(
            payments._set_active(
                subscription,
                "test-workspace",
                conn=conn,
            )
        )
        self.assertEqual(len(conn.fake_cursor.queries), 3)
        self.assertFalse(
            any(
                query.lstrip().upper().startswith("UPDATE")
                for query in conn.fake_cursor.queries
            )
        )

class PaymentDeactivationTests(unittest.TestCase):

    def setUp(self):
        self.conn = FakePaymentConnection([])

    def test_cancelled_subscription_is_deactivated(self):
        self._assert_subscription_deactivated(
            "BILLING.SUBSCRIPTION.CANCELLED",
            "CANCELLED",
            "cancelled",
        )

    def test_suspended_subscription_is_deactivated(self):
        self._assert_subscription_deactivated(
            "BILLING.SUBSCRIPTION.SUSPENDED",
            "SUSPENDED",
            "suspended",
        )

    def test_expired_subscription_is_deactivated(self):
        self._assert_subscription_deactivated(
            "BILLING.SUBSCRIPTION.EXPIRED",
            "EXPIRED",
            "expired",
        )

    def _assert_subscription_deactivated(
        self,
        event_type,
        provider_status,
        expected_status,
    ):
        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "custom_id": "test-workspace",
            "status": provider_status,
        }

        result = payments._set_inactive(
            subscription,
            event_type,
            conn=self.conn,
        )

        self.assertTrue(result)
        self.assertEqual(len(self.conn.fake_cursor.queries), 1)
        self.assertIn(
            "UPDATE workspaces",
            self.conn.fake_cursor.queries[0],
        )
        self.assertEqual(
            self.conn.fake_cursor.params[0],
            (
                expected_status,
                "I-TEST-SUBSCRIPTION",
                "test-workspace",
                "I-TEST-SUBSCRIPTION",
            ),
        )
        self.assertEqual(self.conn.commits, 0)
        self.assertEqual(self.conn.rollbacks, 0)
        self.assertEqual(self.conn.closed, 0)

    def test_missing_subscription_id_is_rejected(self):
        subscription = {
            "custom_id": "test-workspace",
            "status": "CANCELLED",
        }

        self.assertFalse(
            payments._set_inactive(
                subscription,
                "BILLING.SUBSCRIPTION.CANCELLED",
                conn=self.conn,
            )
        )
        self.assertEqual(len(self.conn.fake_cursor.queries), 0)

    def test_unknown_event_is_rejected(self):
        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "custom_id": "test-workspace",
            "status": "CANCELLED",
        }

        self.assertFalse(
            payments._set_inactive(
                subscription,
                "BILLING.SUBSCRIPTION.UNKNOWN",
                conn=self.conn,
            )
        )
        self.assertEqual(len(self.conn.fake_cursor.queries), 0)

    def test_mismatched_provider_status_is_rejected(self):
        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "custom_id": "test-workspace",
            "status": "ACTIVE",
        }

        self.assertFalse(
            payments._set_inactive(
                subscription,
                "BILLING.SUBSCRIPTION.CANCELLED",
                conn=self.conn,
            )
        )
        self.assertEqual(len(self.conn.fake_cursor.queries), 0)

    def test_missing_custom_id_is_rejected(self):
        subscription = {
            "id": "I-TEST-SUBSCRIPTION",
            "status": "CANCELLED",
        }

        self.assertFalse(
            payments._set_inactive(
                subscription,
                "BILLING.SUBSCRIPTION.CANCELLED",
                conn=self.conn,
            )
        )

        self.assertEqual(len(self.conn.fake_cursor.queries), 0)

if __name__ == "__main__":
    unittest.main()
