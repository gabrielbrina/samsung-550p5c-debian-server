#!/usr/bin/env python3
"""Brina private Telegram bot daemon (pure Python stdlib, fail-closed polling)."""

from __future__ import annotations

import logging
import signal
import sys
import time

from commands import BOT_COMMANDS, CommandHandler, resolve_sunday_edition_file
from config import Config, ConfigError
from downloads import DownloadInbox, build_copyparty_url, extract_telegram_urls, parse_course_command
from opencode_go import OpenCodeGoClient
from state import StateStore
from telegram_api import (
    TelegramAPIError,
    TelegramClient,
    authorize_callback_query,
    authorize_update,
)

_RUNNING = True


def _handle_signal(signum: int, _frame: object) -> None:
    global _RUNNING
    _RUNNING = False
    logging.info("Received signal %s; shutting down gracefully.", signum)


def _handle_curso_command(text: str, inbox: DownloadInbox) -> tuple[str, dict | None]:
    parts = text.strip().split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if not arg:
        active = inbox.get_active_course()
        active_line = f"\nPasta ativa atual: {active}" if active else ""
        return (
            "Uso: /curso <Nome da Pasta> + lista de links t.me/c/...\n"
            "Ou envie /curso <Nome> agora e cole os links na próxima mensagem.\n"
            "Para limpar a pasta ativa: /curso sair"
            f"{active_line}",
            None,
        )
    if arg.lower() in ("sair", "limpar", "clear", "off", "reset"):
        inbox.clear_active_course()
        return ("Pasta de curso ativa limpa. Próximos links t.me vão para 'geral'.", None)

    course_name, links_text = parse_course_command(arg)
    if links_text and extract_telegram_urls(links_text):
        effective = course_name or inbox.get_active_course() or "geral"
        enqueued = inbox.enqueue_from_text(links_text, course_name=effective)
        if enqueued is not None:
            return enqueued
    safe_name, dest = inbox.set_active_course(course_name or arg)
    cp_url = build_copyparty_url(dest)
    cp_line = f"\nAcesso (Tailscale): {cp_url}" if cp_url else ""
    return (
        f"📚 Pasta de curso ativa: {safe_name}\n"
        f"Destino: {dest}{cp_line}\n"
        "Cole agora os links t.me/c/... (pode mandar vários na mesma mensagem!).\n"
        "Válido por 1h ou até usar /curso sair.",
        None,
    )


def _handle_deszipar_command(text: str, inbox: DownloadInbox) -> tuple[str, dict | None]:
    parts = text.strip().split(maxsplit=1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if not arg:
        return ("Uso: /deszipar <NomeDoCurso>", None)
    return inbox.enqueue_unzip(arg)


def _handle_callback(
    cb_data: str,
    chat_id: int,
    message_id: int,
    callback_query_id: str,
    *,
    handler: CommandHandler,
    inbox: DownloadInbox,
    telegram: TelegramClient,
) -> None:
    if cb_data.startswith("panel:"):
        view = cb_data.split(":", 1)[1]
        text, markup = handler.render_panel_view(view)
        telegram.answer_callback_query(callback_query_id)
        telegram.edit_message_text(chat_id, message_id, text, reply_markup=markup)
        return

    if cb_data.startswith("dl:cancel:"):
        raw_id = cb_data.split(":", 2)[2]
        if raw_id.isascii() and raw_id.isdigit():
            cancelled = inbox.cancel_job(int(raw_id))
            telegram.answer_callback_query(
                callback_query_id,
                "Cancelamento solicitado." if cancelled else "Job já finalizado.",
            )
        else:
            telegram.answer_callback_query(callback_query_id, "ID inválido.")
        text, markup = handler.cmd_fila()
        telegram.edit_message_text(chat_id, message_id, text, reply_markup=markup)
        return

    if cb_data.startswith("cinema:roll:"):
        raw_max = cb_data.split(":", 2)[2].strip()
        text, markup = handler.cmd_cinema(raw_max)
        telegram.answer_callback_query(callback_query_id, "Sorteando outros 3 filmes...")
        telegram.edit_message_text(chat_id, message_id, text, reply_markup=markup)
        return

    if cb_data.startswith("sunday:"):
        parts = cb_data.split(":", 2)
        if len(parts) == 3:
            fmt, stem = parts[1], parts[2]
            target = resolve_sunday_edition_file(stem, fmt)
            if target is None:
                telegram.answer_callback_query(callback_query_id, "Arquivo indisponível.")
                return
            telegram.answer_callback_query(callback_query_id, f"Enviando {fmt.upper()}...")
            telegram.send_document(chat_id, target, caption=f"📰 {target.name}")
            return

    if cb_data.startswith("gasto:"):
        parts = cb_data.split(":", 2)
        if len(parts) == 3 and parts[1] in ("ok", "no"):
            toast, edited = handler.handle_gasto_callback(parts[1], parts[2])
            telegram.answer_callback_query(callback_query_id, toast)
            telegram.edit_message_text(chat_id, message_id, edited)
            return
        telegram.answer_callback_query(callback_query_id, "Ação inválida.")
        return

    telegram.answer_callback_query(callback_query_id, "Ação não reconhecida.")


def run_bot(config: Config) -> int:
    state = StateStore(config.state_db_path, retention_days=config.state_retention_days)
    state.prune_old_records()

    telegram = TelegramClient(config.telegram_token, timeout=config.http_timeout_seconds)
    # Fail closed if an active webhook exists on the bot token.
    telegram.assert_no_webhook()

    try:
        telegram.set_my_commands(BOT_COMMANDS)
        telegram.set_my_commands(BOT_COMMANDS, scope={"type": "all_private_chats"})
    except TelegramAPIError as exc:
        logging.warning("Failed to register Telegram bot commands: %s", exc)

    opencode = OpenCodeGoClient(config, state) if config.opencode_enabled else None
    handler = CommandHandler(config, opencode, state=state)
    inbox = DownloadInbox(
        state=state,
        notify=lambda text, markup: telegram.send_message(config.allowed_chat_id, text, reply_markup=markup),
        edit_message=lambda msg_id, text, markup: telegram.edit_message_text(
            config.allowed_chat_id, msg_id, text, reply_markup=markup
        ),
        send_video=lambda path, caption: telegram.send_video(config.allowed_chat_id, path, caption),
        yt_proxy=config.yt_proxy,
    )
    inbox.start()

    offset = state.get_update_offset()
    backoff = 2
    last_prune = time.time()

    logging.info(
        "Brina Telegram bot started (opencode_enabled=%s, health_path=%s).",
        config.opencode_enabled,
        config.health_status_path,
    )

    try:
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

                cb = authorize_callback_query(update, config.allowed_chat_id)
                if cb is not None:
                    try:
                        _handle_callback(
                            cb.data,
                            cb.chat_id,
                            cb.message_id,
                            cb.callback_query_id,
                            handler=handler,
                            inbox=inbox,
                            telegram=telegram,
                        )
                    except TelegramAPIError as exc:
                        logging.warning("Failed to handle callback: %s", exc)
                    except Exception as exc:
                        logging.error("Callback error: %s", type(exc).__name__)
                    continue

                msg = authorize_update(update, config.allowed_chat_id)
                if msg is None:
                    # Silent drop on unauthorized/disallowed traffic.
                    continue

                try:
                    if msg.text.startswith("/"):
                        first_tok = msg.text.strip().split(maxsplit=1)[0].split("@", 1)[0].lower()
                        if first_tok in ("/curso", "/deszipar"):
                            reply, markup = (
                                _handle_curso_command(msg.text, inbox)
                                if first_tok == "/curso"
                                else _handle_deszipar_command(msg.text, inbox)
                            )
                            sent_id = telegram.send_message(msg.chat_id, reply, reply_markup=markup)
                            if sent_id is not None and markup is not None:
                                active = [
                                    j for j in state.list_download_jobs(limit=1)
                                    if j.get("message_id") is None and j.get("status") in ("queued", "running")
                                ]
                                if len(active) == 1:
                                    state.set_download_job_message_id(int(active[0]["id"]), sent_id)
                        else:
                            reply, markup = handler.handle_with_markup(msg.text)
                            telegram.send_message(msg.chat_id, reply, reply_markup=markup)
                    else:
                        enqueued = inbox.enqueue_from_text(msg.text)
                        if enqueued is not None:
                            reply, markup = enqueued
                            sent_id = telegram.send_message(msg.chat_id, reply, reply_markup=markup)
                            if sent_id is not None:
                                active = [
                                    j for j in state.list_download_jobs(limit=1)
                                    if j.get("message_id") is None and j.get("status") in ("queued", "running")
                                ]
                                if len(active) == 1:
                                    state.set_download_job_message_id(int(active[0]["id"]), sent_id)
                        else:
                            reply, markup = handler.handle_with_markup(msg.text)
                            telegram.send_message(msg.chat_id, reply, reply_markup=markup)
                except TelegramAPIError as exc:
                    logging.warning("Failed to send reply: %s", exc)
                except Exception as exc:
                    logging.error("Command handling error: %s", type(exc).__name__)
                    try:
                        telegram.send_message(msg.chat_id, "Erro interno ao processar comando.")
                    except TelegramAPIError:
                        pass
    finally:
        inbox.stop()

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
