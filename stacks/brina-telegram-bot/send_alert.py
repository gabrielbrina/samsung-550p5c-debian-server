#!/usr/bin/env python3
"""Independent oneshot alert sender (works even when the bot daemon is stopped)."""

from __future__ import annotations

import os
import sys
import time
from typing import Callable, Mapping

from config import Config, ConfigError
from state import StateStore
from telegram_api import TelegramAPIError, TelegramClient

ALERT_MESSAGES: dict[str, str] = {
    "test": "[brina-alert] Teste de alerta do Telegram funcionando.",
    "backup-failed": "[ALERTA] backup-failed: samsung-backup.service falhou. Verifique /backup e os logs.",
    "backup-stale": "[ALERTA] backup-stale: último backup verificado no pCloud está atrasado.",
    "backup-ok": "[OK] backup-ok: backup criptografado concluído e verificado.",
    "hdd-missing": "[ALERTA CRÍTICO] hdd-missing: /srv/dados não está montado ou UUID divergiu.",
    "hdd-smart": "[ALERTA CRÍTICO] hdd-smart: falha ou degradação SMART detectada no HDD.",
    "ssd-smart": "[ALERTA CRÍTICO] ssd-smart: falha ou degradação SMART detectada no SSD.",
    "disk-full": "[ALERTA] disk-full: espaço livre em disco abaixo do limite seguro.",
    "cpu-hot": "[ALERTA] cpu-hot: temperatura da CPU acima do limite configurado.",
    "health-recovered": "[OK] health-recovered: saúde do servidor voltou ao normal.",
    "watchdog-stale": "[ALERTA] watchdog-stale: status.json do watchdog está ausente ou desatualizado.",
}

ALLOWED_EVENTS = frozenset(ALERT_MESSAGES.keys())


def send_alert_event(
    event: str,
    *,
    env: Mapping[str, str] | None = None,
    client_factory: Callable[[str, int], TelegramClient] = lambda token, timeout: TelegramClient(token, timeout=timeout),
    clock: Callable[[], float] = time.time,
) -> int:
    """Validate event, apply 30m dedup (except 'test'), and send alert. Returns exit code."""
    clean_event = event.strip().lower()
    if clean_event not in ALLOWED_EVENTS:
        sys.stderr.write(f"Invalid alert event: {event!r}\n")
        return 2

    try:
        config = Config.from_env(
            env=os.environ if env is None else env,
            require_telegram_token=True,
            require_opencode_key_when_enabled=False,
        )
    except ConfigError as exc:
        sys.stderr.write(f"Configuration error: {exc}\n")
        return 3

    state = StateStore(
        config.state_db_path,
        retention_days=config.state_retention_days,
        clock=clock,
    )

    if not state.can_send_alert(clean_event, config.alert_dedup_seconds):
        sys.stderr.write(f"Alert {clean_event!r} suppressed by dedup window ({config.alert_dedup_seconds}s)\n")
        return 0

    message = ALERT_MESSAGES[clean_event]
    try:
        client = client_factory(config.telegram_token, config.http_timeout_seconds)
        client.send_message(config.allowed_chat_id, message)
    except TelegramAPIError as exc:
        sys.stderr.write(f"Failed to send alert {clean_event!r}: {exc}\n")
        return 1

    state.record_alert_sent(clean_event)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        sys.stderr.write("Usage: send_alert.py <event>\n")
        return 2
    return send_alert_event(args[0])


if __name__ == "__main__":
    raise SystemExit(main())
