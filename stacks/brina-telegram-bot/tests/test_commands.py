"""Unit tests for commands.py using Passo 1 fixtures."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest

from commands import (
    BOT_COMMANDS,
    BRINAFLIX_URL,
    EZBOOKKEEPING_SETUP_HINT,
    EZBOOKKEEPING_URL,
    HELP_TEXT,
    HOMEBOX_URL,
    JELLYFIN_SETUP_HINT,
    PANEL_MARKUP,
    READECK_SETUP_HINT,
    READECK_URL,
    SILVERBULLET_URL,
    CommandHandler,
    append_silverbullet_note,
    extract_recent_cues,
    find_latest_sunday_edition,
    find_matching_srt,
    format_brl_cents,
    format_media_title,
    format_tailscale_route_report,
    format_timestamp_mmss,
    load_health_snapshot,
    parse_brl_expense,
    parse_cinema_max_minutes,
    parse_srt_cues,
    parse_srt_text,
    pick_active_jellyfin_session,
    query_homebox_warranties,
    resolve_sunday_edition_file,
    sample_local_movies,
    validate_bookmark_url,
)
from config import Config
from state import StateStore

FIXTURES = Path(__file__).parent / "fixtures"
NOW_TS = datetime(2026, 12, 26, 0, 50, 0, tzinfo=timezone.utc).timestamp()


def _make_config(
    health_path: Path,
    *,
    jellyfin_api_key: str = "",
    silverbullet_space_dir: Path | None = None,
    readeck_api_token: str = "",
    ezbookkeeping_token: str = "",
) -> Config:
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
        silverbullet_space_dir=silverbullet_space_dir or Path("/srv/local/silverbullet/space"),
        readeck_api_token=readeck_api_token,
        ezbookkeeping_token=ezbookkeeping_token,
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
            self.assertEqual(len(painel_kb["inline_keyboard"]), 5)
            all_cbs = [
                btn["callback_data"]
                for row in painel_kb["inline_keyboard"]
                for btn in row
                if "callback_data" in btn
            ]
            for expected_cb in (
                "panel:saude",
                "panel:disco",
                "panel:backup",
                "panel:fila",
                "panel:cinema",
                "panel:sussurro",
                "panel:livros",
                "panel:hoje",
                "panel:rota",
                "panel:home",
            ):
                self.assertIn(expected_cb, all_cbs)
            all_urls = [
                btn["url"]
                for row in painel_kb["inline_keyboard"]
                for btn in row
                if "url" in btn
            ]
            self.assertEqual(
                all_urls,
                [
                    "https://home.gabrielbrina.com.br/",
                    "https://files.home.gabrielbrina.com.br/",
                ],
            )
            self.assertEqual(painel_kb, PANEL_MARKUP)

            disco_txt, disco_kb = h.render_panel_view("disco")
            self.assertIn("Discos:", disco_txt)
            self.assertEqual(disco_kb, PANEL_MARKUP)

            backup_txt, backup_kb = h.render_panel_view("backup")
            self.assertIn("Backup pCloud:", backup_txt)
            self.assertEqual(backup_kb, PANEL_MARKUP)

            home_txt, home_kb = h.render_panel_view("home")
            self.assertIn("Painel BRINA", home_txt)
            self.assertEqual(home_kb, PANEL_MARKUP)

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

    def test_help_text_lists_glue_commands(self) -> None:
        self.assertIn("/nota", HELP_TEXT)
        self.assertIn("/sussurro", HELP_TEXT)
        self.assertIn("/salvar", HELP_TEXT)
        self.assertIn("/gasto", HELP_TEXT)
        self.assertIn("/deszipar", HELP_TEXT)
        self.assertIn("/catalogo", HELP_TEXT)
        self.assertIn("/buscar", HELP_TEXT)
        self.assertIn("/continuar", HELP_TEXT)
        self.assertIn("/enviar", HELP_TEXT)
        self.assertIn("/limpar", HELP_TEXT)

    def test_start_and_limpar_remove_keyboard(self) -> None:
        h = self._handler(FIXTURES / "watchdog-ok.json")
        start_txt, start_kb = h.handle_with_markup("/start")
        self.assertIn("/deszipar", start_txt)
        self.assertEqual(start_kb, {"remove_keyboard": True})

        limpar_txt, limpar_kb = h.handle_with_markup("/limpar")
        self.assertIn("removido", limpar_txt.lower())
        self.assertEqual(limpar_kb, {"remove_keyboard": True})

        help_txt, help_kb = h.handle_with_markup("/help")
        self.assertEqual(help_txt, HELP_TEXT)
        self.assertIsNotNone(help_kb)
        assert help_kb is not None
        self.assertIn("inline_keyboard", help_kb)

        deszip_txt, deszip_kb = h.handle_with_markup("/deszipar")
        self.assertIn("Uso: /deszipar", deszip_txt)
        self.assertIsNone(deszip_kb)

    def test_bot_commands_menu_valid(self) -> None:
        expected = [
            "painel",
            "hoje",
            "saude",
            "disco",
            "backup",
            "fila",
            "repetir",
            "curso",
            "deszipar",
            "catalogo",
            "buscar",
            "continuar",
            "enviar",
            "jogo",
            "oraculo",
            "correio",
            "cinema",
            "atualizar",
            "sussurro",
            "rota",
            "livros",
            "nota",
            "salvar",
            "gasto",
            "go",
            "status",
            "help",
        ]
        self.assertEqual([c["command"] for c in BOT_COMMANDS], expected)
        for item in BOT_COMMANDS:
            desc = item["description"]
            self.assertTrue(desc.strip())
            self.assertLessEqual(len(desc), 60, msg=f"description too long for /{item['command']}")

    def test_nota_silverbullet_capture_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            space = Path(tmp) / "space"
            space.mkdir()
            h = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json", silverbullet_space_dir=space),
                clock=lambda: NOW_TS,
            )
            date_str = datetime.fromtimestamp(NOW_TS).strftime("%Y-%m-%d")
            hh_mm = datetime.fromtimestamp(NOW_TS).strftime("%H:%M")

            out = h.handle("/nota Comprar café em grãos")
            self.assertIn(f"Inbox/{date_str}.md", out)
            self.assertIn(f"{SILVERBULLET_URL}/Inbox/{date_str}", out)

            note_file = space / "Inbox" / f"{date_str}.md"
            self.assertTrue(note_file.is_file())
            self.assertEqual(
                note_file.read_text(encoding="utf-8"),
                f"- {hh_mm} — Comprar café em grãos\n",
            )

            # Append second line
            h.handle("/nota Ideia para domingo...")
            lines = note_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[1].endswith("— Ideia para domingo..."))

            # Reject empty, oversized, control chars, traversal
            self.assertIn("Uso: /nota", h.handle("/nota"))
            ok_big, msg_big = append_silverbullet_note(space, "x" * 2001, now_ts=NOW_TS)
            self.assertFalse(ok_big)
            self.assertIn("2000", msg_big)
            ok_ctrl, _ = append_silverbullet_note(space, "linha1\nlinha2", now_ts=NOW_TS)
            self.assertFalse(ok_ctrl)
            ok_nul, _ = append_silverbullet_note(space, "abc\x00def", now_ts=NOW_TS)
            self.assertFalse(ok_nul)
            ok_trav, _ = append_silverbullet_note(space, "../secret", now_ts=NOW_TS)
            self.assertFalse(ok_trav)

            # Reject symlinked Inbox pointing outside space
            outside = Path(tmp) / "outside"
            outside.mkdir()
            sym_space = Path(tmp) / "sym_space"
            sym_space.mkdir()
            (sym_space / "Inbox").symlink_to(outside)
            ok_sym, _ = append_silverbullet_note(sym_space, "teste", now_ts=NOW_TS)
            self.assertFalse(ok_sym)

    def test_salvar_readeck_unconfigured_configured_and_ssrf(self) -> None:
        # SSRF rejection
        for bad in (
            "ftp://example.com/a",
            "file:///etc/passwd",
            "http://127.0.0.1/admin",
            "http://localhost:8182/api/bookmarks",
            "http://192.168.1.10/",
            "http://10.0.0.1/",
            "http://172.16.0.5/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
            "http://[::ffff:127.0.0.1]/",
            "http://user:pass@example.com/",
            "https://example.com:8443/x",
            "http://2130706433/",
            "http://0x7f000001/",
            "http://router.local/",
            "http://intranet/",
        ):
            self.assertIsNone(validate_bookmark_url(bad), f"should block {bad!r}")

        self.assertEqual(
            validate_bookmark_url("https://example.com/post?a=1,"),
            "https://example.com/post?a=1",
        )

        # Unconfigured token -> concise setup hint
        h_no_tok = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json", readeck_api_token=""),
            clock=lambda: NOW_TS,
        )
        self.assertEqual(h_no_tok.handle("/salvar https://example.com/artigo"), READECK_SETUP_HINT)
        self.assertIn("bloqueada", h_no_tok.handle("/salvar http://127.0.0.1:8182/secret"))
        self.assertIn("Uso: /salvar", h_no_tok.handle("/salvar"))

        # Configured token -> POSTs with/without 'domingo'
        calls: list[tuple[str, list[str], str]] = []

        def fake_save(url: str, labels: list[str], token: str, _timeout: int) -> tuple[bool, str]:
            calls.append((url, labels, token))
            return (True, "HTTP 202")

        h_ok = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json", readeck_api_token="tok-readeck-dummy"),
            readeck_save=fake_save,
            clock=lambda: NOW_TS,
        )
        r1 = h_ok.handle("/salvar https://example.com/longread domingo")
        self.assertIn("domingo", r1)
        self.assertIn(READECK_URL, r1)
        r2 = h_ok.handle("/salvar https://example.com/quick")
        self.assertNotIn("domingo", r2)
        self.assertIn(READECK_URL, r2)
        self.assertEqual(
            calls,
            [
                ("https://example.com/longread", ["domingo"], "tok-readeck-dummy"),
                ("https://example.com/quick", [], "tok-readeck-dummy"),
            ],
        )

    def test_gasto_parsing_and_confirm_cancel_callbacks(self) -> None:
        self.assertEqual(parse_brl_expense("42,90 mercado"), (4290, "mercado"))
        self.assertEqual(parse_brl_expense("R$ 15.50 café"), (1550, "café"))
        self.assertEqual(parse_brl_expense("R$1.234,56 geladeira nova"), (123456, "geladeira nova"))
        self.assertEqual(parse_brl_expense("50 gasolina"), (5000, "gasolina"))
        self.assertEqual(format_brl_cents(4290), "R$ 42,90")
        self.assertEqual(format_brl_cents(123456), "R$ 1.234,56")
        for bad in ("", "42,90", "0 mercado", "0,00 mercado", "-10 mercado", "abc mercado"):
            self.assertIsNone(parse_brl_expense(bad), f"should reject {bad!r}")

        with tempfile.TemporaryDirectory() as tmp:
            now = [NOW_TS]
            store = StateStore(Path(tmp) / "state.db", clock=lambda: now[0])
            sent: list[tuple[int, str, str]] = []

            def fake_add(cents: int, desc: str, token: str, _timeout: int) -> tuple[bool, str]:
                sent.append((cents, desc, token))
                return (True, "HTTP 200")

            h = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json", ezbookkeeping_token="tok-ez-dummy"),
                state=store,
                ezbookkeeping_add=fake_add,
                clock=lambda: now[0],
            )

            # Confirm flow (configured)
            txt, kb = h.handle_with_markup("/gasto 42,90 mercado")
            self.assertIn("R$ 42,90", txt)
            self.assertIn("mercado", txt)
            self.assertIsNotNone(kb)
            assert kb is not None
            ok_cb = kb["inline_keyboard"][0][0]["callback_data"]
            self.assertTrue(ok_cb.startswith("gasto:ok:"))
            action_id = ok_cb.split(":", 2)[2]

            toast, edited = h.handle_gasto_callback("ok", action_id)
            self.assertIn("registrado", toast.lower())
            self.assertIn(EZBOOKKEEPING_URL, edited)
            self.assertEqual(sent, [(4290, "mercado", "tok-ez-dummy")])

            # Double-confirm rejected
            toast2, _ = h.handle_gasto_callback("ok", action_id)
            self.assertIn("já processada", toast2.lower())
            self.assertEqual(len(sent), 1)

            # Cancel flow
            _txt_c, kb_c = h.handle_with_markup("/gasto R$ 15.50 café")
            assert kb_c is not None
            no_id = kb_c["inline_keyboard"][0][1]["callback_data"].split(":", 2)[2]
            toast_c, edited_c = h.handle_gasto_callback("no", no_id)
            self.assertIn("cancelado", toast_c.lower())
            self.assertIn("R$ 15,50", edited_c)
            self.assertEqual(len(sent), 1)

            # Unconfigured token flow
            h_no_tok = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json", ezbookkeeping_token=""),
                state=store,
                ezbookkeeping_add=fake_add,
                clock=lambda: now[0],
            )
            _txt_u, kb_u = h_no_tok.handle_with_markup("/gasto 20 padaria")
            assert kb_u is not None
            u_id = kb_u["inline_keyboard"][0][0]["callback_data"].split(":", 2)[2]
            toast_u, edited_u = h_no_tok.handle_gasto_callback("ok", u_id)
            self.assertIn("não configurado", toast_u.lower())
            self.assertIn(EZBOOKKEEPING_SETUP_HINT, edited_u)
            self.assertEqual(len(sent), 1)

            # Expired action flow (>10 min)
            _txt_e, kb_e = h.handle_with_markup("/gasto 99 livro")
            assert kb_e is not None
            e_id = kb_e["inline_keyboard"][0][0]["callback_data"].split(":", 2)[2]
            now[0] += 601.0
            toast_e, edited_e = h.handle_gasto_callback("ok", e_id)
            self.assertIn("expirada", toast_e.lower())
            self.assertIn("expirada", edited_e.lower())
            self.assertEqual(len(sent), 1)

    def test_buscar_local_only_and_local_button(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "dados"
            (mount / "midia" / "cursos" / "Python 2026").mkdir(parents=True)
            store = StateStore(root / "state.db", clock=lambda: NOW_TS)
            store.replace_telegram_topics(
                [
                    ("2453023315", "Acervo Dev", "10333", "Python 2026"),
                    ("2453023315", "Acervo Dev", "10400", "Python Async"),
                ]
            )
            h = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json"),
                state=store,
                data_mount=mount,
                clock=lambda: NOW_TS,
            )
            txt, kb = h.handle_with_markup("/buscar python")
            self.assertIn("Python 2026 [local]", txt)
            self.assertIn("Python Async", txt)
            self.assertIsNotNone(kb)
            assert kb is not None
            rows = kb["inline_keyboard"]
            self.assertEqual(len(rows), 2)
            # First match has both [⬇️ Baixar] and [📂 Local]
            self.assertEqual(len(rows[0]), 2)
            self.assertTrue(rows[0][0]["callback_data"].startswith("buscar:dl:"))
            self.assertIn("cursos/Python%202026/", rows[0][1]["url"])
            # Second match only has [⬇️ Baixar]
            self.assertEqual(len(rows[1]), 1)

    def test_continuar_progress_hoje_summary_and_mark_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            space = root / "space"
            cursos_dir = space / "Cursos"
            cursos_dir.mkdir(parents=True)
            md = cursos_dir / "Docker 101.md"
            md.write_text(
                "# Docker 101\n\nProgresso: 1/3 aulas\n\n## Aulas\n"
                "- [x] 01-intro.mp4\n"
                "- [ ] 02-compose.mp4\n"
                "- [ ] 03-swarm.mp4\n",
                encoding="utf-8",
            )
            store = StateStore(root / "state.db", clock=lambda: NOW_TS)
            h = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json", silverbullet_space_dir=space),
                state=store,
                data_mount=root / "dados",
                sunday_dir=root / "no-sunday",
                homebox_db_path=root / "no-homebox.db",
                clock=lambda: NOW_TS,
            )

            # /hoje includes active course progress
            hoje_txt, _ = h.cmd_hoje()
            self.assertIn("Docker 101 (1/3 aulas)", hoje_txt)
            self.assertIn("02-compose.mp4", hoje_txt)

            # /continuar shows progress + [▶️ Abrir], [✅ Concluída], [📋 Checklist]
            txt, kb = h.handle_with_markup("/continuar")
            self.assertIn("Docker 101", txt)
            self.assertIn("1/3 aulas", txt)
            self.assertIn("02-compose.mp4", txt)
            assert kb is not None
            row = kb["inline_keyboard"][0]
            done_btn = [b for b in row if b.get("callback_data", "").startswith("estudo:done:")][0]
            aid = done_btn["callback_data"].split(":", 2)[2]

            toast, updated_txt, _updated_kb = h.handle_estudo_done_callback(aid)
            self.assertIn("2/3", toast)
            self.assertIn("2/3 aulas", updated_txt)
            self.assertIn("03-swarm.mp4", updated_txt)
            self.assertIn("- [x] 02-compose.mp4", md.read_text(encoding="utf-8"))

    def test_enviar_command_confirm_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "dados"
            filmes = mount / "midia" / "filmes"
            filmes.mkdir(parents=True)
            (filmes / "MeuDoc.pdf").write_bytes(b"pdf-data")
            store = StateStore(root / "state.db", clock=lambda: NOW_TS)
            h = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json"),
                state=store,
                data_mount=mount,
                clock=lambda: NOW_TS,
            )
            txt, kb = h.handle_with_markup("/enviar meudoc")
            self.assertIn("MeuDoc.pdf", txt)
            assert kb is not None
            self.assertTrue(kb["inline_keyboard"][0][0]["callback_data"].startswith("enviar:ok:"))
            self.assertTrue(kb["inline_keyboard"][0][1]["callback_data"].startswith("enviar:no:"))

    def test_curso_auto_resolves_topic_name_from_catalog(self) -> None:
        from bot import _handle_curso_command
        from downloads import DownloadInbox

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db", clock=lambda: NOW_TS)
            store.replace_telegram_topics([("2453023315", "Acervo", "10333", "Go Completo")])
            inbox = DownloadInbox(state=store, data_mount=root / "dados", ismount=lambda _p: True)
            reply, _kb = _handle_curso_command("/curso https://t.me/c/2453023315/10333", inbox, state=store)
            self.assertIn("Go Completo", reply)
            jobs = store.list_download_jobs(limit=5)
            self.assertEqual(len(jobs), 1)
            self.assertTrue(str(jobs[0]["dest"]).endswith("midia/cursos/Go Completo"))

    def test_sussurro_srt_parsing_and_recent_cues(self) -> None:
        srt_text = (
            "\ufeff1\n"
            "00:00:05,000 --> 00:00:08,000\n"
            "<i>Primeira</i> fala.\n\n"
            "2\n"
            "00:00:12,500 --> 00:00:15,000\n"
            "<b>Segunda</b>\n"
            "em duas linhas!\n\n"
            "3\n"
            "00:00:20,000 --> 00:00:23,000\n"
            "{\\an8}<font color=\"#ffff00\">Terceira</font> fala.\n\n"
            "4\n"
            "00:00:30,000 --> 00:00:33,000\n"
            "Quarta fala.\n\n"
            "5\n"
            "00:00:40,000 --> 00:00:42,000\n"
            "Quinta fala.\n\n"
            "6\n"
            "00:00:42,000 --> 00:00:45,000\n"
            "Futura demais.\n"
        )
        cues = parse_srt_text(srt_text)
        self.assertEqual(len(cues), 6)
        self.assertEqual(cues[0][2], "Primeira fala.")
        self.assertEqual(cues[1][2], "Segunda em duas linhas!")
        self.assertEqual(cues[2][2], "Terceira fala.")

        # pos_sec = 40.5 -> cutoff = 41.5 -> cues 1..5 eligible -> last 4 are cues 2..5
        recent = extract_recent_cues(cues, 40.5, limit=4)
        self.assertEqual(
            [c[2] for c in recent],
            ["Segunda em duas linhas!", "Terceira fala.", "Quarta fala.", "Quinta fala."],
        )

        # Latin-1 fallback from disk
        with tempfile.TemporaryDirectory() as tmp:
            srt_file = Path(tmp) / "filme.pt-BR.srt"
            srt_file.write_bytes(
                "1\n00:01:02,000 --> 00:01:05,000\nNão há coração sem ação.\n".encode("latin-1")
            )
            disk_cues = parse_srt_cues(srt_file)
            self.assertEqual(len(disk_cues), 1)
            self.assertEqual(disk_cues[0][2], "Não há coração sem ação.")

        self.assertEqual(format_timestamp_mmss(65), "01:05")
        self.assertEqual(format_timestamp_mmss(3723), "01:02:03")

    def test_sussurro_subtitle_preference_and_traversal_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media_root = root / "midia"
            movie_dir = media_root / "filmes" / "Duna"
            movie_dir.mkdir(parents=True)
            mkv = movie_dir / "Duna.mkv"
            mkv.write_bytes(b"")

            # Create lower-priority subs first, then higher-priority subs
            (movie_dir / "Duna.srt").write_text("base", encoding="utf-8")
            self.assertEqual(find_matching_srt(str(mkv), media_root=media_root).name, "Duna.srt")
            (movie_dir / "Duna.en.srt").write_text("en", encoding="utf-8")
            self.assertEqual(find_matching_srt(str(mkv), media_root=media_root).name, "Duna.en.srt")
            (movie_dir / "Duna.pt.srt").write_text("pt", encoding="utf-8")
            self.assertEqual(find_matching_srt(str(mkv), media_root=media_root).name, "Duna.pt.srt")
            (movie_dir / "Duna.pt-PT.srt").write_text("pt-PT", encoding="utf-8")
            self.assertEqual(find_matching_srt(str(mkv), media_root=media_root).name, "Duna.pt-PT.srt")
            (movie_dir / "Duna.pt-BR.srt").write_text("pt-BR", encoding="utf-8")
            self.assertEqual(find_matching_srt(str(mkv), media_root=media_root).name, "Duna.pt-BR.srt")

            # Reject path traversal, relative paths, and outside media_root
            outside = root / "secret"
            outside.mkdir()
            outside_mkv = outside / "secret.mkv"
            outside_mkv.write_bytes(b"")
            (outside / "secret.pt-BR.srt").write_text("nope", encoding="utf-8")

            self.assertIsNone(find_matching_srt(str(outside_mkv), media_root=media_root))
            self.assertIsNone(
                find_matching_srt(f"{media_root}/filmes/../../secret/secret.mkv", media_root=media_root)
            )
            self.assertIsNone(find_matching_srt("filmes/Duna/Duna.mkv", media_root=media_root))

            # Reject symlinked .srt pointing outside media_root
            sym_dir = media_root / "filmes" / "Sym"
            sym_dir.mkdir(parents=True)
            sym_mkv = sym_dir / "Sym.mkv"
            sym_mkv.write_bytes(b"")
            (sym_dir / "Sym.pt-BR.srt").symlink_to(outside / "secret.pt-BR.srt")
            self.assertIsNone(find_matching_srt(str(sym_mkv), media_root=media_root))

    def test_sussurro_command_flows_and_refresh_callback(self) -> None:
        # 1. Missing JELLYFIN_API_KEY
        h_no_key = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json", jellyfin_api_key=""),
            clock=lambda: NOW_TS,
        )
        txt_no_key, kb_no_key = h_no_key.handle_with_markup("/sussurro")
        self.assertEqual(txt_no_key, JELLYFIN_SETUP_HINT)
        self.assertIn("https://flix.home.gabrielbrina.com.br/", txt_no_key)
        self.assertIn("/etc/default/brina-telegram-bot", txt_no_key)
        self.assertIsNone(kb_no_key)

        # 2. No active session
        h_idle = CommandHandler(
            _make_config(FIXTURES / "watchdog-ok.json", jellyfin_api_key="dummy-key"),
            jellyfin_sessions=lambda _key, _timeout: [{"Id": "idle-1"}],
            clock=lambda: NOW_TS,
        )
        txt_idle, kb_idle = h_idle.handle_with_markup("/sussurro")
        self.assertIn("nenhuma reprodução ativa", txt_idle.lower())
        self.assertEqual(kb_idle["inline_keyboard"][0][0]["callback_data"], "sussurro:refresh")

        # 3. Active session -> picks playing over paused, converts PositionTicks, last 4 cues
        with tempfile.TemporaryDirectory() as tmp:
            media_root = Path(tmp) / "midia"
            ep_dir = media_root / "series" / "Severance"
            ep_dir.mkdir(parents=True)
            ep_mkv = ep_dir / "S01E02.mkv"
            ep_mkv.write_bytes(b"")
            (ep_dir / "S01E02.pt-BR.srt").write_text(
                "1\n00:00:10,000 --> 00:00:12,000\nFala um\n\n"
                "2\n00:00:20,000 --> 00:00:22,000\n<i>Fala dois</i>\n\n"
                "3\n00:00:30,000 --> 00:00:32,000\nFala três\n\n"
                "4\n00:00:40,000 --> 00:00:42,000\n<b>Fala quatro</b>\n\n"
                "5\n00:00:50,000 --> 00:00:52,000\nFala cinco\n\n"
                "6\n00:01:05,000 --> 00:01:07,000\nAinda não dita\n",
                encoding="utf-8",
            )
            sessions = [
                {
                    "NowPlayingItem": {"Name": "Pausado", "Path": str(ep_mkv)},
                    "PlayState": {"PositionTicks": 100_000_000, "IsPaused": True},
                },
                {
                    "NowPlayingItem": {
                        "SeriesName": "Severance",
                        "ParentIndexNumber": 1,
                        "IndexNumber": 2,
                        "Name": "Half Loop",
                        "Path": str(ep_mkv),
                    },
                    "PlayState": {"PositionTicks": 520_000_000, "IsPaused": False},
                },
            ]
            picked = pick_active_jellyfin_session(sessions)
            self.assertIsNotNone(picked)
            assert picked is not None
            self.assertEqual(format_media_title(picked["NowPlayingItem"]), "Severance — S01E02 Half Loop")

            h_ok = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json", jellyfin_api_key="dummy-key"),
                media_root=media_root,
                jellyfin_sessions=lambda _key, _timeout: sessions,
                clock=lambda: NOW_TS,
            )
            txt_ok, kb_ok = h_ok.handle_with_markup("/sussurro")
            self.assertIn("Severance — S01E02 Half Loop", txt_ok)
            self.assertIn("00:52", txt_ok)
            self.assertIn("S01E02.pt-BR.srt", txt_ok)
            self.assertNotIn("Fala um", txt_ok)
            self.assertIn("[00:20] Fala dois", txt_ok)
            self.assertIn("[00:30] Fala três", txt_ok)
            self.assertIn("[00:40] Fala quatro", txt_ok)
            self.assertIn("[00:50] Fala cinco", txt_ok)
            self.assertNotIn("Ainda não dita", txt_ok)
            self.assertEqual(kb_ok["inline_keyboard"][0][0]["callback_data"], "sussurro:refresh")
            self.assertEqual(kb_ok["inline_keyboard"][0][0]["text"], "🔄 Atualizar falas")

            # Panel view includes Sussurro refresh button + panel keyboard
            p_txt, p_kb = h_ok.render_panel_view("sussurro")
            self.assertIn("Severance — S01E02 Half Loop", p_txt)
            self.assertEqual(p_kb["inline_keyboard"][0][0]["callback_data"], "sussurro:refresh")

            # Callback handler in bot.py
            from bot import _handle_callback

            answered: list[tuple[str, str]] = []
            edited: list[tuple[int, int, str, dict | None]] = []

            class FakeTelegram:
                def answer_callback_query(self, cb_id: str, text: str = "") -> None:
                    answered.append((cb_id, text))

                def edit_message_text(
                    self, chat_id: int, msg_id: int, text: str, reply_markup: dict | None = None
                ) -> None:
                    edited.append((chat_id, msg_id, text, reply_markup))

            _handle_callback(
                "sussurro:refresh",
                123456789,
                42,
                "cb-1",
                handler=h_ok,
                inbox=None,  # type: ignore[arg-type]
                telegram=FakeTelegram(),  # type: ignore[arg-type]
            )
            self.assertEqual(len(answered), 1)
            self.assertEqual(len(edited), 1)
            self.assertIn("Severance — S01E02 Half Loop", edited[0][2])
            self.assertEqual(edited[0][3]["inline_keyboard"][0][0]["callback_data"], "sussurro:refresh")

    def test_repetir_command_fila_button_and_callback(self) -> None:
        from bot import _handle_callback, _handle_repetir_command
        from downloads import DownloadInbox

        # Registered in BOT_COMMANDS and HELP_TEXT
        cmd_names = [c["command"] for c in BOT_COMMANDS]
        self.assertIn("repetir", cmd_names)
        self.assertIn("/repetir <id>", HELP_TEXT)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db")
            inbox = DownloadInbox(state=store, data_mount=root, ismount=lambda _p: True)
            handler = CommandHandler(
                _make_config(FIXTURES / "watchdog-ok.json"),
                state=store,
                clock=lambda: NOW_TS,
            )

            # CommandHandler without inbox validates syntax
            bad_txt, bad_kb = handler.handle_with_markup("/repetir")
            self.assertIn("Uso: /repetir <id>", bad_txt)
            self.assertIsNone(bad_kb)

            # Create a failed job and a done job
            fid = store.enqueue_download_job("gofile", "https://gofile.io/d/Fail14", str(root / "filmes"))
            assert fid is not None
            store.update_download_job(fid, status="failed", result="HTTP 502")
            did = store.enqueue_download_job("gofile", "https://gofile.io/d/Done15", str(root / "filmes"))
            assert did is not None
            store.update_download_job(did, status="done", result="ok")

            # /fila shows retry button ONLY for failed job
            fila_txt, fila_kb = handler.cmd_fila()
            self.assertIn(f"#{fid}", fila_txt)
            self.assertIsNotNone(fila_kb)
            all_cbs = [btn["callback_data"] for row in fila_kb["inline_keyboard"] for btn in row]
            self.assertIn(f"retry:{fid}", all_cbs)
            self.assertNotIn(f"retry:{did}", all_cbs)

            # /repetir #14 (with hash) and /retry alias
            rep_txt, rep_kb = _handle_repetir_command(f"/repetir #{fid}", inbox, 123456789)
            self.assertIn(f"#{fid}", rep_txt)
            self.assertIsNotNone(rep_kb)
            new_id = int(rep_kb["inline_keyboard"][0][0]["callback_data"].split(":")[-1])
            self.assertEqual(store.get_download_job(new_id)["url"], "https://gofile.io/d/Fail14")

            # /retry rejects done job
            done_txt, done_kb = _handle_repetir_command(f"/retry {did}", inbox, 123456789)
            self.assertIn("concluído", done_txt)
            self.assertIsNone(done_kb)

            # /repetir rejects invalid arg
            inv_txt, inv_kb = _handle_repetir_command("/repetir abc", inbox, 123456789)
            self.assertIn("Uso: /repetir <id>", inv_txt)
            self.assertIsNone(inv_kb)

            # Callback retry:<id>
            answered: list[tuple[str, str]] = []
            sent: list[tuple[int, str, dict | None]] = []

            class FakeTelegram:
                def answer_callback_query(self, cb_id: str, text: str = "") -> None:
                    answered.append((cb_id, text))

                def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None) -> int:
                    sent.append((chat_id, text, reply_markup))
                    return 777

            _handle_callback(
                f"retry:{fid}",
                123456789,
                55,
                "cb-retry-1",
                handler=handler,
                inbox=inbox,
                telegram=FakeTelegram(),  # type: ignore[arg-type]
                state=store,
            )
            self.assertEqual(len(answered), 1)
            self.assertEqual(len(sent), 1)
            self.assertIn("reenfileirado", sent[0][1])
            cb_new_id = int(sent[0][2]["inline_keyboard"][0][0]["callback_data"].split(":")[-1])
            self.assertEqual(store.get_download_job(cb_new_id)["message_id"], 777)

            # Callback retry:bad
            _handle_callback(
                "retry:bad",
                123456789,
                55,
                "cb-retry-2",
                handler=handler,
                inbox=inbox,
                telegram=FakeTelegram(),  # type: ignore[arg-type]
                state=store,
            )
            self.assertEqual(answered[-1][1], "ID inválido.")


if __name__ == "__main__":
    unittest.main()
