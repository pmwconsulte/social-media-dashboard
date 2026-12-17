"""TOTP primitives for account-based multi-factor authentication.

Secrets are encrypted at rest with a dedicated Fernet key. Recovery codes are
stored only as keyed-independent SHA-256 digests and are consumed once.
"""
import hashlib
import secrets
import string

import pyotp
from cryptography.fernet import Fernet, InvalidToken


RECOVERY_CODE_COUNT = 10


def _cipher():
    key = __import__("os").environ.get("TOTP_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("TOTP_ENCRYPTION_KEY não está configurada.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError) as exc:
        raise RuntimeError("TOTP_ENCRYPTION_KEY inválida; use uma chave Fernet.") from exc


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
    alphabet = string.ascii_uppercase + string.digits
    codes = [
        "-".join(
            "".join(secrets.choice(alphabet) for _ in range(4))
            for _ in range(2)
        )
        for _ in range(count)
    ]
    return codes


def hash_recovery_code(code):
    normalized = (code or "").strip().upper().replace("-", "")
    if len(normalized) != 8 or not normalized.isalnum():
        return None
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def role_requires_mfa(organization_role):
    return (organization_role or "").strip().lower() in {
        "owner", "admin", "billing_manager"
    }
