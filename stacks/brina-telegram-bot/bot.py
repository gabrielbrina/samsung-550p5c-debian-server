#!/usr/bin/env python3
"""Brina private Telegram bot daemon (pure Python stdlib, fail-closed polling)."""

from __future__ import annotations

import logging
import signal
import sys
import time

from commands import CommandHandler
from config import Config, ConfigError
from downloads import DownloadInbox
from opencode_go import OpenCodeGoClient
from state import StateStore
from telegram_api import TelegramAPIError, TelegramClient, authorize_update

_RUNNING = True


def _handle_signal(signum: int, _frame: object) -> None:
    global _RUNNING
    _RUNNING = False
    logging.info("Received signal %s; shutting down gracefully.", signum)


def run_bot(config: Config) -> int:
    state = StateStore(config.state_db_path, retention_days=config.state_retention_days)
    state.prune_old_records()

    telegram = TelegramClient(config.telegram_token, timeout=config.http_timeout_seconds)
    # Fail closed if an active webhook exists on the bot token.
    telegram.assert_no_webhook()

    opencode = OpenCodeGoClient(config, state) if config.opencode_enabled else None
    handler = CommandHandler(config, opencode)
    inbox = DownloadInbox()

    offset = state.get_update_offset()
    backoff = 2
    last_prune = time.time()

    logging.info(
        "Brina Telegram bot started (opencode_enabled=%s, health_path=%s).",
        config.opencode_enabled,
        config.health_status_path,
    )

    while _RUNNING:
        now = time.time()
        if now - last_prune >= 86400:
            state.prune_old_records()
            last_prune = now

        try:
            updates = telegram.get_updates(
                offset=offset,
                timeout=config.telegram_poll_timeout_seconds,
            )
            backoff = 2
        except TelegramAPIError as exc:
            logging.warning("Polling error: %s", exc)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
            continue

        for update in updates:
            uid = update.get("update_id") if isinstance(update, dict) else None
            if type(uid) is int and uid >= offset:
                offset = uid + 1
                state.set_update_offset(offset)

            msg = authorize_update(update, config.allowed_chat_id)
            if msg is None:
                # Silent drop on unauthorized/disallowed traffic.
                continue

            try:
                def _notify(text: str, chat_id: int = msg.chat_id) -> None:
                    try:
                        telegram.send_message(chat_id, text)
                    except TelegramAPIError as exc:
                        logging.warning("Failed to send download notification: %s", exc)

                def _send_video(video_path, caption: str, chat_id: int = msg.chat_id) -> None:
                    telegram.send_video(chat_id, video_path, caption)

                download_reply = inbox.try_enqueue(msg.text, _notify, send_video=_send_video)
                reply = download_reply if download_reply is not None else handler.handle(msg.text)
                telegram.send_message(msg.chat_id, reply)
            except TelegramAPIError as exc:
                logging.warning("Failed to send reply: %s", exc)
            except Exception as exc:
                logging.error("Command handling error: %s", type(exc).__name__)
                try:
                    telegram.send_message(msg.chat_id, "Erro interno ao processar comando.")
                except TelegramAPIError:
                    pass

    return 0


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        config = Config.from_env(
            require_telegram_token=True,
            require_opencode_key_when_enabled=True,
        )
    except ConfigError as exc:
        logging.error("Configuration error: %s", exc)
        return 3

    try:
        return run_bot(config)
    except TelegramAPIError as exc:
        logging.error("Startup Telegram error: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
