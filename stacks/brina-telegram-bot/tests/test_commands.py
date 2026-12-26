"""Unit tests for commands.py using Passo 1 fixtures."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from commands import CommandHandler, load_health_snapshot
from config import Config

FIXTURES = Path(__file__).parent / "fixtures"
NOW_TS = datetime(2026, 12, 26, 0, 50, 0, tzinfo=timezone.utc).timestamp()


def _make_config(health_path: Path) -> Config:
    return Config(
        allowed_chat_id=123456789,
        telegram_token="tg-dummy",
        health_status_path=health_path,
        health_max_age_seconds=900,
        health_max_bytes=16384,
        state_db_path=Path("/tmp/unused-brina-test.db"),
        opencode_enabled=False,
        opencode_api_key="",
        opencode_base_url="https://opencode.ai/inference/go/openai/v1/chat/completions",
        opencode_model="glm-5.3-flash",
        opencode_max_input_bytes=1536,
        opencode_max_output_tokens=512,
        opencode_rate_limit_rpm=2,
        opencode_daily_max_requests=20,
        opencode_daily_max_tokens=30000,
        opencode_daily_max_microusd=100000,
        opencode_input_microusd_per_mtok=200000,
        opencode_output_microusd_per_mtok=800000,
        telegram_poll_timeout_seconds=25,
        alert_dedup_seconds=1800,
        http_timeout_seconds=15,
        local_probe_timeout_seconds=2,
        state_retention_days=14,
    )


class TestCommands(unittest.TestCase):
    def _handler(self, fixture: Path) -> CommandHandler:
        return CommandHandler(
            _make_config(fixture),
            opencode=None,
            systemd_show=lambda unit, _timeout: "active",
            http_probe=lambda name, _timeout: "HTTP 200",
            clock=lambda: NOW_TS,
        )

    def test_status_disco_backup_saude_livros_torrents_ok(self) -> None:
        h = self._handler(FIXTURES / "watchdog-ok.json")
        self.assertIn("Watchdog: ok", h.handle("/status"))
        self.assertIn("jellyfin.service: active", h.handle("/status"))
        self.assertIn("brinabooks: HTTP 200", h.handle("/status"))

        disco = h.handle("/disco")
        self.assertIn("SMART=PASSED", disco)
        self.assertIn("uuid_ok=True", disco)

        backup = h.handle("/backup")
        self.assertIn("Marcador .verified: 2026-12-25T05:04:12+00:00", backup)
        self.assertIn("Marcador remoto publicado: True", backup)
        self.assertIn("cryptcheck diário: ok", backup)
        self.assertIn("cryptcheck semanal: ok", backup)

        self.assertIn("CPU: 51.5°C", h.handle("/saude"))
        self.assertIn("BrinaBooks (:8787): HTTP 200", h.handle("/livros"))
        self.assertIn("BookOrbit (:8788): HTTP 200", h.handle("/livros"))
        self.assertIn("Download: 1.0 MiB/s", h.handle("/torrents"))

    def test_stale_watchdog_flagged(self) -> None:
        h = self._handler(FIXTURES / "watchdog-stale.json")
        out = h.handle("/saude")
        self.assertIn("DESATUALIZADO", out)

    def test_hdd_missing_reported_clearly(self) -> None:
        h = self._handler(FIXTURES / "watchdog-hdd-missing.json")
        disco = h.handle("/disco")
        self.assertIn("NÃO MONTADO", disco)
        backup = h.handle("/backup")
        self.assertIn("Resultado final: failed", backup)
        self.assertIn("Marcador remoto publicado: False", backup)

    def test_missing_and_oversized_health_json_fail_safe(self) -> None:
        missing = load_health_snapshot(Path("/nonexistent/brina/status.json"), clock=lambda: NOW_TS)
        self.assertFalse(missing.ok)
        self.assertTrue(missing.stale)

        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "status.json"
            big.write_bytes(b"{" + b" " * 17000 + b"}")
            snap = load_health_snapshot(big, max_bytes=16384, clock=lambda: NOW_TS)
            self.assertFalse(snap.ok)
            self.assertIn("16 KiB", snap.reason)


if __name__ == "__main__":
    unittest.main()
