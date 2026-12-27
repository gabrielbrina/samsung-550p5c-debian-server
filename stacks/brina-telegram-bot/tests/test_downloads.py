"""Unit tests for downloads.py (Gofile & Google Drive detection and safety)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from downloads import (
    DownloadInbox,
    X_VIDEO_FORMAT,
    YT_VIDEO_FORMAT,
    build_copyparty_url,
    build_gdown_argv,
    build_yt_ytdlp_argv,
    build_ytdlp_argv,
    extract_gdrive_urls,
    extract_gofile_ids,
    extract_x_urls,
    extract_yt_urls,
    is_geo_block_error,
    is_gofile_download_url,
    parse_download_requests,
    resolve_destination,
    sanitize_filename,
    validate_gdrive_url,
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
        self.assertIsNone(build_copyparty_url(Path("/etc/passwd")))
        self.assertIsNone(build_copyparty_url(Path("/srv/dados/outro/secret.txt")))


if __name__ == "__main__":
    unittest.main()
