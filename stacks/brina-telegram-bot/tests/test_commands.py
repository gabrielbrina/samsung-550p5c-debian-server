"""Unit tests for commands.py using Passo 1 fixtures."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from commands import (
    CommandHandler,
    find_latest_sunday_edition,
    load_health_snapshot,
    resolve_sunday_edition_file,
)
from config import Config
from state import StateStore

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
        self.assertIn("uso=31.3%", disco)
        self.assertIn("uso=38.0%", disco)
        self.assertIn("uuid_ok=True", disco)

        backup = h.handle("/backup")
        self.assertIn("pCloud Run ID: 2026-12-25-050000", backup)
        self.assertIn("pCloud .verified: True", backup)
        self.assertIn("pCloud completo: True", backup)
        self.assertIn("BrinaBooks ok: True", backup)
        self.assertIn("BrinaBooks snapshot: 2026-12-25T04:35:00+00:00", backup)

        saude = h.handle("/saude")
        self.assertIn("Healthy: True", saude)
        self.assertIn("Alertas: nenhum", saude)
        self.assertIn("CPU: 51.5°C", saude)
        self.assertIn("BrinaBooks (:8787): HTTP 200", h.handle("/livros"))
        self.assertIn("BookOrbit (:8788): HTTP 200", h.handle("/livros"))
        self.assertIn("Último snapshot: 2026-12-25T04:35:00+00:00", h.handle("/livros"))
        self.assertIn("Download: n/d", h.handle("/torrents"))

    def test_stale_watchdog_flagged(self) -> None:
        h = self._handler(FIXTURES / "watchdog-stale.json")
        out = h.handle("/saude")
        self.assertIn("DESATUALIZADO", out)

    def test_hdd_missing_reported_clearly(self) -> None:
        h = self._handler(FIXTURES / "watchdog-hdd-missing.json")
        disco = h.handle("/disco")
        self.assertIn("NÃO MONTADO", disco)
        backup = h.handle("/backup")
        self.assertIn("pCloud .verified: False", backup)
        self.assertIn("pCloud completo: False", backup)
        saude = h.handle("/saude")
        self.assertIn("Healthy: False", saude)
        self.assertIn("hdd-missing", saude)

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

    def test_painel_fila_hoje_and_sunday_edition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = StateStore(tmp_path / "state.db")
            jid = store.enqueue_download_job("x", "https://x.com/u/status/1", "/srv/dados/compartilhado/telegram/x")
            sunday_dir = tmp_path / "sunday"
            sunday_dir.mkdir()
            (sunday_dir / "BRINA-Sunday-2026-12-27.done").write_text("ok", encoding="utf-8")
            (sunday_dir / "BRINA-Sunday-2026-12-27.epub").write_bytes(b"epub")
            (sunday_dir / "BRINA-Sunday-2026-12-27.pdf").write_bytes(b"pdf")

            h = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json"),
                opencode=None,
                state=store,
                sunday_dir=sunday_dir,
                systemd_show=lambda unit, _timeout: "active",
                http_probe=lambda name, _timeout: "HTTP 200",
                clock=lambda: NOW_TS,
            )

            painel_txt, painel_kb = h.cmd_painel()
            self.assertIn("Painel BRINA", painel_txt)
            self.assertIn("Downloads ativos/na fila: 1", painel_txt)
            self.assertEqual(len(painel_kb["inline_keyboard"]), 3)

            fila_txt, fila_kb = h.cmd_fila()
            self.assertIn(f"#{jid}", fila_txt)
            self.assertIsNotNone(fila_kb)
            assert fila_kb is not None
            self.assertEqual(fila_kb["inline_keyboard"][0][0]["callback_data"], f"dl:cancel:{jid}")

            hoje_txt, hoje_kb = h.cmd_hoje()
            self.assertIn("BRINA-Sunday-2026-12-27", hoje_txt)
            self.assertIsNotNone(hoje_kb)
            assert hoje_kb is not None
            cb_datas = [btn["callback_data"] for btn in hoje_kb["inline_keyboard"][0]]
            self.assertIn("sunday:epub:BRINA-Sunday-2026-12-27", cb_datas)
            self.assertIn("sunday:pdf:BRINA-Sunday-2026-12-27", cb_datas)

            ed = find_latest_sunday_edition(sunday_dir)
            self.assertIsNotNone(ed)
            self.assertIsNotNone(resolve_sunday_edition_file("BRINA-Sunday-2026-12-27", "pdf", sunday_dir))
            self.assertIsNone(resolve_sunday_edition_file("../etc/passwd", "pdf", sunday_dir))
            self.assertIsNone(resolve_sunday_edition_file("BRINA-Sunday-2026-12-27", "sh", sunday_dir))


if __name__ == "__main__":
    unittest.main()
