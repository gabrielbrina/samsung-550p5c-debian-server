#!/usr/bin/env python3
"""Read-only ffprobe media inventory for Fire TV Stick 4K (AFTKM) Direct Play readiness.

Never modifies any media file. Classifies each video file into:
- COMPATIVEL: H.264 / HEVC Main10 (<=35 Mbps) / AV1 / VP9 + AAC/EAC3/AC3 + SRT (or no complex subs)
- CONDICIONAL: High-bitrate HEVC (>35 Mbps), DTS/TrueHD-only audio, or ASS/PGS subs without external SRT
- PROBLEMATICO: Dolby Vision Profile 7, VC-1/MPEG-2/legacy codecs, or unreadable streams

Usage:
    python3 audit-media.py /srv/dados/midia/filmes
    python3 audit-media.py /srv/dados/midia/filmes --limit 25 --json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

VIDEO_EXTS = frozenset({".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".ts"})
GOOD_VIDEO_CODECS = frozenset({"h264", "hevc", "av1", "vp9"})
GOOD_AUDIO_CODECS = frozenset({"aac", "ac3", "eac3", "opus", "mp3", "flac"})
CONDITIONAL_AUDIO_CODECS = frozenset({"dts", "truehd"})
HEVC_WARN_MBPS = 35.0


def _probe(path: Path) -> dict | None:
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        return json.loads(out.decode("utf-8", errors="replace"))
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return None


def _has_external_srt(path: Path) -> bool:
    stem = path.stem
    parent = path.parent
    try:
        for entry in parent.iterdir():
            if entry.is_file() and entry.suffix.lower() == ".srt" and entry.name.startswith(stem):
                return True
    except OSError:
        pass
    return False


def classify_file(path: Path) -> dict:
    info = _probe(path)
    if not info:
        return {
            "path": str(path),
            "status": "PROBLEMATICO",
            "reasons": ["ffprobe falhou ao ler o arquivo"],
        }

    streams = info.get("streams", [])
    fmt = info.get("format", {})
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    reasons: list[str] = []
    status = "COMPATIVEL"

    if not video:
        return {"path": str(path), "status": "PROBLEMATICO", "reasons": ["Sem trilha de vídeo"]}

    v0 = video[0]
    vcodec = str(v0.get("codec_name", "")).lower()
    raw_br = fmt.get("bit_rate") or v0.get("bit_rate") or 0
    try:
        mbps = round(int(raw_br) / 1_000_000, 1)
    except (ValueError, TypeError):
        mbps = 0.0

    side_data = json.dumps(v0.get("side_data_list", [])).lower()
    if "dv_profile" in side_data and '"dv_profile": 7' in side_data:
        status = "PROBLEMATICO"
        reasons.append("Dolby Vision Profile 7")

    if vcodec not in GOOD_VIDEO_CODECS:
        status = "PROBLEMATICO"
        reasons.append(f"Codec de vídeo não ideal ({vcodec or 'desconhecido'})")
    elif vcodec == "hevc" and mbps > HEVC_WARN_MBPS:
        if status == "COMPATIVEL":
            status = "CONDICIONAL"
        reasons.append(f"HEVC alto bitrate ({mbps} Mbps > {HEVC_WARN_MBPS} Mbps)")

    acodecs = {str(a.get("codec_name", "")).lower() for a in audio}
    if acodecs and not (acodecs & GOOD_AUDIO_CODECS):
        if acodecs & CONDITIONAL_AUDIO_CODECS:
            if status == "COMPATIVEL":
                status = "CONDICIONAL"
            reasons.append(f"Apenas áudio {'/'.join(sorted(acodecs))} (sem fallback AAC/EAC3)")
        else:
            if status == "COMPATIVEL":
                status = "CONDICIONAL"
            reasons.append(f"Áudio incomum ({'/'.join(sorted(acodecs))})")

    scodecs = {str(s.get("codec_name", "")).lower() for s in subs}
    ext_srt = _has_external_srt(path)
    if (scodecs & {"hdmv_pgs_subtitle", "ass", "ssa"}) and not ext_srt and "subrip" not in scodecs:
        if status == "COMPATIVEL":
            status = "CONDICIONAL"
        reasons.append(f"Legenda {'/'.join(sorted(scodecs))} sem fallback SRT")

    return {
        "path": str(path),
        "status": status,
        "video": vcodec,
        "mbps": mbps,
        "audio": sorted(acodecs),
        "subs": sorted(scodecs),
        "external_srt": ext_srt,
        "reasons": reasons,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Auditoria ffprobe (somente leitura) para Fire Stick 4K.")
    parser.add_argument("directory", help="Diretório de mídia (ex.: /srv/dados/midia/filmes)")
    parser.add_argument("--limit", type=int, default=0, help="Limita quantidade de arquivos (0 = todos)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Saída em JSON")
    args = parser.parse_args()

    if not shutil.which("ffprobe"):
        print("Erro: 'ffprobe' não encontrado no PATH.", file=sys.stderr)
        return 2

    root = Path(args.directory)
    if not root.is_dir():
        print(f"Erro: diretório inválido: {root}", file=sys.stderr)
        return 1

    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTS)
    if args.limit > 0:
        files = files[: args.limit]

    results = [classify_file(f) for f in files]
    if args.as_json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    counts = {"COMPATIVEL": 0, "CONDICIONAL": 0, "PROBLEMATICO": 0}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        if r["status"] != "COMPATIVEL":
            tag = "🟡" if r["status"] == "CONDICIONAL" else "🔴"
            print(f"{tag} [{r['status']}] {Path(r['path']).name} — {'; '.join(r['reasons'])}")

    print(
        f"\nResumo ({len(results)} arquivos): "
        f"🟢 {counts['COMPATIVEL']} compatíveis | "
        f"🟡 {counts['CONDICIONAL']} condicionais | "
        f"🔴 {counts['PROBLEMATICO']} problemáticos"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
