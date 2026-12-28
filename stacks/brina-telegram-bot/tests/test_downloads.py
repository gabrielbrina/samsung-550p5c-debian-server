"""Unit tests for downloads.py (Gofile & Google Drive detection and safety)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from downloads import (
    DEFAULT_TDL_BIN,
    DEFAULT_TDL_STORAGE_PATH,
    DownloadError,
    DownloadInbox,
    FLOODWAIT_DEFAULT_SECONDS,
    FloodWaitError,
    MAX_QUEUED_JOBS,
    MAX_TDL_UPLOAD_BYTES,
    MIN_FREE_BYTES_AFTER_EXTRACT,
    TDL_TOPIC_DOWNLOAD_TIMEOUT_SECONDS,
    TopicConfirmationRequired,
    X_VIDEO_FORMAT,
    YT_VIDEO_FORMAT,
    build_copyparty_url,
    build_gdown_argv,
    build_tdl_argv,
    build_tdl_chat_ls_argv,
    build_tdl_export_argv,
    build_tdl_file_argv,
    build_tdl_up_argv,
    build_topic_inventory,
    build_yt_ytdlp_argv,
    build_ytdlp_argv,
    classify_topic_message_file,
    decode_topic_job_target,
    download_telegram_via_tdl,
    encode_topic_job_target,
    extract_archive_7z,
    extract_course_archives,
    extract_gdrive_urls,
    extract_gofile_ids,
    extract_telegram_urls,
    extract_x_urls,
    extract_yt_urls,
    find_course_archives,
    find_missing_split_parts,
    format_topic_inventory,
    generate_course_checklist,
    is_geo_block_error,
    is_gofile_download_url,
    is_tdl_invalid_message_error,
    is_tdl_session_error,
    parse_7z_slt_output,
    parse_course_command,
    parse_course_command_with_limit,
    parse_download_requests,
    parse_floodwait_seconds,
    parse_tdl_chat_ls_json,
    parse_telegram_private_link,
    refresh_telegram_catalog,
    resolve_course_destination,
    resolve_destination,
    sanitize_course_name,
    sanitize_filename,
    search_local_upload_files,
    select_topic_batch,
    sort_topic_messages,
    upload_telegram_via_tdl,
    validate_archive_entry_path,
    validate_gdrive_url,
    validate_telegram_url,
    validate_upload_path,
    validate_x_url,
    validate_yt_url,
)
from state import StateStore


class TestDownloads(unittest.TestCase):
    def test_extract_gofile_ids(self) -> None:
        text = "baixa esse https://gofile.io/d/AbC123 e https://www.gofile.io/d/XyZ999 e https://gofile.io/d/AbC123."
        self.assertEqual(extract_gofile_ids(text), ["AbC123", "XyZ999"])
        self.assertEqual(extract_gofile_ids("https://evilgofile.io/d/AbC123"), [])
        self.assertEqual(extract_gofile_ids("https://gofile.io/d/../etc"), [])

    def test_validate_and_extract_gdrive_urls(self) -> None:
        file_url = "https://drive.google.com/file/d/1aBcDeFgHiJk/view?usp=sharing"
        folder_url = "https://drive.google.com/drive/folders/9zYxWvUtSrQp?usp=drive_link"
        self.assertEqual(validate_gdrive_url(file_url + "),"), file_url)
        self.assertEqual(
            extract_gdrive_urls(f"segue {file_url}. e pasta {folder_url}"),
            [file_url, folder_url],
        )
        # Reject spoofed hosts, userinfo, non-http schemes, or flags
        for bad in (
            "https://evil-drive.google.com/file/d/123/view",
            "https://drive.google.com.evil.com/file/d/123/view",
            "https://user:pass@drive.google.com/file/d/123/view",
            "ftp://drive.google.com/file/d/123/view",
            "https://drive.google.com/",
            "-O /etc/passwd",
        ):
            self.assertIsNone(validate_gdrive_url(bad), msg=f"should reject {bad}")

    def test_is_gofile_download_url(self) -> None:
        self.assertTrue(is_gofile_download_url("https://store1.gofile.io/download/abc/video.mkv"))
        self.assertTrue(is_gofile_download_url("https://gofile.io/download/abc/video.mkv"))
        self.assertFalse(is_gofile_download_url("http://store1.gofile.io/download/abc/video.mkv"))
        self.assertFalse(is_gofile_download_url("https://127.0.0.1/secret"))
        self.assertFalse(is_gofile_download_url("https://gofile.io.evil.com/x"))
        self.assertFalse(is_gofile_download_url("https://user@store1.gofile.io/x"))

    def test_resolve_destination_filmes_vs_series(self) -> None:
        self.assertEqual(
            resolve_destination("https://gofile.io/d/abc123", Path("/srv/dados")),
            Path("/srv/dados/midia/filmes"),
        )
        self.assertEqual(
            resolve_destination("série nova https://gofile.io/d/abc123", Path("/srv/dados")),
            Path("/srv/dados/midia/series"),
        )
        self.assertEqual(
            resolve_destination("serie https://drive.google.com/drive/folders/xyz", Path("/srv/dados")),
            Path("/srv/dados/midia/series"),
        )

    def test_sanitize_filename_prevents_traversal(self) -> None:
        self.assertEqual(sanitize_filename("../../etc/passwd"), "passwd")
        self.assertEqual(sanitize_filename("..\\..\\evil.sh"), "evil.sh")
        self.assertEqual(sanitize_filename(".."), "download.bin")
        self.assertEqual(sanitize_filename(""), "download.bin")
        self.assertEqual(sanitize_filename("Meu Filme (2025).mkv"), "Meu Filme (2025).mkv")

    def test_build_gdown_argv(self) -> None:
        gdown = Path("/opt/samsung-homelab-bot/.venv/bin/gdown")
        dest = Path("/srv/dados/midia/filmes")
        file_url = "https://drive.google.com/file/d/12345/view"
        folder_url = "https://drive.google.com/drive/folders/98765"

        self.assertEqual(
            build_gdown_argv(gdown, file_url, dest),
            [str(gdown), "--fuzzy", file_url, "-O", "/srv/dados/midia/filmes/"],
        )
        self.assertEqual(
            build_gdown_argv(gdown, folder_url, dest),
            [str(gdown), "--folder", folder_url, "-O", "/srv/dados/midia/filmes"],
        )

    def test_validate_and_extract_x_urls(self) -> None:
        canonical = "https://x.com/user_name/status/1234567890123456789"
        self.assertEqual(
            validate_x_url("https://x.com/user_name/status/1234567890123456789?s=20&t=abc"),
            canonical,
        )
        self.assertEqual(
            validate_x_url("https://twitter.com/user_name/status/1234567890123456789."),
            canonical,
        )
        self.assertEqual(
            validate_x_url("https://fxtwitter.com/user_name/status/1234567890123456789"),
            canonical,
        )
        self.assertEqual(
            validate_x_url("https://vxtwitter.com/user_name/status/1234567890123456789"),
            canonical,
        )
        # /video/1 and /photo/1 suffixes must be stripped so yt-dlp accepts X GIFs
        self.assertEqual(
            validate_x_url("https://x.com/weasleygn/status/2137232247048618059/video/1"),
            "https://x.com/weasleygn/status/2137232247048618059",
        )
        self.assertEqual(
            validate_x_url("https://twitter.com/user_name/status/1234567890123456789/photo/1?s=20"),
            canonical,
        )
        self.assertEqual(
            extract_x_urls(
                "olha https://fxtwitter.com/user_name/status/1234567890123456789/video/1 "
                "e duplicado https://x.com/user_name/status/1234567890123456789"
            ),
            [canonical],
        )
        for bad in (
            "https://evil-x.com/user/status/123",
            "https://x.com.evil.com/user/status/123",
            "https://user@x.com/user/status/123",
            "https://x.com/home",
            "https://x.com/user/status/notanumber",
            "ftp://x.com/user/status/123",
        ):
            self.assertIsNone(validate_x_url(bad), msg=f"should reject {bad}")

    def test_build_ytdlp_argv(self) -> None:
        ytdlp = Path("/usr/local/bin/yt-dlp")
        dest = Path("/srv/dados/compartilhado/telegram/x")
        argv = build_ytdlp_argv(ytdlp, "https://vxtwitter.com/foo/status/42/video/1?s=20", dest)
        self.assertEqual(argv[0], str(ytdlp))
        self.assertIn("--no-playlist", argv)
        self.assertIn(X_VIDEO_FORMAT, argv)
        self.assertIn("--", argv)
        self.assertEqual(argv[-1], "https://x.com/foo/status/42")

    def test_validate_and_extract_yt_urls(self) -> None:
        canonical = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        self.assertEqual(validate_yt_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s"), canonical)
        self.assertEqual(validate_yt_url("https://m.youtube.com/watch?v=dQw4w9WgXcQ"), canonical)
        self.assertEqual(validate_yt_url("https://youtu.be/dQw4w9WgXcQ?si=abc"), canonical)
        self.assertEqual(validate_yt_url("https://www.youtube.com/shorts/dQw4w9WgXcQ"), canonical)
        self.assertEqual(
            extract_yt_urls(
                "mira https://youtu.be/dQw4w9WgXcQ e https://m.youtube.com/watch?v=dQw4w9WgXcQ "
                "e https://youtube.com/shorts/abc123DEF45"
            ),
            [canonical, "https://www.youtube.com/watch?v=abc123DEF45"],
        )
        for bad in (
            "https://evil-youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
            "https://user@youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtube.com/watch?v=short",
            "https://youtu.be/",
            "ftp://youtu.be/dQw4w9WgXcQ",
        ):
            self.assertIsNone(validate_yt_url(bad), msg=f"should reject {bad}")

    def test_build_yt_ytdlp_argv_and_geo_bypass(self) -> None:
        ytdlp = Path("/usr/local/bin/yt-dlp")
        dest = Path("/srv/dados/compartilhado/telegram/yt")
        argv = build_yt_ytdlp_argv(ytdlp, "https://youtu.be/dQw4w9WgXcQ", dest)
        self.assertIn("--geo-bypass", argv)
        self.assertIn("--no-playlist", argv)
        self.assertIn(YT_VIDEO_FORMAT, argv)
        self.assertNotIn("--proxy", argv)
        self.assertEqual(argv[-1], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        argv_proxy = build_yt_ytdlp_argv(
            ytdlp,
            "https://youtube.com/shorts/dQw4w9WgXcQ",
            dest,
            proxy="socks5h://127.0.0.1:1080",
        )
        idx = argv_proxy.index("--proxy")
        self.assertEqual(argv_proxy[idx + 1], "socks5h://127.0.0.1:1080")
        self.assertIn("--geo-bypass", argv_proxy)

        self.assertTrue(is_geo_block_error("ERROR: Video unavailable. This video is not available in your country"))
        self.assertTrue(is_geo_block_error("The uploader has not made this video available in your country"))
        self.assertFalse(is_geo_block_error("HTTP Error 404: Not Found"))

    def test_parse_download_requests_and_unmounted_guard(self) -> None:
        reqs = parse_download_requests(
            "série https://gofile.io/d/Ab12 https://drive.google.com/file/d/Xy34/view "
            "https://x.com/someone/status/999999 https://youtu.be/dQw4w9WgXcQ",
            data_mount=Path("/srv/dados"),
        )
        self.assertEqual(len(reqs), 4)
        self.assertEqual(reqs[0].kind, "gofile")
        self.assertEqual(reqs[1].kind, "gdrive")
        self.assertEqual(reqs[2].kind, "x")
        self.assertEqual(reqs[3].kind, "yt")
        self.assertEqual(reqs[0].dest, Path("/srv/dados/midia/series"))
        self.assertEqual(reqs[2].dest, Path("/srv/dados/compartilhado/telegram/x"))
        self.assertEqual(reqs[3].dest, Path("/srv/dados/compartilhado/telegram/yt"))

        inbox = DownloadInbox(ismount=lambda _p: False)
        messages: list[str] = []
        reply = inbox.try_enqueue("https://gofile.io/d/Ab12", messages.append)
        self.assertIsNotNone(reply)
        assert reply is not None
        self.assertIn("não está montado", reply)
        self.assertEqual(messages, [])

        self.assertIsNone(inbox.try_enqueue("/status", messages.append))

    def test_sqlite_queue_bound_cancel_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            j1 = store.enqueue_download_job("gofile", "AbC1", "/srv/dados/midia/filmes", max_queued=2)
            j2 = store.enqueue_download_job("x", "https://x.com/u/status/1", "/srv/dados/compartilhado/telegram/x", max_queued=2)
            j3 = store.enqueue_download_job("gdrive", "https://drive.google.com/file/d/1/view", "/srv/dados/midia/filmes", max_queued=2)
            self.assertIsNotNone(j1)
            self.assertIsNotNone(j2)
            self.assertIsNone(j3)  # bounded queue full

            claimed = store.claim_next_download_job()
            self.assertIsNotNone(claimed)
            assert claimed is not None
            self.assertEqual(claimed["id"], j1)
            self.assertEqual(claimed["status"], "running")

            # Crash recovery marks running as failed
            self.assertEqual(store.recover_interrupted_downloads(), 1)
            self.assertEqual(store.get_download_job(int(j1))["status"], "failed")

            # Cancel queued job
            self.assertTrue(store.cancel_download_job(int(j2)))
            self.assertEqual(store.get_download_job(int(j2))["status"], "cancelled")
            self.assertFalse(store.cancel_download_job(int(j2)))

            inbox = DownloadInbox(state=store, ismount=lambda _p: True)
            enq = inbox.enqueue_from_text("https://gofile.io/d/NewId99")
            self.assertIsNotNone(enq)
            assert enq is not None
            reply, markup = enq
            self.assertIn("na fila", reply)
            self.assertIsNotNone(markup)
            assert markup is not None
            self.assertTrue(markup["inline_keyboard"][0][0]["callback_data"].startswith("dl:cancel:"))

    def test_build_copyparty_url(self) -> None:
        self.assertEqual(
            build_copyparty_url(Path("/srv/dados/midia/filmes/Meu Filme (2026).mkv")),
            "https://files.home.gabrielbrina.com.br/filmes/Meu%20Filme%20%282026%29.mkv",
        )
        self.assertEqual(
            build_copyparty_url(Path("/srv/dados/midia/series/Série/Ep 01.mkv")),
            "https://files.home.gabrielbrina.com.br/series/S%C3%A9rie/Ep%2001.mkv",
        )
        self.assertEqual(
            build_copyparty_url(Path("/srv/dados/compartilhado/telegram/x/user_12345.mp4")),
            "https://files.home.gabrielbrina.com.br/telegram/x/user_12345.mp4",
        )
        self.assertEqual(
            build_copyparty_url(Path("/srv/dados/compartilhado/telegram/yt/Video_dQw4w9WgXcQ.mp4")),
            "https://files.home.gabrielbrina.com.br/telegram/yt/Video_dQw4w9WgXcQ.mp4",
        )
        self.assertEqual(
            build_copyparty_url(Path("/srv/dados/midia/filmes")),
            "https://files.home.gabrielbrina.com.br/filmes/",
        )
        self.assertEqual(
            build_copyparty_url(Path("/srv/dados/midia/cursos/Python 2026/Aula 01.mp4")),
            "https://files.home.gabrielbrina.com.br/cursos/Python%202026/Aula%2001.mp4",
        )
        self.assertEqual(
            build_copyparty_url(Path("/srv/dados/midia/cursos/geral")),
            "https://files.home.gabrielbrina.com.br/cursos/geral",
        )
        self.assertIsNone(build_copyparty_url(Path("/etc/passwd")))
        self.assertIsNone(build_copyparty_url(Path("/srv/dados/outro/secret.txt")))

    def test_validate_and_extract_telegram_urls(self) -> None:
        self.assertEqual(
            validate_telegram_url("https://t.me/c/1234567890/42"),
            "https://t.me/c/1234567890/42",
        )
        self.assertEqual(
            validate_telegram_url("https://t.me/c/1234567890/42?single"),
            "https://t.me/c/1234567890/42?single",
        )
        self.assertEqual(
            validate_telegram_url("https://t.me/c/1234567890/10/42."),
            "https://t.me/c/1234567890/10/42",
        )
        self.assertEqual(
            validate_telegram_url("http://www.t.me/meu_canal/99)"),
            "https://t.me/meu_canal/99",
        )
        self.assertEqual(
            extract_telegram_urls(
                "https://t.me/c/111/1\n"
                "https://t.me/c/111/2?single\n"
                "https://t.me/c/111/1\n"
                "https://t.me/c/111/5/20\n"
                "https://t.me/curso_publico/7"
            ),
            [
                "https://t.me/c/111/1",
                "https://t.me/c/111/2?single",
                "https://t.me/c/111/5/20",
                "https://t.me/curso_publico/7",
            ],
        )
        for bad in (
            "https://evil-t.me/c/123/4",
            "https://t.me.evil.com/c/123/4",
            "https://user:pass@t.me/c/123/4",
            "https://t.me/c/abc/4",
            "https://t.me/c/123/",
            "https://t.me/joinchat/12345",
            "ftp://t.me/c/123/4",
            "-u https://t.me/c/123/4",
        ):
            self.assertIsNone(validate_telegram_url(bad), msg=f"should reject {bad}")

    def test_sanitize_course_name_and_traversal_rejection(self) -> None:
        self.assertEqual(sanitize_course_name("Python Avançado 2026"), "Python Avançado 2026")
        self.assertEqual(sanitize_course_name("  Rust-101_Bootcamp  "), "Rust-101_Bootcamp")
        self.assertEqual(sanitize_course_name("../../etc/passwd"), "geral")
        self.assertEqual(sanitize_course_name("..\\secret"), "geral")
        self.assertEqual(sanitize_course_name("a/b"), "geral")
        self.assertEqual(sanitize_course_name("..."), "geral")
        self.assertEqual(sanitize_course_name("   "), "geral")
        self.assertEqual(sanitize_course_name(None), "geral")
        self.assertEqual(
            resolve_course_destination("../../etc", data_mount=Path("/srv/dados")),
            Path("/srv/dados/midia/cursos/geral"),
        )
        self.assertEqual(
            resolve_course_destination("Linux Server", data_mount=Path("/srv/dados")),
            Path("/srv/dados/midia/cursos/Linux Server"),
        )

    def test_parse_course_command(self) -> None:
        name, links = parse_course_command("Python 2026\nhttps://t.me/c/123/1\nhttps://t.me/c/123/2")
        self.assertEqual(name, "Python 2026")
        self.assertEqual(extract_telegram_urls(links), ["https://t.me/c/123/1", "https://t.me/c/123/2"])

        name2, links2 = parse_course_command("Docker https://t.me/c/999/5")
        self.assertEqual(name2, "Docker")
        self.assertEqual(extract_telegram_urls(links2), ["https://t.me/c/999/5"])

        name3, links3 = parse_course_command("Rust Básico")
        self.assertEqual(name3, "Rust Básico")
        self.assertEqual(links3, "")

    def test_build_tdl_argv_and_session_error(self) -> None:
        dest = Path("/srv/dados/midia/cursos/Python")
        argv = build_tdl_argv(
            DEFAULT_TDL_BIN,
            "https://t.me/c/123456/78?single",
            dest,
            storage_path=DEFAULT_TDL_STORAGE_PATH,
        )
        self.assertEqual(
            argv,
            [
                "/usr/local/bin/tdl",
                "--storage",
                "type=file,path=/var/lib/brina-telegram-bot/tdl",
                "dl",
                "-u",
                "https://t.me/c/123456/78?single",
                "-d",
                "/srv/dados/midia/cursos/Python",
                "--threads",
                "2",
                "--limit",
                "1",
                "--continue",
                "--skip-same",
            ],
        )
        self.assertTrue(is_tdl_session_error("Error: user is not logged in"))
        self.assertTrue(is_tdl_session_error("AUTH_KEY_UNREGISTERED"))
        self.assertFalse(is_tdl_session_error("connection reset by peer"))

        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            missing_storage = Path(tmp) / "no-session"
            with self.assertRaises(DownloadError) as ctx:
                download_telegram_via_tdl(
                    "https://t.me/c/123/4",
                    Path(tmp) / "out",
                    tdl_bin=fake_bin,
                    storage_path=missing_storage,
                )
            self.assertIn("Sessão do tdl não configurada", str(ctx.exception))

    def test_parse_telegram_private_link_and_topic_argv(self) -> None:
        self.assertEqual(
            parse_telegram_private_link("https://t.me/c/2453023315/10333"),
            ("2453023315", "10333"),
        )
        self.assertEqual(
            parse_telegram_private_link("https://t.me/c/2453023315/10333?single"),
            ("2453023315", "10333"),
        )
        # 3-segment message-in-topic links and public links are not 2-segment /c/<chat>/<msg> links
        self.assertIsNone(parse_telegram_private_link("https://t.me/c/2453023315/10333/10340"))
        self.assertIsNone(parse_telegram_private_link("https://t.me/curso_publico/7"))
        self.assertIsNone(parse_telegram_private_link("https://evil.example/c/123/4"))

        self.assertTrue(is_tdl_invalid_message_error("Error: invalid message 10333"))
        self.assertFalse(is_tdl_invalid_message_error("connection reset"))

        export_file = Path("/tmp/tdl-topic-test.json")
        dest = Path("/srv/dados/midia/cursos/Python")
        self.assertEqual(
            build_tdl_export_argv(
                DEFAULT_TDL_BIN,
                "2453023315",
                "10333",
                export_file,
                storage_path=DEFAULT_TDL_STORAGE_PATH,
            ),
            [
                "/usr/local/bin/tdl",
                "--storage",
                "type=file,path=/var/lib/brina-telegram-bot/tdl",
                "chat",
                "export",
                "-c",
                "2453023315",
                "--reply",
                "10333",
                "-o",
                "/tmp/tdl-topic-test.json",
            ],
        )
        self.assertEqual(
            build_tdl_file_argv(
                DEFAULT_TDL_BIN,
                export_file,
                dest,
                storage_path=DEFAULT_TDL_STORAGE_PATH,
            ),
            [
                "/usr/local/bin/tdl",
                "--storage",
                "type=file,path=/var/lib/brina-telegram-bot/tdl",
                "dl",
                "-f",
                "/tmp/tdl-topic-test.json",
                "-d",
                "/srv/dados/midia/cursos/Python",
                "--threads",
                "2",
                "--limit",
                "1",
                "--continue",
                "--skip-same",
            ],
        )

    def test_download_telegram_topic_fallback_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_storage = root / "tdl-session"
            fake_storage.mkdir()
            dest = root / "cursos" / "MeuCurso"
            calls: list[tuple[list[str], int]] = []
            exported_paths: list[Path] = []

            def fake_run(argv: list[str], *, env: dict[str, str], timeout: int, cancel_event=None, on_proc=None):
                calls.append((argv, timeout))
                if "dl" in argv and "-u" in argv:
                    return (1, "", "Error: invalid message 10333")
                if "chat" in argv and "export" in argv:
                    out_path = Path(argv[argv.index("-o") + 1])
                    exported_paths.append(out_path)
                    out_path.write_text(json.dumps({"id": 2453023315, "messages": [{"id": 10334}]}), encoding="utf-8")
                    return (0, "", "")
                if "dl" in argv and "-f" in argv:
                    (dest / "Aula 01.mp4").write_bytes(b"video-bytes")
                    return (0, "", "")
                raise AssertionError(f"Unexpected argv: {argv}")

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                files = download_telegram_via_tdl(
                    "https://t.me/c/2453023315/10333",
                    dest,
                    tdl_bin=fake_bin,
                    storage_path=fake_storage,
                )

            self.assertEqual([p.name for p in files], ["Aula 01.mp4"])
            self.assertEqual(len(calls), 3)
            # 1st call: tdl dl -u
            self.assertIn("-u", calls[0][0])
            # 2nd call: tdl chat export -c 2453023315 --reply 10333 -o <tmp>
            self.assertIn("export", calls[1][0])
            self.assertIn("-c", calls[1][0])
            self.assertIn("2453023315", calls[1][0])
            self.assertIn("--reply", calls[1][0])
            self.assertIn("10333", calls[1][0])
            # 3rd call: tdl dl -f <tmp> -d <dest> with generous 6h timeout
            self.assertIn("-f", calls[2][0])
            self.assertEqual(calls[2][1], TDL_TOPIC_DOWNLOAD_TIMEOUT_SECONDS)
            # Temp export file must be cleaned up
            self.assertEqual(len(exported_paths), 1)
            self.assertFalse(exported_paths[0].exists())

    def test_download_telegram_topic_fallback_empty_messages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_storage = root / "tdl-session"
            fake_storage.mkdir()
            dest = root / "cursos" / "Vazio"
            exported_paths: list[Path] = []
            calls: list[list[str]] = []

            def fake_run(argv: list[str], *, env: dict[str, str], timeout: int, cancel_event=None, on_proc=None):
                calls.append(argv)
                if "dl" in argv and "-u" in argv:
                    return (1, "", "Error: invalid message 10333")
                if "chat" in argv and "export" in argv:
                    out_path = Path(argv[argv.index("-o") + 1])
                    exported_paths.append(out_path)
                    out_path.write_text(json.dumps({"id": 2453023315, "messages": []}), encoding="utf-8")
                    return (0, "", "")
                raise AssertionError(f"Unexpected argv: {argv}")

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                with self.assertRaises(DownloadError) as ctx:
                    download_telegram_via_tdl(
                        "https://t.me/c/2453023315/10333",
                        dest,
                        tdl_bin=fake_bin,
                        storage_path=fake_storage,
                    )

            self.assertIn("10333", str(ctx.exception))
            self.assertIn("Nenhum arquivo", str(ctx.exception))
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(exported_paths), 1)
            self.assertFalse(exported_paths[0].exists())

    def test_batch_telegram_queue_limit_and_active_course(self) -> None:
        self.assertEqual(MAX_QUEUED_JOBS, 50)
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.db")
            inbox = DownloadInbox(state=store, ismount=lambda _p: True)
            name, dest = inbox.set_active_course("Curso Python")
            self.assertEqual(name, "Curso Python")
            self.assertEqual(dest, Path("/srv/dados/midia/cursos/Curso Python"))

            urls = "\n".join(f"https://t.me/c/123456/{i}" for i in range(1, 26))
            enq = inbox.enqueue_from_text(urls)
            self.assertIsNotNone(enq)
            assert enq is not None
            reply, markup = enq
            self.assertIn("25 link(s) na fila", reply)
            self.assertIn("https://files.home.gabrielbrina.com.br/cursos/Curso%20Python", reply)
            self.assertIsNone(markup)

            jobs = store.list_download_jobs(limit=5)
            self.assertEqual(len(jobs), 25)
            self.assertEqual(jobs[0]["kind"], "telegram")
            self.assertEqual(jobs[0]["dest"], "/srv/dados/midia/cursos/Curso Python")

            inbox.clear_active_course()
            self.assertIsNone(inbox.get_active_course())

    def test_find_course_archives_single_and_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            course_dir = Path(tmp) / "Python"
            course_dir.mkdir()
            (course_dir / "modulo1.zip").write_bytes(b"zip")
            (course_dir / "modulo2.zip.001").write_bytes(b"part1")
            (course_dir / "modulo2.zip.002").write_bytes(b"part2")
            (course_dir / "modulo3.7z").write_bytes(b"7z")
            (course_dir / "modulo4.7z.001").write_bytes(b"7z1")
            (course_dir / "modulo4.7z.002").write_bytes(b"7z2")
            (course_dir / "modulo5.rar").write_bytes(b"rar")
            (course_dir / ".hidden.zip").write_bytes(b"hid")
            (course_dir / "notes.txt").write_bytes(b"txt")
            (course_dir / "extraido").mkdir()
            (course_dir / "link.zip").symlink_to(course_dir / "modulo1.zip")

            found = [p.name for p in find_course_archives(course_dir)]
            self.assertEqual(
                found,
                [
                    "modulo1.zip",
                    "modulo2.zip.001",
                    "modulo3.7z",
                    "modulo4.7z.001",
                    "modulo5.rar",
                ],
            )

    def test_validate_archive_entry_path_and_parse_slt(self) -> None:
        for safe in ("aula01/video.mp4", "modulo 1/notas.pdf", "readme.txt"):
            self.assertTrue(validate_archive_entry_path(safe), safe)
        for bad in (
            "",
            "../evil.txt",
            "a/../../evil.txt",
            "a\\..\\..\\evil.txt",
            "/etc/passwd",
            "\\windows\\system32\\cmd.exe",
            "C:\\evil.exe",
            "foo\x00bar",
        ):
            self.assertFalse(validate_archive_entry_path(bad), repr(bad))

        sample_slt = (
            "Listing archive: /srv/dados/midia/cursos/Python/curso.zip.001\n\n"
            "--\n"
            "Path = /srv/dados/midia/cursos/Python/curso.zip.001\n"
            "Type = Split\n"
            "Physical Size = 1000\n"
            "----\n"
            "Path = /srv/dados/midia/cursos/Python/curso.zip\n"
            "Size = 2000\n\n"
            "----------\n"
            "Path = aula01/video.mp4\n"
            "Folder = -\n"
            "Size = 1500\n\n"
            "Path = aula01/notas.pdf\n"
            "Folder = -\n"
            "Size = 500\n"
        )
        total, paths = parse_7z_slt_output(sample_slt)
        self.assertEqual(total, 2000)
        self.assertEqual(paths, ["aula01/video.mp4", "aula01/notas.pdf"])

    def test_extract_archive_rejects_traversal_and_low_space(self) -> None:
        class FakeUsage:
            def __init__(self, free: int) -> None:
                self.free = free

        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp)
            course_dir = mount / "midia" / "cursos" / "Python"
            course_dir.mkdir(parents=True)
            archive = course_dir / "curso.zip"
            archive.write_bytes(b"zip")
            fake_7z = mount / "7z"
            fake_7z.write_text("#!/bin/sh\n")

            traversal_slt = (
                "----------\n"
                "Path = ../escape.txt\n"
                "Size = 100\n"
            )
            calls: list[list[str]] = []

            def fake_run_trav(argv: list[str], **_kwargs: object) -> tuple[int, str, str]:
                calls.append(argv)
                return (0, traversal_slt, "")

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run_trav):
                with self.assertRaises(DownloadError) as ctx:
                    extract_archive_7z(
                        archive,
                        course_dir / "extraido",
                        data_mount=mount,
                        sevenz_bin=fake_7z,
                        disk_usage=lambda _p: FakeUsage(100 * 1024**3),
                    )
            self.assertIn("inseguro", str(ctx.exception).lower())
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][:4], [str(fake_7z), "l", "-slt", "--"])

            safe_slt = (
                "----------\n"
                "Path = aula01/video.mp4\n"
                "Size = 5000000000\n"
            )
            calls.clear()

            def fake_run_ok(argv: list[str], **_kwargs: object) -> tuple[int, str, str]:
                calls.append(argv)
                if argv[1] == "l":
                    return (0, safe_slt, "")
                dest_arg = [a for a in argv if a.startswith("-o")][0][2:]
                out_file = Path(dest_arg) / "aula01" / "video.mp4"
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_bytes(b"video")
                return (0, "Everything is Ok\n", "")

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run_ok):
                with self.assertRaises(DownloadError) as ctx_space:
                    extract_course_archives(
                        "Python",
                        data_mount=mount,
                        sevenz_bin=fake_7z,
                        ismount=lambda _p: True,
                        disk_usage=lambda _p: FakeUsage(MIN_FREE_BYTES_AFTER_EXTRACT + 1000),
                    )
            self.assertIn("insuficiente", str(ctx_space.exception).lower())
            self.assertTrue(all(c[1] == "l" for c in calls))

            calls.clear()
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run_ok):
                safe_name, dest, file_count, arch_count = extract_course_archives(
                    "Python",
                    data_mount=mount,
                    sevenz_bin=fake_7z,
                    ismount=lambda _p: True,
                    disk_usage=lambda _p: FakeUsage(MIN_FREE_BYTES_AFTER_EXTRACT + 10 * 1024**3),
                )
            self.assertEqual(safe_name, "Python")
            self.assertEqual(dest, course_dir / "extraido")
            self.assertEqual(file_count, 1)
            self.assertEqual(arch_count, 1)
            self.assertTrue(archive.is_file())
            self.assertEqual(calls[1][:4], [str(fake_7z), "x", "-y", f"-o{dest}"])

    def test_enqueue_unzip_guards_and_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp)
            course_dir = mount / "midia" / "cursos" / "Docker 2026"
            course_dir.mkdir(parents=True)
            (course_dir / "curso.zip.001").write_bytes(b"p1")
            store = StateStore(mount / "state.db")

            inbox_unmounted = DownloadInbox(state=store, data_mount=mount, ismount=lambda _p: False)
            msg, kb = inbox_unmounted.enqueue_unzip("Docker 2026")
            self.assertIn("não está montado", msg)
            self.assertIsNone(kb)

            inbox = DownloadInbox(state=store, data_mount=mount, ismount=lambda _p: True)
            msg_empty, _ = inbox.enqueue_unzip("../invalido")
            self.assertIn("Uso: /deszipar", msg_empty)

            msg_ok, kb_ok = inbox.enqueue_unzip("Docker 2026")
            self.assertIn("Extração na fila", msg_ok)
            self.assertIn("https://files.home.gabrielbrina.com.br/cursos/Docker%202026/extraido/", msg_ok)
            self.assertIsNotNone(kb_ok)
            jobs = store.list_download_jobs(limit=5)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["kind"], "unzip")
            self.assertEqual(jobs[0]["url"], "Docker 2026")
            self.assertEqual(jobs[0]["dest"], str(course_dir / "extraido"))

    def test_floodwait_parse_persist_and_fail_fast(self) -> None:
        self.assertIsNone(parse_floodwait_seconds("connection reset by peer"))
        self.assertEqual(parse_floodwait_seconds("RPC error 420: FLOOD_WAIT_125"), 125)
        self.assertEqual(parse_floodwait_seconds("FloodWait(42)"), 42)
        self.assertEqual(parse_floodwait_seconds("Please retry after 90 seconds"), 90)
        self.assertEqual(parse_floodwait_seconds("FloodWait without number"), FLOODWAIT_DEFAULT_SECONDS)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = [1_766_800_000.0]
            store = StateStore(root / "state.db", clock=lambda: now[0])
            fake_bin = root / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_storage = root / "tdl-session"
            fake_storage.mkdir()
            dest = root / "cursos" / "Test"

            calls = 0

            def fake_flood(*_args: object, **_kwargs: object) -> tuple[int, str, str]:
                nonlocal calls
                calls += 1
                return (1, "", "Error: FLOOD_WAIT_180")

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_flood):
                with self.assertRaises(FloodWaitError) as ctx:
                    download_telegram_via_tdl(
                        "https://t.me/c/123/4",
                        dest,
                        state=store,
                        tdl_bin=fake_bin,
                        storage_path=fake_storage,
                        clock=lambda: now[0],
                    )
            self.assertEqual(ctx.exception.wait_seconds, 180)
            self.assertEqual(calls, 1)
            self.assertEqual(store.mtproto_cooldown_remaining(), 180)

            # Subsequent call must fail-fast WITHOUT invoking subprocess
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_flood):
                with self.assertRaises(FloodWaitError):
                    download_telegram_via_tdl(
                        "https://t.me/c/123/5",
                        dest,
                        state=store,
                        tdl_bin=fake_bin,
                        storage_path=fake_storage,
                        clock=lambda: now[0],
                    )
            self.assertEqual(calls, 1)

    def test_download_telegram_topic_multi_file_requires_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db")
            fake_bin = root / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_storage = root / "tdl-session"
            fake_storage.mkdir()
            dest = root / "cursos" / "Multi"

            def fake_run(argv: list[str], **_kwargs: object) -> tuple[int, str, str]:
                if "dl" in argv and "-u" in argv:
                    return (1, "", "Error: invalid message 10333")
                if "chat" in argv and "export" in argv:
                    out_path = Path(argv[argv.index("-o") + 1])
                    out_path.write_text(
                        json.dumps({"id": 2453023315, "messages": [{"id": 1}, {"id": 2}, {"id": 3}]}),
                        encoding="utf-8",
                    )
                    return (0, "", "")
                if "dl" in argv and "-f" in argv:
                    (dest / "Aula 01.mp4").write_bytes(b"ok")
                    return (0, "", "")
                raise AssertionError(argv)

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                with self.assertRaises(TopicConfirmationRequired) as ctx:
                    download_telegram_via_tdl(
                        "https://t.me/c/2453023315/10333",
                        dest,
                        state=store,
                        tdl_bin=fake_bin,
                        storage_path=fake_storage,
                    )
            self.assertEqual(ctx.exception.file_count, 3)

            # confirm_topic=True proceeds
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                files = download_telegram_via_tdl(
                    "https://t.me/c/2453023315/10333",
                    dest,
                    state=store,
                    confirm_topic=True,
                    tdl_bin=fake_bin,
                    storage_path=fake_storage,
                )
            self.assertEqual([p.name for p in files], ["Aula 01.mp4"])

            # DownloadInbox callback confirm/cancel
            inbox = DownloadInbox(state=store, data_mount=root, ismount=lambda _p: True)
            aid_ok = store.create_pending_action(
                "tg_topic",
                {"url": "https://t.me/c/2453023315/10333", "dest": str(dest), "count": 3},
                ttl_seconds=600,
            )
            toast, edited, markup = inbox.handle_topic_confirm_callback("ok", str(aid_ok))
            self.assertIn("fila", toast.lower())
            self.assertIn("3 arquivos", edited)
            self.assertIsNotNone(markup)
            jobs = store.list_download_jobs(limit=5)
            self.assertEqual(jobs[0]["kind"], "telegram_topic")

            aid_no = store.create_pending_action(
                "tg_topic",
                {"url": "https://t.me/c/2453023315/10334", "dest": str(dest), "count": 5},
                ttl_seconds=600,
            )
            toast_n, edited_n, markup_n = inbox.handle_topic_confirm_callback("no", str(aid_no))
            self.assertIn("cancel", toast_n.lower())
            self.assertIn("cancelado", edited_n.lower())
            self.assertIsNone(markup_n)

    def test_parse_tdl_chat_ls_json_and_catalog_refresh_cooldown(self) -> None:
        sample_json = json.dumps(
            [
                {
                    "id": -1002453023315,
                    "visible_name": "Cursos Tech",
                    "topics": [
                        {"id": 10333, "title": "Python 2026"},
                        {"id": 10400, "title": "Docker Master"},
                    ],
                },
                {
                    "id": 123456,
                    "title": "Sem Tópicos",
                },
            ]
        )
        rows = parse_tdl_chat_ls_json(sample_json)
        self.assertEqual(
            rows,
            [
                ("2453023315", "Cursos Tech", "10333", "Python 2026"),
                ("2453023315", "Cursos Tech", "10400", "Docker Master"),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = [1_766_800_000.0]
            store = StateStore(root / "state.db", clock=lambda: now[0])
            fake_bin = root / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_storage = root / "tdl-session"
            fake_storage.mkdir()
            calls: list[list[str]] = []

            def fake_ls(argv: list[str], **_kwargs: object) -> tuple[int, str, str]:
                calls.append(argv)
                return (0, sample_json, "")

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_ls):
                ok1, msg1 = refresh_telegram_catalog(
                    store, tdl_bin=fake_bin, storage_path=fake_storage, clock=lambda: now[0]
                )
            self.assertTrue(ok1)
            self.assertIn("2 tópico(s)", msg1)
            self.assertEqual(calls[0], build_tdl_chat_ls_argv(fake_bin, storage_path=fake_storage))

            # Second call within 24h blocked by cooldown
            now[0] += 3600.0
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_ls):
                ok2, msg2 = refresh_telegram_catalog(
                    store, tdl_bin=fake_bin, storage_path=fake_storage, clock=lambda: now[0]
                )
            self.assertFalse(ok2)
            self.assertIn("24h", msg2)
            self.assertEqual(len(calls), 1)

            # force=True bypasses 24h cooldown
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_ls):
                ok3, _msg3 = refresh_telegram_catalog(
                    store, tdl_bin=fake_bin, storage_path=fake_storage, force=True, clock=lambda: now[0]
                )
            self.assertTrue(ok3)
            self.assertEqual(len(calls), 2)

    def test_generate_course_checklist_preserves_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp) / "dados"
            space = Path(tmp) / "space"
            course_dir = mount / "midia" / "cursos" / "Python 2026"
            (course_dir / "extraido").mkdir(parents=True)
            (course_dir / "extraido" / "01-intro.mp4").write_bytes(b"v1")
            (course_dir / "extraido" / "02-loops.mp4").write_bytes(b"v2")
            (course_dir / "modulo.zip.001").write_bytes(b"p1")
            space.mkdir()

            self.assertEqual(find_missing_split_parts(course_dir), ["modulo.zip.001 (falta modulo.zip.002)"])

            # Pre-existing checklist with 01-intro.mp4 checked
            cursos_md = space / "Cursos"
            cursos_md.mkdir()
            (cursos_md / "Python 2026.md").write_text(
                "# Python 2026\n\n## Aulas\n- [x] extraido/01-intro.mp4\n- [ ] extraido/02-loops.mp4\n",
                encoding="utf-8",
            )
            # Add a new lesson and re-generate
            (course_dir / "extraido" / "03-funcoes.mp4").write_bytes(b"v3")

            target, done_c, total_c = generate_course_checklist(space, "Python 2026", data_mount=mount)
            self.assertEqual(done_c, 1)
            self.assertEqual(total_c, 4)  # 3 mp4 + 1 zip.001
            text = target.read_text(encoding="utf-8")
            self.assertIn("- [x] extraido/01-intro.mp4", text)
            self.assertIn("- [ ] extraido/02-loops.mp4", text)
            self.assertIn("- [ ] extraido/03-funcoes.mp4", text)
            self.assertIn("Progresso: 1/4 aulas", text)

    def test_upload_guards_symlink_traversal_size_and_tdl_up_argv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mount = Path(tmp) / "dados"
            cursos = mount / "midia" / "cursos" / "Python"
            cursos.mkdir(parents=True)
            ok_file = cursos / "aula_final.mp4"
            ok_file.write_bytes(b"0123456789")

            outside = Path(tmp) / "secret.txt"
            outside.write_bytes(b"secret")
            sym_file = cursos / "evil_link.mp4"
            sym_file.symlink_to(outside)

            # Allowed path passes
            self.assertEqual(validate_upload_path(ok_file, data_mount=mount), ok_file.resolve())

            # Symlink & outside path rejected
            with self.assertRaises(DownloadError):
                validate_upload_path(sym_file, data_mount=mount)
            with self.assertRaises(DownloadError):
                validate_upload_path(outside, data_mount=mount)
            with self.assertRaises(DownloadError):
                validate_upload_path(ok_file, data_mount=mount, max_bytes=5)

            # Search excludes symlinks and flags oversized
            found = search_local_upload_files("mp4", data_mount=mount, max_bytes=MAX_TDL_UPLOAD_BYTES)
            self.assertEqual([m["name"] for m in found], ["aula_final.mp4"])
            self.assertFalse(found[0]["oversized"])

            # Verify exact tdl up argv
            fake_bin = Path(tmp) / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_storage = Path(tmp) / "tdl-session"
            fake_storage.mkdir()
            self.assertEqual(
                build_tdl_up_argv(fake_bin, ok_file, storage_path=fake_storage),
                [
                    str(fake_bin),
                    "--storage",
                    f"type=file,path={fake_storage}",
                    "up",
                    "-p",
                    str(ok_file),
                    "-t",
                    "2",
                    "-l",
                    "1",
                ],
            )

            store = StateStore(Path(tmp) / "state.db")
            captured: list[list[str]] = []

            def fake_up(argv: list[str], **_kwargs: object) -> tuple[int, str, str]:
                captured.append(argv)
                return (0, "ok", "")

            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_up):
                uploaded = upload_telegram_via_tdl(
                    ok_file,
                    data_mount=mount,
                    state=store,
                    tdl_bin=fake_bin,
                    storage_path=fake_storage,
                )
            self.assertEqual(uploaded, ok_file.resolve())
            self.assertEqual(captured[0][3], "up")
            self.assertIn("-t", captured[0])
            self.assertIn("-l", captured[0])

    def test_topic_inventory_classification_and_sort(self) -> None:
        raw_msgs = [
            {"id": 30, "file": "Guia.pdf"},
            {"id": 12, "file": "Parte.zip.002"},
            {"id": 11, "file": "Parte.zip.001"},
            {"id": 5, "file": "Aula 02.MKV"},
            {"id": 2, "file": "Aula 01.mp4"},
            {"id": 15, "file": "Extra.7z.001"},
            {"id": 16, "file": "Backup.rar"},
            {"id": 20, "file": "Bonus.webm"},
            {"id": 25, "file": "Livro.epub"},
        ]
        self.assertEqual(classify_topic_message_file("Aula.m4v"), "videos")
        self.assertEqual(classify_topic_message_file("Aula.avi"), "videos")
        self.assertEqual(classify_topic_message_file("Aula.mov"), "videos")
        self.assertEqual(classify_topic_message_file("mod.zip.999"), "zips")
        self.assertEqual(classify_topic_message_file("mod.7z"), "zips")
        self.assertEqual(classify_topic_message_file("doc.pdf"), "others")

        sorted_msgs = sort_topic_messages(raw_msgs)
        self.assertEqual([m["id"] for m in sorted_msgs], [2, 5, 11, 12, 15, 16, 20, 25, 30])

        inv = build_topic_inventory(raw_msgs, already_done_ids={2, 11})
        self.assertEqual(inv["videos"], 3)
        self.assertEqual(inv["zips"], 4)
        self.assertEqual(inv["others"], 2)
        self.assertEqual(inv["total"], 9)
        self.assertEqual(inv["done_videos"], 1)
        self.assertEqual(inv["done_zips"], 1)
        self.assertEqual(inv["done_total"], 2)
        self.assertEqual(inv["remaining_total"], 7)

        summary = format_topic_inventory(inv)
        self.assertIn("🎬 3 vídeos · 📦 4 zips · 📄 2 outros", summary)
        self.assertIn("Já baixados: 2 arquivo(s)", summary)

    def test_select_topic_batch_incremental_and_modes(self) -> None:
        # 25 videos + 2 split zips + 1 pdf, deliberately unsorted
        msgs = [{"id": 100 + i, "file": f"Aula {i:02d}.mp4"} for i in range(1, 26)]
        msgs.append({"id": 500, "file": "Materiais.zip.001"})
        msgs.append({"id": 501, "file": "Materiais.zip.002"})
        msgs.append({"id": 600, "file": "Cronograma.pdf"})
        msgs.reverse()

        batch1 = select_topic_batch(msgs, mode="videos_zips", limit=10, already_done_ids=set())
        batch1_ids = [m["id"] for m in batch1]
        self.assertEqual(batch1_ids, [101 + i for i in range(10)] + [500, 501, 600])

        done_after_1 = set(batch1_ids)
        batch2 = select_topic_batch(msgs, mode="videos_zips", limit=20, already_done_ids=done_after_1)
        batch2_ids = [m["id"] for m in batch2]
        # Strictly videos 11..20 (skips 1..10, already-downloaded zips, and pdf!)
        self.assertEqual(batch2_ids, [111 + i for i in range(10)])

        # New zip and new epub added later get picked up by zips_only and videos_zips
        msgs_with_new_files = list(msgs) + [
            {"id": 700, "file": "Bonus.zip"},
            {"id": 701, "file": "Apostila.epub"},
        ]
        zips_only = select_topic_batch(
            msgs_with_new_files,
            mode="zips_only",
            already_done_ids=done_after_1,
        )
        self.assertEqual([m["id"] for m in zips_only], [700, 701])

        done_after_2 = done_after_1 | set(batch2_ids) | {700, 701}
        remaining_all = select_topic_batch(msgs_with_new_files, mode="all", already_done_ids=done_after_2)
        self.assertEqual([m["id"] for m in remaining_all], [121, 122, 123, 124, 125])

    def test_download_telegram_topic_filtered_json_and_incremental_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db")
            fake_bin = root / "tdl"
            fake_bin.write_text("#!/bin/sh\nexit 0\n")
            fake_storage = root / "tdl-session"
            fake_storage.mkdir()
            dest = root / "cursos" / "Mandarim"

            exported_msgs = (
                [{"id": 200 + i, "file": f"Aula {i:02d}.mp4"} for i in range(1, 23)]
                + [{"id": 301, "file": "Apostila.zip.001"}, {"id": 302, "file": "Apostila.zip.002"}]
                + [{"id": 400, "file": "Guia.pdf"}]
            )
            exported_msgs.reverse()

            filtered_payloads: list[dict] = []

            def fake_run(argv: list[str], **_kwargs: object) -> tuple[int, str, str]:
                if "dl" in argv and "-u" in argv:
                    return (1, "", "Error: invalid message 10333")
                if "chat" in argv and "export" in argv:
                    out_path = Path(argv[argv.index("-o") + 1])
                    out_path.write_text(
                        json.dumps({"id": 2453023315, "messages": exported_msgs}),
                        encoding="utf-8",
                    )
                    return (0, "", "")
                if "dl" in argv and "-f" in argv:
                    f_path = Path(argv[argv.index("-f") + 1])
                    data = json.loads(f_path.read_text(encoding="utf-8"))
                    filtered_payloads.append(data)
                    self.assertIn("--continue", argv)
                    self.assertIn("--skip-same", argv)
                    (dest / f"batch_{len(filtered_payloads)}.mp4").write_bytes(b"ok")
                    return (0, "", "")
                raise AssertionError(argv)

            # 1) Probe with requested_limit=10 raises TopicConfirmationRequired with inventory
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                with self.assertRaises(TopicConfirmationRequired) as ctx:
                    download_telegram_via_tdl(
                        "https://t.me/c/2453023315/10333",
                        dest,
                        state=store,
                        requested_limit=10,
                        tdl_bin=fake_bin,
                        storage_path=fake_storage,
                    )
            self.assertEqual(ctx.exception.inventory["videos"], 22)
            self.assertEqual(ctx.exception.inventory["zips"], 2)
            self.assertEqual(ctx.exception.inventory["others"], 1)
            self.assertEqual(ctx.exception.requested_limit, 10)
            self.assertEqual(ctx.exception.selected_count, 13)

            # 2) Execute batch 1: videos 1..10 + 2 zips + 1 pdf
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                download_telegram_via_tdl(
                    "https://t.me/c/2453023315/10333",
                    dest,
                    state=store,
                    confirm_topic=True,
                    batch_mode="videos_zips",
                    batch_limit=10,
                    tdl_bin=fake_bin,
                    storage_path=fake_storage,
                )
            self.assertEqual(len(filtered_payloads), 1)
            self.assertEqual(
                [m["id"] for m in filtered_payloads[0]["messages"]],
                [201 + i for i in range(10)] + [301, 302, 400],
            )
            self.assertEqual(
                store.get_topic_downloaded_ids("2453023315", "10333"),
                set([201 + i for i in range(10)] + [301, 302, 400]),
            )

            # 3) Re-run limit=10 -> 0 remaining, tdl dl -f NOT called
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                empty = download_telegram_via_tdl(
                    "https://t.me/c/2453023315/10333",
                    dest,
                    state=store,
                    confirm_topic=True,
                    batch_mode="videos_zips",
                    batch_limit=10,
                    tdl_bin=fake_bin,
                    storage_path=fake_storage,
                )
            self.assertEqual(empty, [])
            self.assertEqual(len(filtered_payloads), 1)

            # 4) Execute batch 2: limit=20 -> STRICTLY videos 11..20 (skips 1..10 and zips)
            with mock.patch("downloads._run_cancellable_subprocess", side_effect=fake_run):
                download_telegram_via_tdl(
                    "https://t.me/c/2453023315/10333",
                    dest,
                    state=store,
                    confirm_topic=True,
                    batch_mode="videos_zips",
                    batch_limit=20,
                    tdl_bin=fake_bin,
                    storage_path=fake_storage,
                )
            self.assertEqual(len(filtered_payloads), 2)
            self.assertEqual(
                [m["id"] for m in filtered_payloads[1]["messages"]],
                [211 + i for i in range(10)],
            )

    def test_parse_course_command_with_limit_and_callbacks(self) -> None:
        name, links, lim = parse_course_command_with_limit(
            "IrmaosMandarim https://t.me/c/2453023315/10333 10"
        )
        self.assertEqual(name, "IrmaosMandarim")
        self.assertEqual(links, "https://t.me/c/2453023315/10333")
        self.assertEqual(lim, 10)

        name2, links2, lim2 = parse_course_command_with_limit(
            "https://t.me/c/2453023315/10333 20"
        )
        self.assertIsNone(name2)
        self.assertEqual(links2, "https://t.me/c/2453023315/10333")
        self.assertEqual(lim2, 20)

        name3, links3, lim3 = parse_course_command_with_limit(
            "IrmaosMandarim https://t.me/c/2453023315/10333"
        )
        self.assertEqual(name3, "IrmaosMandarim")
        self.assertEqual(links3, "https://t.me/c/2453023315/10333")
        self.assertIsNone(lim3)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db")
            inbox = DownloadInbox(state=store, data_mount=root, ismount=lambda _p: True)

            for action, expected_mode, expected_lim in [
                ("v10", "videos_zips", 10),
                ("v20", "videos_zips", 20),
                ("zips", "zips_only", None),
                ("all", "all", None),
            ]:
                aid = store.create_pending_action(
                    "tg_topic",
                    {"url": "https://t.me/c/2453023315/10333", "dest": str(root / "c"), "count": 25},
                    ttl_seconds=600,
                )
                toast, _edited, markup = inbox.handle_topic_confirm_callback(action, str(aid))
                self.assertIn("fila", toast.lower())
                self.assertIsNotNone(markup)
                jobs = store.list_download_jobs(limit=10)
                latest = max(jobs, key=lambda j: int(j["id"]))  # type: ignore[arg-type]
                self.assertEqual(
                    decode_topic_job_target(str(latest["url"])),
                    ("https://t.me/c/2453023315/10333", expected_mode, expected_lim),
                )

            encoded = encode_topic_job_target("https://t.me/c/1/2", mode="videos_zips", limit=15)
            self.assertEqual(decode_topic_job_target(encoded), ("https://t.me/c/1/2", "videos_zips", 15))
            self.assertEqual(decode_topic_job_target("https://t.me/c/1/2"), ("https://t.me/c/1/2", "all", None))

    def test_retry_job_lifecycle_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now_box = [1000.0]
            store = StateStore(root / "state.db", clock=lambda: now_box[0])
            inbox = DownloadInbox(
                state=store,
                data_mount=root,
                ismount=lambda _p: True,
                max_queued=2,
            )

            # Missing job
            msg_missing, kb_missing = inbox.retry_job(999, 123456789)
            self.assertIn("não encontrado", msg_missing)
            self.assertIsNone(kb_missing)

            # Queued job rejected
            qid = store.enqueue_download_job("gofile", "https://gofile.io/d/AbC123", str(root / "filmes"))
            assert qid is not None
            msg_q, kb_q = inbox.retry_job(qid, 123456789)
            self.assertIn("ativo", msg_q)
            self.assertEqual(kb_q["inline_keyboard"][0][0]["callback_data"], f"dl:cancel:{qid}")

            # Running job rejected
            claimed = store.claim_next_download_job()
            assert claimed is not None
            msg_r, _kb_r = inbox.retry_job(qid, 123456789)
            self.assertIn("ativo", msg_r)

            # Done job rejected
            store.update_download_job(qid, status="done", result="ok")
            msg_d, kb_d = inbox.retry_job(qid, 123456789)
            self.assertIn("concluído", msg_d)
            self.assertIsNone(kb_d)

            # Failed job retried with exact same (kind, url, dest)
            fid = store.enqueue_download_job("gdrive", "https://drive.google.com/file/d/abc/view", str(root / "series"))
            assert fid is not None
            store.update_download_job(fid, status="failed", result="boom")
            msg_f, kb_f = inbox.retry_job(fid, 123456789)
            self.assertIn(f"#{fid}", msg_f)
            self.assertIsNotNone(kb_f)
            cb = kb_f["inline_keyboard"][0][0]["callback_data"]
            self.assertTrue(cb.startswith("dl:cancel:"))
            new_id = int(cb.split(":")[-1])
            self.assertNotEqual(new_id, fid)
            self.assertIn(f"#{new_id}", msg_f)
            new_job = store.get_download_job(new_id)
            assert new_job is not None
            self.assertEqual(new_job["kind"], "gdrive")
            self.assertEqual(new_job["url"], "https://drive.google.com/file/d/abc/view")
            self.assertEqual(new_job["dest"], str(root / "series"))
            self.assertEqual(new_job["status"], "queued")

            # Cancelled job can also be retried
            cid = store.enqueue_download_job("x", "https://x.com/user/status/1", str(root / "x"))
            assert cid is not None
            store.update_download_job(cid, status="cancelled", result="cancelado")
            msg_c, kb_c = inbox.retry_job(cid, 123456789)
            self.assertIsNotNone(kb_c)
            new_cid = int(kb_c["inline_keyboard"][0][0]["callback_data"].split(":")[-1])
            self.assertIn(f"#{new_cid}", msg_c)
            self.assertEqual(store.get_download_job(new_cid)["status"], "queued")

            # max_queued respected (2 queued jobs already: new_id and new_cid)
            fid2 = store.enqueue_download_job("gofile", "https://gofile.io/d/Full1", str(root / "filmes"), max_queued=10)
            assert fid2 is not None
            store.update_download_job(fid2, status="failed", result="timeout")
            msg_full, kb_full = inbox.retry_job(fid2, 123456789)
            self.assertIn("Fila cheia", msg_full)
            self.assertEqual(kb_full["inline_keyboard"][0][0]["callback_data"], f"retry:{fid2}")

            # FloodWait cooldown respected for MTProto kinds
            store.update_download_job(new_id, status="done", result="ok")
            store.update_download_job(new_cid, status="done", result="ok")
            tg_id = store.enqueue_download_job("telegram", "https://t.me/c/123456/789", str(root / "cursos"))
            assert tg_id is not None
            store.update_download_job(tg_id, status="failed", result="FloodWait 300s")
            store.set_mtproto_cooldown_until(now_box[0] + 300)
            msg_fw, kb_fw = inbox.retry_job(tg_id, 123456789)
            self.assertIn("FloodWait", msg_fw)
            self.assertEqual(kb_fw["inline_keyboard"][0][0]["callback_data"], f"retry:{tg_id}")

    def test_execute_job_attaches_retry_button_on_failure_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = StateStore(root / "state.db")
            reports: list[tuple[str, dict | None]] = []
            inbox = DownloadInbox(
                state=store,
                data_mount=root,
                ismount=lambda _p: True,
                notify=lambda text, markup: (reports.append((text, markup)) or 1),
            )

            # Failure via DownloadError
            fid = store.enqueue_download_job("gofile", "https://gofile.io/d/Fail1", str(root / "filmes"))
            assert fid is not None
            job = store.claim_next_download_job()
            assert job is not None
            with mock.patch("downloads.download_gofile", side_effect=DownloadError("HTTP 500")):
                inbox._execute_job(job)
            self.assertEqual(store.get_download_job(fid)["status"], "failed")
            self.assertTrue(reports)
            fail_text, fail_kb = reports[-1]
            self.assertIn("Falha", fail_text)
            self.assertEqual(fail_kb, {"inline_keyboard": [[{"text": f"🔁 Repetir #{fid}", "callback_data": f"retry:{fid}"}]]})

            # Cancellation via DownloadError("Download cancelado.")
            cid = store.enqueue_download_job("gofile", "https://gofile.io/d/Canc1", str(root / "filmes"))
            assert cid is not None
            cjob = store.claim_next_download_job()
            assert cjob is not None
            with mock.patch("downloads.download_gofile", side_effect=DownloadError("Download cancelado.")):
                inbox._execute_job(cjob)
            self.assertEqual(store.get_download_job(cid)["status"], "cancelled")
            canc_text, canc_kb = reports[-1]
            self.assertIn("cancelado", canc_text)
            self.assertEqual(canc_kb, {"inline_keyboard": [[{"text": f"🔁 Repetir #{cid}", "callback_data": f"retry:{cid}"}]]})


if __name__ == "__main__":
    unittest.main()
