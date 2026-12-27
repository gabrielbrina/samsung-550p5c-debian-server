"""Unit tests for config.py."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from config import (
    Config,
    ConfigError,
    DEFAULT_HEALTH_STATUS_PATH,
    parse_allowed_chat_id,
    validate_opencode_url,
    validate_proxy_url,
)


class TestConfig(unittest.TestCase):
    def _write_file(self, directory: Path, name: str, content: str) -> Path:
        path = directory / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_parse_allowed_chat_id_valid(self) -> None:
        self.assertEqual(parse_allowed_chat_id("123456789"), 123456789)
        self.assertEqual(parse_allowed_chat_id(" 42 "), 42)

    def test_parse_allowed_chat_id_rejects_invalid(self) -> None:
        for bad in (None, "", "0", "-10012345", "123,456", "abc", "123abc", "12.3"):
            with self.assertRaises(ConfigError, msg=f"should reject {bad!r}"):
                parse_allowed_chat_id(bad)

    def test_validate_opencode_url(self) -> None:
        ok = "https://opencode.ai/inference/go/openai/v1/chat/completions"
        self.assertEqual(validate_opencode_url(ok), ok)
        for bad in (
            "http://opencode.ai/inference/go/openai/v1/chat/completions",
            "https://evil.example/inference/go/openai/v1/chat/completions",
            "https://user:pass@opencode.ai/inference/go/openai/v1/chat/completions",
            "https://opencode.ai/other/path",
        ):
            with self.assertRaises(ConfigError, msg=f"should reject {bad!r}"):
                validate_opencode_url(bad)

    def test_validate_proxy_url(self) -> None:
        self.assertEqual(validate_proxy_url(None), "")
        self.assertEqual(validate_proxy_url("  "), "")
        self.assertEqual(validate_proxy_url("socks5h://127.0.0.1:1080"), "socks5h://127.0.0.1:1080")
        self.assertEqual(validate_proxy_url("http://proxy.example:3128"), "http://proxy.example:3128")
        for bad in ("-x http://evil", "ftp://proxy:21", "http://bad host:3128", "socks5://"):
            with self.assertRaises(ConfigError, msg=f"should reject {bad!r}"):
                validate_proxy_url(bad)

    def test_from_env_defaults_and_health_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token_file = self._write_file(Path(tmp), "telegram.token", "fake-token-value\n")
            cfg = Config.from_env(
                {
                    "ALLOWED_TELEGRAM_CHAT_ID": "998877",
                    "TELEGRAM_TOKEN_FILE": str(token_file),
                }
            )
            self.assertEqual(cfg.allowed_chat_id, 998877)
            self.assertFalse(cfg.opencode_enabled)
            self.assertEqual(str(cfg.health_status_path), DEFAULT_HEALTH_STATUS_PATH)
            self.assertEqual(cfg.opencode_daily_max_microusd, 100000)
            self.assertEqual(cfg.opencode_max_input_bytes, 1536)
            self.assertEqual(cfg.opencode_max_output_tokens, 512)
            self.assertEqual(cfg.opencode_rate_limit_rpm, 2)
            self.assertEqual(cfg.opencode_daily_max_requests, 20)
            self.assertEqual(cfg.opencode_daily_max_tokens, 30000)
            self.assertEqual(str(cfg.silverbullet_space_dir), "/srv/local/silverbullet/space")
            self.assertEqual(cfg.readeck_api_token, "")
            self.assertEqual(cfg.ezbookkeeping_token, "")

    def test_from_env_uses_credentials_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cred_dir = Path(tmp)
            self._write_file(cred_dir, "telegram.token", "tg-secret")
            self._write_file(cred_dir, "opencode.key", "oc-secret")
            cfg = Config.from_env(
                {
                    "ALLOWED_TELEGRAM_CHAT_ID": "12345",
                    "CREDENTIALS_DIRECTORY": str(cred_dir),
                    "OPENCODE_ENABLED": "true",
                }
            )
            self.assertTrue(cfg.opencode_enabled)
            self.assertEqual(cfg.telegram_token, "tg-secret")
            self.assertEqual(cfg.opencode_api_key, "oc-secret")

    def test_opencode_enabled_requires_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token_file = self._write_file(Path(tmp), "telegram.token", "tg-secret")
            with self.assertRaises(ConfigError):
                Config.from_env(
                    {
                        "ALLOWED_TELEGRAM_CHAT_ID": "12345",
                        "TELEGRAM_TOKEN_FILE": str(token_file),
                        "OPENCODE_API_KEY_FILE": str(Path(tmp) / "missing.key"),
                        "OPENCODE_ENABLED": "true",
                    }
                )


if __name__ == "__main__":
    unittest.main()
