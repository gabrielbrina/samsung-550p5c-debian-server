#!/usr/bin/env python3
"""Deliver one laptop's sealed mail from an OpenSSH forced command."""

import argparse
import json
import math
import os
import sqlite3
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from city_mail import DEFAULT_DB_PATH, MAX_TEXT, VALID_TARGETS, CityMailMessage, CityMailStore

Sender = Callable[[CityMailMessage], None]


def parse_ssh_command(command: str) -> str:
    for target in VALID_TARGETS:
        if command in (target, f"deliver {target}"):
            return target
    raise ValueError("Comando SSH inválido")


def _token() -> str:
    explicit = os.getenv("TELEGRAM_TOKEN_FILE", "").strip()
    directory = os.getenv("CREDENTIALS_DIRECTORY", "").strip()
    if explicit:
        token = Path(explicit).read_text(encoding="utf-8")
    elif directory and (Path(directory) / "telegram_token").is_file():
        token = (Path(directory) / "telegram_token").read_text(encoding="utf-8")
    else:
        token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    token = token.strip()
    if not token or any(ch.isspace() for ch in token):
        raise ValueError("Token inválido")
    return token


def _telegram_sender(timeout: float) -> Sender:
    raw_id = os.getenv("ALLOWED_TELEGRAM_CHAT_ID", "").strip()
    if not raw_id.isascii() or not raw_id.isdecimal() or int(raw_id) <= 0:
        raise ValueError("Chat inválido")
    chat_id = int(raw_id)
    token = _token()

    def send(message: CityMailMessage) -> None:
        date = datetime.fromtimestamp(message.created_at, timezone.utc)
        header = f"Correio de outra cidade · {message.target}"
        if message.sender_host:
            header += f" · de {message.sender_host}"
        header += f" · {date:%d/%m/%Y %H:%M} UTC"
        body = f"{header}\n\n{message.text}" if message.text else header
        payload: dict[str, int | str | None] = {"chat_id": chat_id}
        if message.kind == "voice":
            method = "sendVoice"
            payload["voice"] = message.file_id
            # Preserve the complete caption if Telegram has no room for a header.
            payload["caption"] = body if len(body) <= MAX_TEXT else message.text
        else:
            method = "sendMessage"
            payload["text"] = body

        request = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if json.load(response).get("ok") is not True:
                raise RuntimeError("Telegram recusou a mensagem")

    return send


def main(argv: Sequence[str] | None = None, *, sender: Sender | None = None) -> int:
    """An injected sender returns normally on success and raises on failure."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--target", choices=sorted(VALID_TARGETS))
    parser.add_argument("--db", type=Path, default=os.getenv("CITY_MAIL_DB_PATH", DEFAULT_DB_PATH))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--timeout", type=float, default=os.getenv("HTTP_TIMEOUT_SECONDS", "15"))
    args = parser.parse_args(argv)
    target = args.target
    if "SSH_ORIGINAL_COMMAND" in os.environ or "SSH_CONNECTION" in os.environ:
        try:
            requested = parse_ssh_command(os.getenv("SSH_ORIGINAL_COMMAND", ""))
        except ValueError:
            print("Comando SSH inválido.", file=sys.stderr)
            return 2
        if target is not None and requested != target:
            print("Destino não autorizado para esta chave.", file=sys.stderr)
            return 2
        target = requested
    if not target or not math.isfinite(args.timeout) or args.timeout <= 0:
        print("Informe o destino e um timeout positivo.", file=sys.stderr)
        return 2

    if not args.dry_run:
        try:
            configured = _telegram_sender(args.timeout)
        except (OSError, ValueError):
            print("Verifique ALLOWED_TELEGRAM_CHAT_ID e a credencial do Telegram.", file=sys.stderr)
            return 2
        if sender is None:
            sender = configured

    delivered = failed = 0
    try:
        with CityMailStore(args.db) as store, store.claim_pending(target) as pending:
            if not args.dry_run:
                assert sender is not None
                for message in pending:
                    try:
                        sender(message)
                    except Exception:
                        # HTTP errors and sender exceptions may contain the entire bot URL.
                        print(f"Falha na entrega da mensagem {message.id}.", file=sys.stderr)
                        failed += 1
                        continue
                    if store.mark_delivered(message.id):
                        delivered += 1
    except (OSError, sqlite3.Error):
        print("Falha ao acessar a fila do correio.", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"target": target, "dry_run": args.dry_run, "pending": len(pending),
                          "delivered": delivered, "failed": failed}))
    elif args.dry_run:
        print(f"{target} · {len(pending)} pendente(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
