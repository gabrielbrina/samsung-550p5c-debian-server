#!/usr/bin/env python3
"""Inspect active Jellyfin /Sessions to verify Direct Play vs Video Transcoding.

Reads JELLYFIN_API_KEY from environment or /etc/default/brina-telegram-bot (never prints keys).

Usage:
    python3 check-playback.py
    JELLYFIN_URL=http://127.0.0.1:8096 python3 check-playback.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

DEFAULT_ENV_FILE = Path("/etc/default/brina-telegram-bot")


def _load_api_key() -> str:
    key = os.environ.get("JELLYFIN_API_KEY", "").strip()
    if key:
        return key
    if DEFAULT_ENV_FILE.is_file():
        try:
            for line in DEFAULT_ENV_FILE.read_text(encoding="utf-8").splitlines():
                if line.startswith("JELLYFIN_API_KEY="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        return val
        except OSError:
            pass
    return ""


def main() -> int:
    base = os.environ.get("JELLYFIN_URL", "http://127.0.0.1:8096").rstrip("/")
    api_key = _load_api_key()
    if not api_key:
        print(
            "Erro: JELLYFIN_API_KEY não definida no ambiente nem em /etc/default/brina-telegram-bot.",
            file=sys.stderr,
        )
        return 2

    req = urllib.request.Request(
        f"{base}/Sessions",
        headers={"X-Emby-Token": api_key, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            sessions = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as exc:
        print(f"Erro ao consultar Jellyfin ({base}/Sessions): {type(exc).__name__}", file=sys.stderr)
        return 1

    playing = [s for s in sessions if isinstance(s, dict) and s.get("NowPlayingItem")]
    if not playing:
        print("Nenhuma reprodução ativa no Jellyfin agora.")
        return 0

    exit_code = 0
    for s in playing:
        user = s.get("UserName", "?")
        device = s.get("DeviceName", "?")
        client = s.get("Client", "?")
        item = s.get("NowPlayingItem", {})
        title = item.get("Name", "?")
        play_state = s.get("PlayState", {})
        method = play_state.get("PlayMethod", "?")
        tc = s.get("TranscodingInfo") or {}
        vid_direct = tc.get("IsVideoDirect", method != "Transcode")
        aud_direct = tc.get("IsAudioDirect", method == "DirectPlay")
        reasons = tc.get("TranscodeReasons") or []
        br = tc.get("Bitrate") or 0
        br_str = f"{br / 1_000_000:.1f} Mbps" if br else "n/a"

        if method == "Transcode" and not vid_direct:
            badge = "🔴 TRANSCODE DE VÍDEO"
            exit_code = 3
        elif method == "DirectStream" or not aud_direct:
            badge = "🟡 DIRECT STREAM (áudio)"
        else:
            badge = "🟢 DIRECT PLAY / REMUX"

        print(f"{badge} | {user} @ {device} ({client})")
        print(f"  Título : {title}")
        print(f"  Método : {method} | Vídeo direto: {vid_direct} | Áudio direto: {aud_direct} | Bitrate: {br_str}")
        if reasons:
            print(f"  Motivos: {', '.join(str(r) for r in reasons)}")

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
