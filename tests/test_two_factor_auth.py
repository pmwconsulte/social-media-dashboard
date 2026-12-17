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
        self.env = patch.dict(os.environ, {"TOTP_ENCRYPTION_KEY": self.key, "TOTP_RECOVERY_HMAC_KEY": "test-recovery-hmac-key-at-least-32-bytes"})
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

    def test_recovery_codes_have_80_bits_of_entropy_and_hmac_hash(self):
        codes = generate_recovery_codes()
        self.assertEqual(len(codes), 10)
        self.assertEqual(len(set(codes)), 10)
        self.assertTrue(all(len(code.replace("-", "")) == 16 for code in codes))
        self.assertTrue(all(len(code.split("-")) == 4 for code in codes))
        self.assertEqual(len(hash_recovery_code(codes[0])), 64)
        self.assertIsNone(hash_recovery_code("bad"))
        self.assertNotEqual(hash_recovery_code(codes[0]), codes[0])

    def test_recovery_hmac_requires_independent_secret(self):
        code = generate_recovery_codes()[0]
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": ""}):
            with self.assertRaises(RuntimeError):
                hash_recovery_code(code)

    def test_legacy_recovery_hash_only_accepts_old_eight_character_format(self):
        from two_factor_auth import legacy_hash_recovery_code
        self.assertEqual(len(legacy_hash_recovery_code("ABCD-EFGH")), 64)
        self.assertIsNone(legacy_hash_recovery_code("ABCD-EFGH-IJKL-MNOP"))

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
