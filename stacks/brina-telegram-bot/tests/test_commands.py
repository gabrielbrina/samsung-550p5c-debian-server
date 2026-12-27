"""Unit tests for commands.py using Passo 1 fixtures."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest

from commands import (
    BRINAFLIX_URL,
    HOMEBOX_URL,
    CommandHandler,
    find_latest_sunday_edition,
    format_tailscale_route_report,
    load_health_snapshot,
    parse_cinema_max_minutes,
    query_homebox_warranties,
    resolve_sunday_edition_file,
    sample_local_movies,
)
from config import Config
from state import StateStore

FIXTURES = Path(__file__).parent / "fixtures"
NOW_TS = datetime(2026, 12, 26, 0, 50, 0, tzinfo=timezone.utc).timestamp()


def _make_config(health_path: Path, *, jellyfin_api_key: str = "") -> Config:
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
        jellyfin_api_key=jellyfin_api_key,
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
            self.assertEqual(len(painel_kb["inline_keyboard"]), 4)
            all_cbs = [btn["callback_data"] for row in painel_kb["inline_keyboard"] for btn in row]
            self.assertIn("panel:rota", all_cbs)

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

    def test_cinema_roulette_jellyfin_and_fallback(self) -> None:
        self.assertEqual(parse_cinema_max_minutes("95"), 95)
        self.assertIsNone(parse_cinema_max_minutes(""))
        self.assertIsNone(parse_cinema_max_minutes("0"))
        self.assertIsNone(parse_cinema_max_minutes("abc"))
        self.assertIsNone(parse_cinema_max_minutes("9999"))

        captured: list[int | None] = []

        def fake_jf(_key: str, max_min: int | None, _timeout: int) -> list[dict[str, object]]:
            captured.append(max_min)
            return [
                {"name": "Filme A", "year": 2024, "minutes": 88, "codec": "H264", "direct_play": True},
                {"name": "Filme B", "year": 2022, "minutes": 92, "codec": "HEVC", "direct_play": True},
                {"name": "Filme C", "year": 2020, "minutes": 75, "codec": "AV1", "direct_play": False},
            ]

        h_jf = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json", jellyfin_api_key="dummy-key"),
            jellyfin_movies=fake_jf,
            clock=lambda: NOW_TS,
            rng=random.Random(7),
        )
        txt, kb = h_jf.handle_with_markup("/cinema 95")
        self.assertEqual(captured, [95])
        self.assertIn("≤95 min", txt)
        self.assertIn("Filme A", txt)
        self.assertIn("Direct Play H264", txt)
        self.assertIn(BRINAFLIX_URL, txt)
        self.assertIsNotNone(kb)
        assert kb is not None
        self.assertEqual(kb["inline_keyboard"][0][0]["callback_data"], "cinema:roll:95")
        self.assertEqual(kb["inline_keyboard"][1][0]["url"], BRINAFLIX_URL)

        with tempfile.TemporaryDirectory() as tmp:
            movies_dir = Path(tmp) / "filmes"
            movies_dir.mkdir()
            (movies_dir / "Um Filme.mkv").write_bytes(b"")
            (movies_dir / "Outro.mp4").write_bytes(b"")
            (movies_dir / "notes.txt").write_text("ignore", encoding="utf-8")
            (movies_dir / "Pasta").mkdir()
            (movies_dir / "Pasta" / "Terceiro.mkv").write_bytes(b"")
            sampled = sample_local_movies(movies_dir, limit=3, rng=random.Random(1))
            self.assertIsNotNone(sampled)
            assert sampled is not None
            self.assertEqual(len(sampled), 3)

            h_fb = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json"),
                movies_dir=movies_dir,
                clock=lambda: NOW_TS,
                rng=random.Random(1),
            )
            fb_txt, fb_kb = h_fb.handle_with_markup("/cinema")
            self.assertIn("modo offline/sem API key", fb_txt)
            self.assertEqual(fb_kb["inline_keyboard"][0][0]["callback_data"], "cinema:roll:")

        h_missing = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json"),
            movies_dir=Path("/nonexistent/brina/filmes"),
            clock=lambda: NOW_TS,
        )
        miss_txt, _ = h_missing.cmd_cinema()
        self.assertIn("indisponível", miss_txt)

    def test_rota_tailscale_sanitized(self) -> None:
        sample = {
            "AuthKey": "tskey-auth-SECRET-SHOULD-NEVER-APPEAR",
            "Self": {
                "HostName": "samsung-server",
                "DNSName": "samsung-server.tailnet.ts.net.",
                "Online": True,
                "Relay": "gru",
                "NodeKey": "nodekey:SECRET",
            },
            "Peer": {
                "n1": {
                    "HostName": "thinkpad",
                    "Online": True,
                    "CurAddr": "203.0.113.55:41641",
                    "Relay": "gru",
                },
                "n2": {
                    "HostName": "surface-pro4",
                    "Online": True,
                    "CurAddr": "",
                    "Relay": "sao",
                },
                "n3": {
                    "HostName": "iphone-brina",
                    "Online": False,
                    "CurAddr": "",
                    "Relay": "gru",
                },
            },
        }
        report = format_tailscale_route_report(sample)
        self.assertIn("samsung-server", report)
        self.assertIn("thinkpad: online | Direct", report)
        self.assertIn("surface-pro4: online | DERP (sao)", report)
        self.assertIn("iphone-brina: offline", report)
        self.assertNotIn("SECRET", report)
        self.assertNotIn("203.0.113.55", report)

        h = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json"),
            tailscale_status=lambda _timeout: sample,
            clock=lambda: NOW_TS,
        )
        self.assertIn("thinkpad: online | Direct", h.handle("/rota"))

        h_fail = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json"),
            tailscale_status=lambda _timeout: None,
            clock=lambda: NOW_TS,
        )
        self.assertIn("indisponível", h_fail.handle("/rota"))

    def test_homebox_warranty_radar_in_hoje(self) -> None:
        self.assertEqual(query_homebox_warranties(Path("/nonexistent/homebox.db")), [])
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "homebox.db"
            # Empty file
            db_path.write_bytes(b"")
            self.assertEqual(query_homebox_warranties(db_path, today=date(2026, 12, 26)), [])

            # Different schema
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE other (id INTEGER PRIMARY KEY)")
            conn.commit()
            conn.close()
            self.assertEqual(query_homebox_warranties(db_path, today=date(2026, 12, 26)), [])

            # Realistic Homebox items table
            conn = sqlite3.connect(db_path)
            conn.execute("DROP TABLE other")
            conn.execute(
                """
                CREATE TABLE items (
                    id TEXT PRIMARY KEY,
                    name TEXT,
                    warranty_expires TEXT,
                    lifetime_warranty INTEGER DEFAULT 0,
                    archived INTEGER DEFAULT 0
                )
                """
            )
            conn.executemany(
                "INSERT INTO items (id, name, warranty_expires, lifetime_warranty, archived) VALUES (?, ?, ?, ?, ?)",
                [
                    ("1", "TV LG C1", "2027-01-10T00:00:00Z", 0, 0),      # 15d left
                    ("2", "SSD Samsung", "2026-12-26", 0, 0),              # 0d left (today)
                    ("3", "Monitor Longe", "2027-06-01", 0, 0),            # >30d
                    ("4", "Geladeira Expirada", "2026-12-01", 0, 0),       # expired
                    ("5", "Vitalicio", "2027-01-05", 1, 0),                # lifetime
                    ("6", "Arquivado", "2027-01-05", 0, 1),                # archived
                ],
            )
            conn.commit()
            conn.close()

            warranties = query_homebox_warranties(db_path, days_ahead=30, today=date(2026, 12, 26))
            self.assertEqual([w["name"] for w in warranties], ["SSD Samsung", "TV LG C1"])
            self.assertEqual(warranties[0]["days_left"], 0)
            self.assertEqual(warranties[1]["days_left"], 15)

            h = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json"),
                homebox_db_path=db_path,
                sunday_dir=Path(tmp) / "no-sunday",
                clock=lambda: NOW_TS,
            )
            hoje_txt, _ = h.cmd_hoje()
            self.assertIn("🛡️ Garantias (≤30d):", hoje_txt)
            self.assertIn("SSD Samsung", hoje_txt)
            self.assertIn("TV LG C1", hoje_txt)
            self.assertIn(HOMEBOX_URL, hoje_txt)
            self.assertNotIn("Monitor Longe", hoje_txt)
            self.assertNotIn("Vitalicio", hoje_txt)
            self.assertNotIn("Arquivado", hoje_txt)


if __name__ == "__main__":
    unittest.main()
