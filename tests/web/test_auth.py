"""Web 登录鉴权单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from werkzeug.security import generate_password_hash

from ashare_quant.config.settings import save_json_settings
from ashare_quant.web.auth import load_auth_credentials, verify_password


class AuthCredentialsTest(unittest.TestCase):
    def test_env_password_overrides_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "auth_config.json"
            save_json_settings(path, {"username": "fileuser", "password": "filepass"})
            user, plain, hashed, using_default = load_auth_credentials(
                {
                    "ASHARE_QUANT_AUTH_USER": "envuser",
                    "ASHARE_QUANT_AUTH_PASSWORD": "envpass",
                },
                config_path=path,
            )
            self.assertEqual(user, "envuser")
            self.assertEqual(plain, "envpass")
            self.assertIsNone(hashed)
            self.assertFalse(using_default)

    def test_password_hash_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "auth_config.json"
            digest = generate_password_hash("secret-hash")
            save_json_settings(path, {"username": "hashuser", "password_hash": digest})
            user, plain, hashed, using_default = load_auth_credentials({}, config_path=path)
            self.assertEqual(user, "hashuser")
            self.assertIsNone(plain)
            self.assertEqual(hashed, digest)
            self.assertFalse(using_default)
            self.assertTrue(verify_password(plain, hashed, "secret-hash"))
            self.assertFalse(verify_password(plain, hashed, "wrong"))

    def test_default_credentials_when_missing_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.json"
            user, plain, hashed, using_default = load_auth_credentials({}, config_path=path)
            self.assertEqual(user, "admin")
            self.assertEqual(plain, "admin123")
            self.assertIsNone(hashed)
            self.assertTrue(using_default)


if __name__ == "__main__":
    unittest.main()
