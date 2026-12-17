import os
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from two_factor_auth import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_code,
    provisioning_uri,
    role_requires_mfa,
    verify_totp,
)


class TotpPrimitiveTests(unittest.TestCase):
    def setUp(self):
        self.key = Fernet.generate_key().decode("ascii")
        self.env = patch.dict(os.environ, {"TOTP_ENCRYPTION_KEY": self.key})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_secret_round_trip_is_encrypted(self):
        secret = generate_totp_secret()
        encrypted = encrypt_totp_secret(secret)
        self.assertNotEqual(secret, encrypted)
        self.assertEqual(decrypt_totp_secret(encrypted), secret)

    def test_totp_verification_accepts_current_code_and_rejects_invalid(self):
        import pyotp

        secret = generate_totp_secret()
        self.assertTrue(verify_totp(secret, pyotp.TOTP(secret).now()))
        self.assertFalse(verify_totp(secret, "invalid"))
        self.assertFalse(verify_totp(secret, "12345"))

    def test_provisioning_uri_contains_issuer_and_account(self):
        uri = provisioning_uri(generate_totp_secret(), "owner@example.com")
        self.assertIn("PMW", uri)
        self.assertIn("owner", uri)

    def test_recovery_codes_are_unique_and_hash_without_separators(self):
        codes = generate_recovery_codes()
        self.assertEqual(len(codes), 10)
        self.assertEqual(len(set(codes)), 10)
        self.assertEqual(len(hash_recovery_code(codes[0])), 64)
        self.assertIsNone(hash_recovery_code("bad"))

    def test_encryption_fails_closed_without_key(self):
        with patch.dict(os.environ, {"TOTP_ENCRYPTION_KEY": ""}):
            with self.assertRaises(RuntimeError):
                encrypt_totp_secret("secret")

    def test_role_policy(self):
        for role in ("owner", "admin", "billing_manager"):
            self.assertTrue(role_requires_mfa(role))
        for role in ("manager", "member", None):
            self.assertFalse(role_requires_mfa(role))


if __name__ == "__main__":
    unittest.main()
