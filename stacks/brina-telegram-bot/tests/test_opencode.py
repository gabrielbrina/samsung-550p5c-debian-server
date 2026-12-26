"""Unit tests for opencode_go.py."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from config import Config
from opencode_go import OpenCodeGoClient, contains_secret, redact_secrets
from state import StateStore


def _make_config(db_path: Path, *, enabled: bool = True, max_microusd: int = 100000) -> Config:
    return Config(
        allowed_chat_id=123456789,
        telegram_token="tg-dummy",
        health_status_path=Path("/run/brina-health/public/status.json"),
        health_max_age_seconds=900,
        health_max_bytes=16384,
        state_db_path=db_path,
        opencode_enabled=enabled,
        opencode_api_key="oc-dummy",
        opencode_base_url="https://opencode.ai/inference/go/openai/v1/chat/completions",
        opencode_model="glm-5.3-flash",
        opencode_max_input_bytes=1536,
        opencode_max_output_tokens=512,
        opencode_rate_limit_rpm=2,
        opencode_daily_max_requests=20,
        opencode_daily_max_tokens=30000,
        opencode_daily_max_microusd=max_microusd,
        opencode_input_microusd_per_mtok=200000,
        opencode_output_microusd_per_mtok=800000,
        telegram_poll_timeout_seconds=25,
        alert_dedup_seconds=1800,
        http_timeout_seconds=15,
        local_probe_timeout_seconds=2,
        state_retention_days=14,
    )


class TestOpenCodeGo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "state.db"
        self.now = 1_766_700_000.0
        self.state = StateStore(self.db_path, clock=lambda: self.now)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_disabled_by_default(self) -> None:
        called = False

        def transport(*_args):
            nonlocal called
            called = True
            return 200, b"{}"

        client = OpenCodeGoClient(_make_config(self.db_path, enabled=False), self.state, transport=transport)
        reply = client.ask("oi")
        self.assertIn("desativado", reply)
        self.assertFalse(called)

    def test_blocks_oversized_and_secret_prompts(self) -> None:
        client = OpenCodeGoClient(_make_config(self.db_path), self.state, transport=lambda *_: (200, b"{}"))
        big = "a" * 1600
        self.assertIn("muito grande", client.ask(big))

        secret_prompt = "meu token é sk-1234567890abcdefghijklmnop"
        self.assertTrue(contains_secret(secret_prompt))
        self.assertIn("bloqueado", client.ask(secret_prompt))
        self.assertNotIn("sk-1234", redact_secrets(secret_prompt))

    def test_success_reconciles_usage_and_redacts_output(self) -> None:
        captured: dict = {}

        def transport(url, headers, body, timeout):
            captured["url"] = url
            captured["body"] = json.loads(body.decode("utf-8"))
            resp = {
                "choices": [{"message": {"content": "Resposta ok, nunca exponha sk-ABCDEFGHIJKLMNOPQRST"}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
            }
            return 200, json.dumps(resp).encode("utf-8")

        client = OpenCodeGoClient(_make_config(self.db_path), self.state, transport=transport)
        reply = client.ask("explique backups incrementais")
        self.assertIn("Resposta ok", reply)
        self.assertIn("[REDACTED]", reply)
        self.assertEqual(captured["body"]["max_tokens"], 512)
        usage = self.state.get_daily_ai_usage()
        self.assertEqual(usage["requests"], 1)
        self.assertEqual(usage["tokens"], 70)

    def test_timeout_keeps_reservation_and_does_not_retry(self) -> None:
        attempts = 0

        def transport(*_args):
            nonlocal attempts
            attempts += 1
            raise TimeoutError("timed out")

        client = OpenCodeGoClient(_make_config(self.db_path), self.state, transport=transport)
        reply = client.ask("pergunta curta")
        self.assertEqual(attempts, 1)
        self.assertIn("reserva mantida", reply)
        usage = self.state.get_daily_ai_usage()
        self.assertEqual(usage["requests"], 1)
        self.assertGreater(usage["tokens"], 0)
        self.assertGreater(usage["microusd"], 0)


if __name__ == "__main__":
    unittest.main()
