"""Store credentials in the operating-system credential vault, never project files."""
from __future__ import annotations

import sys

SERVICE = "com.local.video-factory.openai"
ACCOUNT = "api-key"


class CredentialError(Exception):
    pass


def _backend():
    try:
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
            return Keyring()
        if sys.platform == "win32":
            import keyring
            backend = keyring.get_keyring()
            if backend.priority <= 0:
                raise RuntimeError("沒有可用的 Windows 認證管理員後端")
            return backend
        raise RuntimeError("不支援的作業系統")
    except Exception:
        raise CredentialError("無法使用系統認證管理員。請使用本次執行的金鑰欄位，或重新安裝工具。") from None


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
        raise CredentialError("無法將金鑰保存至系統認證管理員。金鑰未寫入專案檔案。") from None


def delete_key() -> None:
    try:
        backend = _backend()
        if backend.get_password(SERVICE, ACCOUNT) is not None:
            backend.delete_password(SERVICE, ACCOUNT)
    except CredentialError:
        raise
    except Exception:
        raise CredentialError("刪除鑰匙圈項目失敗或被取消。") from None
