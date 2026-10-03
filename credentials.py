"""Store credentials only in the macOS Keychain, never project files."""
from __future__ import annotations

import sys

SERVICE = "com.local.video-factory.openai"
ACCOUNT = "api-key"


class CredentialError(Exception):
    pass


def _backend():
    if sys.platform != "darwin":
        raise CredentialError("系統鑰匙圈功能目前只支援 Mac；可改用本次執行的金鑰欄位。")
    try:
        from keyring.backends.macOS import Keyring
        return Keyring()
    except Exception:
        raise CredentialError("無法使用 macOS 鑰匙圈。請使用本次執行的金鑰欄位，或重新安裝工具。") from None


def load_key() -> str:
    try:
        return _backend().get_password(SERVICE, ACCOUNT) or ""
    except CredentialError:
        raise
    except Exception:
        raise CredentialError("讀取鑰匙圈失敗或被取消。") from None


def save_key(key: str) -> None:
    if not isinstance(key, str) or not key.strip() or any(c.isspace() for c in key.strip()):
        raise CredentialError("請輸入有效的 API 金鑰。")
    try:
        _backend().set_password(SERVICE, ACCOUNT, key.strip())
    except CredentialError:
        raise
    except Exception:
        raise CredentialError("無法將金鑰保存至 macOS 鑰匙圈。金鑰未寫入專案檔案。") from None


def delete_key() -> None:
    try:
        backend = _backend()
        if backend.get_password(SERVICE, ACCOUNT) is not None:
            backend.delete_password(SERVICE, ACCOUNT)
    except CredentialError:
        raise
    except Exception:
        raise CredentialError("刪除鑰匙圈項目失敗或被取消。") from None
