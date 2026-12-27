#!/usr/bin/env python3
"""Daily/Sunday BRINA digest sender (stdlib only, invoked by brina-daily-digest.timer)."""

from __future__ import annotations

import logging
import sys

from commands import CommandHandler
from config import Config, ConfigError
from state import StateStore
from telegram_api import TelegramAPIError, TelegramClient


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    try:
        config = Config.from_env(
            require_telegram_token=True,
            require_opencode_key_when_enabled=False,
        )
    except ConfigError as exc:
        logging.error("Configuration error: %s", exc)
        return 3

    state: StateStore | None = None
    try:
        if config.state_db_path.is_file():
            state = StateStore(config.state_db_path, retention_days=config.state_retention_days)
    except Exception:
        state = None

    handler = CommandHandler(config, opencode=None, state=state)
    text, markup = handler.cmd_hoje()

    telegram = TelegramClient(config.telegram_token, timeout=config.http_timeout_seconds)
    try:
        telegram.send_message(config.allowed_chat_id, text, reply_markup=markup)
        logging.info("Daily digest sent successfully.")
        return 0
    except TelegramAPIError as exc:
        logging.error("Failed to send daily digest: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
