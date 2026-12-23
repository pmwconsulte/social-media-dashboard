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
    totp_replay_subject_key,
    require_valid_enabled_totp_secret,
    validate_admin_totp_secret,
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

    def test_recovery_hmac_requires_configured_secret(self):
        code = generate_recovery_codes()[0]
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "não está configurada"):
                hash_recovery_code(code)

    def test_recovery_hmac_rejects_secret_shorter_than_32_bytes(self):
        code = generate_recovery_codes()[0]
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": "x" * 31}):
            with self.assertRaisesRegex(RuntimeError, "32 bytes"):
                hash_recovery_code(code)

    def test_recovery_hmac_accepts_secret_of_exactly_32_bytes(self):
        code = generate_recovery_codes()[0]
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": "x" * 32}):
            self.assertEqual(len(hash_recovery_code(code)), 64)

    def test_recovery_hmac_counts_utf8_bytes_not_characters(self):
        code = generate_recovery_codes()[0]
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": "é" * 16}):
            self.assertEqual(len(hash_recovery_code(code)), 64)
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": "é" * 15}):
            with self.assertRaisesRegex(RuntimeError, "32 bytes"):
                hash_recovery_code(code)

    def test_recovery_hmac_rejects_surrounding_whitespace(self):
        code = generate_recovery_codes()[0]
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": " " + "x" * 32}):
            with self.assertRaisesRegex(RuntimeError, "espaços"):
                hash_recovery_code(code)

    def test_recovery_hmac_rejects_control_characters(self):
        code = generate_recovery_codes()[0]
        with patch.dict(os.environ, {"TOTP_RECOVERY_HMAC_KEY": "x" * 31 + "\n"}):
            with self.assertRaisesRegex(RuntimeError, "controlo"):
                hash_recovery_code(code)

    def test_legacy_recovery_hash_only_accepts_old_eight_character_format(self):
        from two_factor_auth import legacy_hash_recovery_code
        self.assertEqual(len(legacy_hash_recovery_code("ABCD-EFGH")), 64)
        self.assertIsNone(legacy_hash_recovery_code("ABCD-EFGH-IJKL-MNOP"))

    def test_encryption_fails_closed_without_key(self):
        with patch.dict(os.environ, {"TOTP_ENCRYPTION_KEY": ""}):
            with self.assertRaises(RuntimeError):
                encrypt_totp_secret("secret")

    def test_totp_replay_subject_key_is_stable_for_user_identity(self):
        login_key = totp_replay_subject_key(user_id="user-123", username="owner@example.com")
        reconfigure_key = totp_replay_subject_key(user_id="user-123")
        self.assertEqual(login_key, reconfigure_key)
        self.assertNotEqual(login_key, totp_replay_subject_key(user_id="user-456"))

    def test_totp_replay_subject_key_rejects_missing_identity(self):
        with self.assertRaises(ValueError):
            totp_replay_subject_key()

    def test_disabled_totp_does_not_require_secret(self):
        self.assertFalse(require_valid_enabled_totp_secret(False, None))

    def test_enabled_totp_requires_encrypted_secret(self):
        with self.assertRaises(ValueError):
            require_valid_enabled_totp_secret(True, None)

    def test_enabled_totp_rejects_undecryptable_secret(self):
        with self.assertRaises(ValueError):
            require_valid_enabled_totp_secret(True, "not-a-valid-fernet-token")

    def test_enabled_totp_accepts_valid_encrypted_secret(self):
        secret = generate_totp_secret()
        encrypted = encrypt_totp_secret(secret)
        self.assertTrue(require_valid_enabled_totp_secret(True, encrypted))

    def test_admin_totp_secret_accepts_strong_base32_secret(self):
        self.assertTrue(validate_admin_totp_secret("JBSWY3DPEHPK3PXP" * 2))

    def test_admin_totp_secret_rejects_missing_secret(self):
        for secret in ("", None):
            with self.assertRaises(ValueError):
                validate_admin_totp_secret(secret)

    def test_admin_totp_secret_rejects_short_secret(self):
        with self.assertRaisesRegex(ValueError, "32 e 64"):
            validate_admin_totp_secret("JBSWY3DPEHPK3PXP")

    def test_admin_totp_secret_rejects_invalid_base32_characters(self):
        with self.assertRaisesRegex(ValueError, "Base32"):
            validate_admin_totp_secret("0" * 32)

    def test_admin_totp_secret_rejects_whitespace(self):
        with self.assertRaises(ValueError):
            validate_admin_totp_secret(" " + "JBSWY3DPEHPK3PXP" * 2)

    def test_role_policy(self):
        for role in ("owner", "admin", "billing_manager"):
            self.assertTrue(role_requires_mfa(role))
        for role in ("manager", "member", None):
            self.assertFalse(role_requires_mfa(role))

    def test_workspace_owner_and_admin_require_mfa(self):
        self.assertTrue(role_requires_mfa("member", "owner"))
        self.assertTrue(role_requires_mfa("member", "admin"))
        self.assertFalse(role_requires_mfa("member", "editor"))
        self.assertFalse(role_requires_mfa("member", "viewer"))


if __name__ == "__main__":
    unittest.main()
