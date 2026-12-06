"""Cloud credential encryption. Configuration errors never include key material."""
import re

from app.core import settings


class SecretEncryptionError(RuntimeError):
    pass


class SecretDecryptionError(RuntimeError):
    pass


def _fernet():
    from cryptography.fernet import Fernet, MultiFernet

    try:
        keys = [settings.get_encryption_master_key(), *settings.get_encryption_previous_keys()]
        if any(not re.fullmatch(r"[A-Za-z0-9_-]{43}=", key) for key in keys):
            raise ValueError
        return MultiFernet([Fernet(key.encode("ascii")) for key in keys]), settings.get_encryption_key_version()
    except ValueError:
        raise SecretEncryptionError("APP_MODE=cloud requires a valid Fernet ENCRYPTION_MASTER_KEY and key version") from None


def validate_encryption_config() -> None:
    _fernet()


def encrypt_secret(plaintext: str) -> tuple[str, int]:
    if not plaintext.strip():
        raise SecretEncryptionError("无法加密空密钥。")
    cipher, version = _fernet()
    return cipher.encrypt(plaintext.encode()).decode("ascii"), version


def decrypt_secret(ciphertext: str) -> str:
    from cryptography.fernet import InvalidToken

    cipher, _ = _fernet()
    try:
        return cipher.decrypt(ciphertext.encode("ascii")).decode()
    except (InvalidToken, ValueError):
        raise SecretDecryptionError("无法读取已保存的密钥，请检查加密配置或重新填写密钥。") from None


def mask_secret(plaintext: str) -> str:
    value = plaintext.strip()
    if not value:
        return ""
    return "****" if len(value) <= 8 else f"{value[:3]}...{value[-4:]}"
