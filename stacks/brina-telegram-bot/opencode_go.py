"""OpenCode Go client with strict spend/token/rate guards and secret redaction."""

from __future__ import annotations

import http.client
import json
import math
import re
import ssl
from typing import Any, Callable
from urllib.parse import urlsplit

from config import Config, validate_opencode_url
from state import StateStore

_SYSTEM_PROMPT = (
    "Você é um assistente conciso no Telegram privado do usuário. "
    "Responda de forma direta em português. "
    "Você não tem acesso ao estado interno, logs ou arquivos do servidor."
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),  # Telegram bot tokens
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),  # OpenAI/API keys
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}\b", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----"),
    re.compile(r"\b(?:password|passwd|salt|api_key|token|secret)\s*[:=]\s*\S{6,}", re.IGNORECASE),
    re.compile(r"\bopencode[_-]?key\s*[:=]\s*\S+", re.IGNORECASE),
)

MAX_RESPONSE_BYTES = 262_144


def contains_secret(text: str) -> bool:
    return any(p.search(text) for p in _SECRET_PATTERNS)


def redact_secrets(text: str) -> str:
    cleaned = text
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


def estimate_cost_microusd(
    prompt_tokens: int,
    completion_tokens: int,
    input_microusd_per_mtok: int,
    output_microusd_per_mtok: int,
) -> int:
    in_cost = math.ceil((max(0, prompt_tokens) * input_microusd_per_mtok) / 1_000_000)
    out_cost = math.ceil((max(0, completion_tokens) * output_microusd_per_mtok) / 1_000_000)
    return int(in_cost + out_cost)


def estimate_reserved_tokens(prompt_text: str, max_output_tokens: int) -> int:
    # Upper-bound heuristic: UTF-8 bytes of user prompt + small system prompt overhead + max output.
    prompt_upper = len(prompt_text.encode("utf-8")) + 128
    return prompt_upper + max_output_tokens


TransportFn = Callable[[str, dict[str, str], bytes, int], tuple[int, bytes]]


def _default_https_post(url: str, headers: dict[str, str], body: bytes, timeout: int) -> tuple[int, bytes]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or 443
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    try:
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read(MAX_RESPONSE_BYTES + 1)
        if len(data) > MAX_RESPONSE_BYTES:
            raise OSError("response exceeded maximum allowed size")
        return resp.status, data
    finally:
        conn.close()


class OpenCodeGoClient:
    """Budget-capped OpenCode Go chat client with BEGIN IMMEDIATE pre-reservation."""

    def __init__(
        self,
        config: Config,
        state: StateStore,
        *,
        transport: TransportFn = _default_https_post,
    ) -> None:
        self._config = config
        self._state = state
        self._transport = transport
        validate_opencode_url(config.opencode_base_url)

    def ask(self, prompt: str) -> str:
        """Process a /go prompt safely. Never retries POSTs and never sends server state."""
        if not self._config.opencode_enabled:
            return "OpenCode Go está desativado (OPENCODE_ENABLED=false)."

        cleaned = prompt.strip()
        if not cleaned:
            return "Uso: /go <sua pergunta>"

        encoded_len = len(cleaned.encode("utf-8"))
        if encoded_len > self._config.opencode_max_input_bytes:
            return (
                f"Prompt muito grande ({encoded_len} bytes). "
                f"Limite máximo: {self._config.opencode_max_input_bytes} bytes."
            )

        if contains_secret(cleaned):
            return "Prompt bloqueado: parece conter um segredo/token/chave. Remova dados sensíveis e tente novamente."

        prompt_tokens_est = len(cleaned.encode("utf-8")) + 128
        reserved_tokens = estimate_reserved_tokens(cleaned, self._config.opencode_max_output_tokens)
        reserved_microusd = estimate_cost_microusd(
            prompt_tokens_est,
            self._config.opencode_max_output_tokens,
            self._config.opencode_input_microusd_per_mtok,
            self._config.opencode_output_microusd_per_mtok,
        )

        reservation = self._state.reserve_ai_budget(
            model=self._config.opencode_model,
            reserved_tokens=reserved_tokens,
            reserved_microusd=reserved_microusd,
            rate_limit_rpm=self._config.opencode_rate_limit_rpm,
            daily_max_requests=self._config.opencode_daily_max_requests,
            daily_max_tokens=self._config.opencode_daily_max_tokens,
            daily_max_microusd=self._config.opencode_daily_max_microusd,
        )
        if not reservation.allowed or reservation.reservation_id is None:
            return f"OpenCode Go indisponível no momento: {reservation.reason}."

        payload = {
            "model": self._config.opencode_model,
            "max_tokens": self._config.opencode_max_output_tokens,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": cleaned},
            ],
        }
        headers = {
            "Authorization": f"Bearer {self._config.opencode_api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        body = json.dumps(payload).encode("utf-8")

        # Single attempt ONLY — no automatic retry of POST to prevent double-billing.
        try:
            status, raw = self._transport(
                self._config.opencode_base_url,
                headers,
                body,
                self._config.http_timeout_seconds,
            )
        except Exception as exc:
            # Keep reservation intact on timeout/transport failure!
            self._state.finalize_ai_reservation(
                reservation.reservation_id,
                status=f"transport_error:{type(exc).__name__}",
                actual_tokens=None,
                actual_microusd=None,
            )
            return "Erro de rede/timeout ao consultar o OpenCode Go (reserva mantida por segurança, sem reenvio automático)."

        if status < 200 or status >= 300:
            self._state.finalize_ai_reservation(
                reservation.reservation_id,
                status=f"http_{status}",
                actual_tokens=None,
                actual_microusd=None,
            )
            return f"OpenCode Go retornou HTTP {status} (reserva mantida por segurança)."

        try:
            data: Any = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._state.finalize_ai_reservation(
                reservation.reservation_id,
                status="bad_json",
                actual_tokens=None,
                actual_microusd=None,
            )
            return "Resposta inválida do OpenCode Go (reserva mantida por segurança)."

        usage = data.get("usage") if isinstance(data, dict) else None
        actual_tokens: int | None = None
        actual_microusd: int | None = None
        if isinstance(usage, dict):
            pt = usage.get("prompt_tokens")
            ct = usage.get("completion_tokens")
            tt = usage.get("total_tokens")
            if type(pt) is int and type(ct) is int and pt >= 0 and ct >= 0:
                actual_tokens = tt if (type(tt) is int and tt >= pt + ct) else (pt + ct)
                actual_microusd = estimate_cost_microusd(
                    pt,
                    ct,
                    self._config.opencode_input_microusd_per_mtok,
                    self._config.opencode_output_microusd_per_mtok,
                )

        self._state.finalize_ai_reservation(
            reservation.reservation_id,
            status="ok",
            actual_tokens=actual_tokens,
            actual_microusd=actual_microusd,
        )

        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return "OpenCode Go não retornou texto."
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            return "OpenCode Go retornou resposta vazia."

        return redact_secrets(content.strip())
