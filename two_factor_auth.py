"""TOTP primitives for account-based multi-factor authentication.

TOTP secrets are encrypted at rest. New recovery codes use keyed HMAC-SHA-256
with a dedicated secret independent from the TOTP encryption key.
"""
import base64
import hashlib
import hmac
import os
import secrets
import string

import pyotp
from cryptography.fernet import Fernet, InvalidToken


RECOVERY_CODE_COUNT = 10
RECOVERY_CODE_LENGTH = 16


def _recovery_hmac_key():
    key = os.environ.get("TOTP_RECOVERY_HMAC_KEY", "")
    if not key:
        raise RuntimeError("TOTP_RECOVERY_HMAC_KEY não está configurada.")
    if any(ord(character) < 32 or ord(character) == 127 for character in key):
        raise RuntimeError("TOTP_RECOVERY_HMAC_KEY não pode conter caracteres de controlo.")
    if key != key.strip():
        raise RuntimeError(
            "TOTP_RECOVERY_HMAC_KEY não pode conter espaços no início ou no fim."
        )
    try:
        key_bytes = key.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise RuntimeError("TOTP_RECOVERY_HMAC_KEY tem uma codificação inválida.") from exc
    if len(key_bytes) < 32:
        raise RuntimeError("TOTP_RECOVERY_HMAC_KEY deve ter pelo menos 32 bytes.")
    return key_bytes


def _cipher():
    key = os.environ.get("TOTP_ENCRYPTION_KEY", "")
    if not key:
        raise RuntimeError("TOTP_ENCRYPTION_KEY não está configurada.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError) as exc:
        raise RuntimeError("TOTP_ENCRYPTION_KEY inválida; use uma chave Fernet.") from exc


def validate_admin_totp_secret(secret):
    """Validate a high-entropy Base32 secret for the environment administrator."""
    if not isinstance(secret, str) or secret != secret.strip():
        raise ValueError("ADMIN_TOTP_SECRET não está configurada correctamente.")
    if len(secret) < 32 or len(secret) > 64 or len(secret) % 8 != 0:
        raise ValueError("ADMIN_TOTP_SECRET deve conter entre 32 e 64 caracteres Base32.")
    if any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for character in secret):
        raise ValueError("ADMIN_TOTP_SECRET deve usar apenas caracteres Base32 maiúsculos.")
    try:
        decoded = base64.b32decode(secret, casefold=False)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("ADMIN_TOTP_SECRET não é um segredo Base32 válido.") from exc
    if len(decoded) < 20:
        raise ValueError("ADMIN_TOTP_SECRET deve fornecer pelo menos 160 bits de entropia.")
    return True


def validate_mfa_configuration():
    """Validate both independent MFA secrets before starting enrollment."""
    _cipher()
    _recovery_hmac_key()
    return True

def generate_totp_secret():
    return pyotp.random_base32()


def encrypt_totp_secret(secret):
    if not isinstance(secret, str) or not secret:
        raise ValueError("Segredo TOTP inválido.")
    return _cipher().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_totp_secret(encrypted_secret):
    if not isinstance(encrypted_secret, str) or not encrypted_secret:
        raise ValueError("Segredo TOTP inexistente.")
    try:
        return _cipher().decrypt(encrypted_secret.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise ValueError("Não foi possível validar o segredo TOTP.") from exc


def provisioning_uri(secret, account_name, issuer="PMW Social Media Dashboard"):
    if not account_name or not isinstance(account_name, str):
        raise ValueError("Identificador da conta inválido.")
    return pyotp.TOTP(secret).provisioning_uri(name=account_name, issuer_name=issuer)


def verify_totp(secret, code, valid_window=1):
    code = (code or "").strip().replace(" ", "")
    if len(code) != 6 or not code.isdigit():
        return False
    try:
        return pyotp.TOTP(secret).verify(code, valid_window=valid_window)
    except (TypeError, ValueError):
        return False


def generate_recovery_codes(count=RECOVERY_CODE_COUNT):
    if not isinstance(count, int) or count < 1 or count > 20:
        raise ValueError("Quantidade de códigos de recuperação inválida.")
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return [
        "-".join(
            "".join(secrets.choice(alphabet) for _ in range(4))
            for _ in range(4)
        )
        for _ in range(count)
    ]


def normalize_recovery_code(code):
    normalized = (code or "").strip().upper().replace("-", "").replace(" ", "")
    if len(normalized) != RECOVERY_CODE_LENGTH:
        return None
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    if any(character not in alphabet for character in normalized):
        return None
    return normalized


def hash_recovery_code(code):
    normalized = normalize_recovery_code(code)
    if not normalized:
        return None
    return hmac.new(
        _recovery_hmac_key(), normalized.encode("ascii"), hashlib.sha256
    ).hexdigest()


def legacy_hash_recovery_code(code):
    """Temporary verifier for pre-HMAC 8-character recovery codes."""
    normalized = (code or "").strip().upper().replace("-", "").replace(" ", "")
    if len(normalized) != 8 or not normalized.isalnum():
        return None
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def role_requires_mfa(organization_role, workspace_role=None):
    """Require MFA for privileged organization roles and workspace owners/admins."""
    organization_role = (organization_role or "").strip().lower()
    workspace_role = (workspace_role or "").strip().lower()
    return (
        organization_role in {"owner", "admin", "billing_manager"}
        or workspace_role in {"owner", "admin"}
    )


def totp_replay_subject_key(user_id=None, username=None, admin=False):
    """Return one stable replay-guard identity across every tenant MFA flow."""
    if admin:
        identity = str(username or "").strip().lower()
        namespace = "admin:"
    else:
        identity = str(user_id or "").strip()
        namespace = "user:"
    if not identity:
        raise ValueError("Identidade MFA inválida para protecção contra reutilização.")
    return hashlib.sha256((namespace + identity).encode("utf-8")).hexdigest()


def require_valid_enabled_totp_secret(enabled, encrypted_secret):
    """Fail closed if an enabled account has no valid encrypted TOTP secret."""
    if not enabled:
        return False
    if not encrypted_secret:
        raise ValueError("Conta com TOTP activo sem segredo cifrado.")
    decrypt_totp_secret(encrypted_secret)
    return True
