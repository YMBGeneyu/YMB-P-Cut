import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("vf_credentials", Path(__file__).resolve().parents[1] / "credentials.py")
credentials = importlib.util.module_from_spec(spec)
spec.loader.exec_module(credentials)


class CredentialTests(unittest.TestCase):
    def test_keychain_backend_only(self):
        backend = Mock()
        backend.get_password.return_value = "sample-secret"
        with patch.object(credentials, "_backend", return_value=backend):
            credentials.save_key("sample-secret")
            self.assertEqual(credentials.load_key(), "sample-secret")
            credentials.delete_key()
        backend.set_password.assert_called_once_with(credentials.SERVICE, credentials.ACCOUNT, "sample-secret")
        backend.delete_password.assert_called_once()

    def test_errors_do_not_echo_secret(self):
        backend = Mock()
        backend.set_password.side_effect = RuntimeError("sensitive-value")
        with patch.object(credentials, "_backend", return_value=backend):
            with self.assertRaises(credentials.CredentialError) as caught:
                credentials.save_key("sensitive-value")
        self.assertNotIn("sensitive-value", str(caught.exception))

    def test_empty_key_rejected(self):
        with self.assertRaises(credentials.CredentialError):
            credentials.save_key(" ")


if __name__ == "__main__":
    unittest.main()
