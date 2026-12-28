#!/usr/bin/env python3
"""Safely list and optionally remove Telegram 'Contact joined Telegram' chats.

100% standalone client script — does NOT touch brina-telegram-bot or tdl.
Default mode is --dry-run (read-only). Nothing is deleted unless --delete is passed.

Strict safety guarantee:
- Only inspects 1-on-1 private User dialogs (never groups, channels, bots, or Saved Messages).
- Only matches a dialog whose ENTIRE message history is a single MessageService
  with action MessageActionContactSignUp ("<Contact> joined Telegram").
- Deletes only on your side (revoke=False) and never blocks the contact.

Usage:
    # Preview (safe, read-only):
    uv run --with telethon python3 scripts/cleanup-telegram-joined.py

    # Delete after reviewing the dry-run list:
    uv run --with telethon python3 scripts/cleanup-telegram-joined.py --delete
"""

from __future__ import annotations

import argparse
import asyncio
from getpass import getpass
import os
from pathlib import Path
import sys

DEFAULT_SESSION_DIR = Path.home() / ".local" / "state" / "brina-tg-cleanup"


def _load_telethon():
    try:
        from telethon import TelegramClient
        from telethon.errors import FloodWaitError
        from telethon.tl.types import MessageActionContactSignUp, MessageService, User
    except ImportError:
        print(
            "Telethon não está instalado neste Python.\n"
            "Rode sem instalar globalmente com:\n"
            "  uv run --with telethon python3 scripts/cleanup-telegram-joined.py\n"
            "ou:\n"
            "  python3 -m venv /tmp/tg-clean && /tmp/tg-clean/bin/pip install telethon\n"
            "  /tmp/tg-clean/bin/python3 scripts/cleanup-telegram-joined.py",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return TelegramClient, FloodWaitError, MessageActionContactSignUp, MessageService, User


def _get_credentials() -> tuple[int, str]:
    raw_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    if not raw_id:
        raw_id = input("TG_API_ID (de https://my.telegram.org): ").strip()
    if not api_hash:
        api_hash = getpass("TG_API_HASH (oculto): ").strip()
    if not raw_id.isdigit() or not api_hash:
        print("Erro: TG_API_ID deve ser numérico e TG_API_HASH não pode ser vazio.", file=sys.stderr)
        raise SystemExit(1)
    return int(raw_id), api_hash


def _display_name(entity: object) -> str:
    first = getattr(entity, "first_name", "") or ""
    last = getattr(entity, "last_name", "") or ""
    full = f"{first} {last}".strip() or "(sem nome)"
    username = getattr(entity, "username", None)
    return f"{full} (@{username})" if username else full


async def _run(args: argparse.Namespace) -> int:
    TelegramClient, FloodWaitError, MessageActionContactSignUp, MessageService, User = _load_telethon()
    api_id, api_hash = _get_credentials()

    session_dir = Path(args.session_dir).expanduser()
    session_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        session_dir.chmod(0o700)
    except OSError:
        pass
    session_path = session_dir / "joined_cleanup"

    async with TelegramClient(str(session_path), api_id, api_hash) as client:
        session_file = session_path.with_suffix(".session")
        if session_file.exists():
            try:
                session_file.chmod(0o600)
            except OSError:
                pass

        matches = []
        scanned = 0
        print("Varrendo diálogos privados 1-a-1 (somente leitura)...")
        async for dialog in client.iter_dialogs():
            if not dialog.is_user or dialog.is_group or dialog.is_channel:
                continue
            entity = dialog.entity
            if not isinstance(entity, User):
                continue
            if getattr(entity, "is_self", False) or getattr(entity, "bot", False):
                continue

            scanned += 1
            msgs = await client.get_messages(entity, limit=2)
            if len(msgs) != 1:
                continue
            only = msgs[0]
            if isinstance(only, MessageService) and isinstance(only.action, MessageActionContactSignUp):
                date_str = only.date.strftime("%Y-%m-%d") if getattr(only, "date", None) else "????-??-??"
                matches.append((entity, _display_name(entity), date_str))

        print(f"\nDiálogos privados verificados: {scanned}")
        print(f"Chats SOMENTE com 'entrou no Telegram': {len(matches)}\n")

        if not matches:
            print("Nenhum chat vazio de 'entrou no Telegram' encontrado. Tudo limpo!")
            return 0

        for idx, (_entity, name, date_str) in enumerate(matches, start=1):
            print(f"  {idx:3d}. [{date_str}] {name}")

        if not args.delete:
            print(
                "\nModo --dry-run (nada foi apagado).\n"
                "Se a lista acima estiver correta, rode novamente com --delete para limpar."
            )
            return 0

        if not args.yes:
            confirm = input(f"\nApagar esses {len(matches)} chat(s) apenas do seu lado? Digite APAGAR: ").strip()
            if confirm != "APAGAR":
                print("Cancelado. Nenhum chat foi apagado.")
                return 0

        deleted = 0
        for entity, name, _date_str in matches:
            while True:
                try:
                    await client.delete_dialog(entity, revoke=False)
                    deleted += 1
                    print(f"  [ok] ({deleted}/{len(matches)}) {name}")
                    await asyncio.sleep(args.delay)
                    break
                except FloodWaitError as exc:
                    wait_s = int(exc.seconds) + 1
                    print(f"  [wait] FloodWait do Telegram: aguardando {wait_s}s...")
                    await asyncio.sleep(wait_s)

        print(f"\nConcluído! {deleted}/{len(matches)} chats removidos.")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Lista (dry-run) e opcionalmente limpa chats 'entrou no Telegram' sem tocar em conversas reais."
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Apaga os chats listados (por padrão roda apenas em --dry-run).",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Pula a confirmação interativa ao usar --delete.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.35,
        help="Pausa em segundos entre deleções (padrão: 0.35s).",
    )
    parser.add_argument(
        "--session-dir",
        default=str(DEFAULT_SESSION_DIR),
        help=f"Diretório isolado da sessão Telethon (padrão: {DEFAULT_SESSION_DIR}).",
    )
    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
