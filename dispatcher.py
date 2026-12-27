"""Request-Dispatcher: orchestriert Primary → Fallback → Queue.

Das ist der Kern des Services: jeder /chat-Aufruf läuft hier durch.
"""

from __future__ import annotations
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from database import db
from storage.models import ProviderConfig, RequestQueue
from providers import get_client, PROVIDER_REGISTRY
from providers.dsml import normalize_dsml_result
from config import Config
import health_tracker
from observability.tracing import llm_call_span, record_llm_io, record_llm_usage

logger = logging.getLogger(__name__)


class ProviderUnavailableError(RuntimeError):
    """Raised when primary provider is unavailable and no fallback/queue is configured."""


class ProviderRequestError(RuntimeError):
    """Raised when a provider rejects an otherwise reachable request."""

    def __init__(self, provider_id: str, status_code: int):
        self.provider_id = provider_id
        self.status_code = status_code
        super().__init__(f'Provider {provider_id} rejected the request (HTTP {status_code})')


class ProviderContextLengthError(ProviderRequestError):
    """A recognized Ollama context overflow, safe for client-side recovery."""

    def __init__(self, provider_id: str, input_tokens: int, context_tokens: int):
        super().__init__(provider_id, 400)
        self.args = (
            f'{self}: context_length_exceeded: request has {input_tokens} tokens; '
            f'available context is {context_tokens} tokens. Reduce system instructions, '
            'tool descriptions or conversation history before retrying.',
        )


class ProviderModelUnavailableError(ProviderRequestError):
    """Upstream model not servable (e.g. opencode 'Model is unavailable').

    Treated as retryable by dispatch(): a different model on the configured
    fallback provider usually works, so routing to the fallback is worthwhile.
    """


# Substrings marking an upstream "this model cannot be served" 4xx. A request
# for such a model fails identically on the same provider, but a *different*
# model on the configured fallback provider typically works -- so it is worth
# retrying via the fallback (unlike a generic 400 bad-request).
_MODEL_UNAVAILABLE_HINTS = ('model is unavailable', 'model unavailable')


def _is_model_unavailable(message: str) -> bool:
    """True when the upstream error indicates the requested model is gone/unservable."""
    low = (message or '').lower()
    if any(hint in low for hint in _MODEL_UNAVAILABLE_HINTS):
        return True
    return 'model' in low and 'not supported' in low


# 4xx status codes that should trigger fallback (transient/balance-related).
# Non-retryable 4xx (e.g. 400 bad request, 422 unprocessable) describe the
# request itself and would likely fail the same way on any provider.
# Exception: a *model-unavailable* 400 (see _is_model_unavailable) is retryable
# because the configured fallback serves a different model/provider.
_RETRYABLE_4XX = frozenset({402, 429})


def _client_error_status(error: Exception) -> Optional[int]:
    """Return an upstream 4xx status without depending on a provider SDK."""
    for source in (error, getattr(error, 'response', None)):
        status_code = getattr(source, 'status_code', None)
        if type(status_code) is int and 400 <= status_code < 500:
            return status_code
    return None


def _ollama_context_overflow(error: Exception) -> tuple[int, int] | None:
    """Extract only token counts from a known native Ollama validation error."""
    response = getattr(error, 'response', None)
    if response is None:
        return None
    try:
        body = response.json()
    except (ValueError, TypeError):
        return None
    message = body.get('error') if isinstance(body, dict) else None
    if not isinstance(message, str):
        return None
    match = re.search(
        r'request \(([0-9]{1,12}) tokens\) exceeds the available context size '
        r'\(([0-9]{1,12}) tokens\)',
        message, re.IGNORECASE,
    )
    if match is None:
        return None
    input_tokens, context_tokens = map(int, match.groups())
    if not 0 < context_tokens < input_tokens:
        return None
    return input_tokens, context_tokens


def _is_claude_server_key_allowed(user_id: str) -> bool:
    """Allowlist für den zentralen ANTHROPIC_API_KEY (Server-Key).

    Steuert, welche User-IDs den server-seitigen Claude-Key benutzen dürfen.
    Wenn `CLAUDE_SERVER_KEY_ALLOWED_USERS` leer/nicht gesetzt ist, ist der
    Server-Key OFFEN (Backward-Compat / single-tenant Setups).
    Wenn gesetzt, dürfen NUR die gelisteten user_ids den Server-Key nutzen,
    alle anderen müssen einen eigenen Claude-API-Key konfigurieren.
    """
    allowed_raw = os.getenv('CLAUDE_SERVER_KEY_ALLOWED_USERS', '').strip()
    if not allowed_raw:
        return True  # offen — wie bisher
    allowed = {u.strip() for u in allowed_raw.split(',') if u.strip()}
    return user_id in allowed


def _is_zai_server_key_allowed(user_id: str) -> bool:
    """Allowlist für den zentralen ZAI_API_KEY (z.ai Server-Key).

    Im Gegensatz zum Claude-Server-Key ist der z.ai-Key NICHT offen: ist
    `ZAI_SERVER_KEY_ALLOWED_USERS` leer, gilt nur `Config.ADMIN_USER_ID` als
    berechtigt (der Owner). Alle anderen müssen einen eigenen z.ai-Key
    konfigurieren. Eine explizit gesetzte Allowlist ersetzt diesen Default.
    """
    allowed_raw = (Config.ZAI_SERVER_KEY_ALLOWED_USERS or '').strip()
    if not allowed_raw:
        allowed = {Config.ADMIN_USER_ID}
    else:
        allowed = {u.strip() for u in allowed_raw.split(',') if u.strip()}
    return user_id in allowed


def _is_opencode_go_server_key_allowed(user_id: str) -> bool:
    """Allowlist für den zentralen OPENCODE_GO_API_KEY (Go/Go-Plus-Abo).

    Der Go-Key ist ein bezahltes Abo, aber mit monatlichen Modell-Limits; das
    Gateway hat opencode vorher für alle User server-finanziert (Free-Modelle).
    Leer/nicht gesetzt ⇒ offen für alle (Verhalten beibehalten), damit der
    Umbau auf Go nichts für Consumer wegnimmt. Wer das Abo-Kontingent teilen
    will, setzt `OPENCODE_GO_SERVER_KEY_ALLOWED_USERS=user1,user2`.
    """
    allowed_raw = (Config.OPENCODE_GO_SERVER_KEY_ALLOWED_USERS or '').strip()
    if not allowed_raw:
        return True
    allowed = {u.strip() for u in allowed_raw.split(',') if u.strip()}
    return user_id in allowed


def _load_config(user_id: str, provider_id: str) -> Optional[dict]:
    """Lädt + entschlüsselt Provider-Config aus DB. Für System-Provider (Claude,
    Ollama) leeres Dict, falls keine User-Config existiert.

    Sonderfall Claude: der zentrale ANTHROPIC_API_KEY ist nur für allowlistete
    User verfügbar — andere müssen ihren eigenen Key konfigurieren oder einen
    anderen Provider wählen.

    Sonderfall opencode: Free-Modelle laufen über den zentralen OPENCODE_API_KEY
    (ohne eigene Konfiguration). Paid-Modelle brauchen einen eigenen API-Key.

    Sonderfall openrouter: Ohne eigenen Key bleibt die Free-Modellliste
    sichtbar. Inferenz braucht den System-Key (OPENROUTER_API_KEY) im
    free-only Modus; ein eigener Key schaltet Paid-Modelle frei.
    """
    if provider_id not in PROVIDER_REGISTRY:
        return None
    pc = ProviderConfig.query.filter_by(user_id=user_id, provider_id=provider_id).first()
    if pc:
        return pc.get_config()
    # opencode: free models via system key, paid models need personal key
    if provider_id == 'opencode':
        if Config.OPENCODE_API_KEY:
            return {'_free_only': True, 'api_key': Config.OPENCODE_API_KEY}
        return None

    # opencode_go: the Go plan key covers its whole catalog, so no free-only
    # filter here (that flag exists only for Zen's app-locked free tier).
    if provider_id == 'opencode_go':
        if Config.OPENCODE_GO_API_KEY and _is_opencode_go_server_key_allowed(user_id):
            return {'api_key': Config.OPENCODE_GO_API_KEY}
        return None

    # OpenRouter: keep free-model discovery visible; inference needs a valid key.
    if provider_id == 'openrouter':
        if Config.OPENROUTER_API_KEY:
            return {'_free_only': True, 'api_key': Config.OPENROUTER_API_KEY}
        return {'_free_only': True}

    if PROVIDER_REGISTRY.get(provider_id, {}).get('system'):
        if provider_id == 'claude' and not _is_claude_server_key_allowed(user_id):
            return None
        if provider_id == 'zai' and not _is_zai_server_key_allowed(user_id):
            return None
        return {}
    return None


def _log_usage_event(
    user_id: str, provider_id: str, model: str,
    input_tokens, output_tokens, status: str,
    error_message: Optional[str] = None,
    origin_app: Optional[str] = None,
    reported_cost=None,
    cache_usage: Optional[dict] = None,
) -> None:
    """Schreibt einen UsageEvent. Logging-Fehler werden geschluckt — der
    Hot-Path darf dadurch nicht abbrechen."""
    try:
        from pricing import calc_cost_usd
        from storage.models import UsageEvent
        cache = cache_usage or {}
        cache_fields = {name: cache.get(name, 0) or 0 for name in (
            'cache_creation_input_tokens', 'cache_read_input_tokens',
            'cache_creation_1h_input_tokens')}
        cost = calc_cost_usd(provider_id, model, input_tokens, output_tokens, **cache_fields)
        if isinstance(reported_cost, (int, float)) and not isinstance(reported_cost, bool):
            import math
            if math.isfinite(reported_cost) and reported_cost >= 0:
                cost = reported_cost
        if provider_id == 'claude' and input_tokens is not None:
            input_tokens += cache_fields['cache_creation_input_tokens'] + cache_fields['cache_read_input_tokens']
        ev = UsageEvent(
            user_id=user_id, provider_id=provider_id, model=model,
            input_tokens=input_tokens, output_tokens=output_tokens,
            cost_usd=cost, origin_app=origin_app, status=status,
            error_message=error_message,
        )
        db.session.add(ev)
        db.session.commit()
    except Exception as log_err:
        logger.warning('usage_event logging failed: %s', log_err)
        db.session.rollback()


def _write_audit_note(
    user_id: str, provider_id: str, origin_app: Optional[str],
    chat_request_id: str, prompt_text: str, response_text: str,
    usage: dict, cost_eur: float, latency_ms: int,
) -> None:
    """Write an audit note via MemoryWriter. Failures are swallowed — audit
    must never break a chat (see spec Flow 1)."""
    from config import Config as _Config
    if not _Config.MEMORY_ENABLED:
        return
    try:
        from storage.memory import MemoryWriter, NoteAlreadyExists
        try:
            MemoryWriter().write_audit(
                user_id=user_id,
                app=origin_app or 'gateway',
                provider=provider_id,
                chat_request_id=chat_request_id,
                prompt=prompt_text,
                response=response_text,
                tokens=usage or {},
                cost_eur=cost_eur,
                latency_ms=latency_ms,
                timestamp=None,
            )
        except NoteAlreadyExists:
            return
    except Exception as e:
        logger.warning('memory audit write failed: %s', e)
        try:
            db.session.rollback()
        except Exception:
            pass


def _join_messages(messages: list) -> str:
    """Concatenate user/assistant/system messages into a single prompt string
    for audit storage."""
    lines = []
    for m in messages or []:
        role = m.get('role', '?')
        content = m.get('content', '')
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    parts.append(block.get('text', '') or '')
                else:
                    parts.append(str(block))
            content = '\n'.join(parts)
        lines.append(f'**{role}**\n{content}')
    return '\n\n'.join(lines)


def _extract_response_text(result: dict) -> str:
    """Pull the assistant response text out of a provider result dict."""
    if not isinstance(result, dict):
        return str(result)
    if isinstance(result.get('content'), str):
        return result['content']
    if isinstance(result.get('content'), list):
        return '\n'.join(
            b.get('text', '') for b in result['content'] if isinstance(b, dict)
        )
    return result.get('text') or result.get('message') or ''


def _execute(
    user_id: str, provider_id: str, model: str, messages: list, max_tokens: int,
    config_override: Optional[dict] = None,
    origin_app: Optional[str] = None,
    tools: Optional[list] = None,
) -> dict:
    """Führt einen Request synchron aus. Updated Health-Status und schreibt
    UsageEvent (success + error).

    `config_override` (optional) ersetzt die DB-Config — nützlich für Per-Request
    Fallback-Configs, die nicht persistiert werden sollen (z.B. Server-Key des Admins).
    `origin_app` ist der optionale `X-Origin-App` Header-Wert für Usage-Tracking.
    `tools` (optional) — list of tool-definition dicts, durchgereicht an Provider
    mit Tool-Use-Support (Claude). Provider ohne Support ignorieren stillschweigend.
    """
    cfg = config_override if config_override is not None else _load_config(user_id, provider_id)
    if cfg is None:
        raise ValueError(f"Provider {provider_id} ist nicht konfiguriert für user_id={user_id}")

    client = get_client(provider_id, cfg)
    chat_request_id = uuid.uuid4().hex
    started = datetime.now(timezone.utc)
    try:
        with llm_call_span(provider_id, model, user_id=user_id,
                           origin_app=origin_app) as span:
            result = client.create_message(model, messages, max_tokens, tools=tools)
            result = normalize_dsml_result(result, tools)
            latency_ms = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
            health_tracker.set_status(provider_id, True)
            usage = (result or {}).get('usage') or {}
            record_llm_usage(
                span, usage,
                model=result.get('balance_failover_model') or result.get('model') or model,
                latency_ms=latency_ms,
            )
            _log_usage_event(
                user_id, provider_id, result.get('balance_failover_model') or result.get('model') or model,
                usage.get('input_tokens'), usage.get('output_tokens'),
                'success', origin_app=origin_app, reported_cost=usage.get('cost_usd'),
                cache_usage=usage,
            )
            prompt_text = _join_messages(messages)
            response_text = _extract_response_text(result)
            record_llm_io(span, messages, response_text)
            try:
                _write_audit_note(
                    user_id=user_id, provider_id=provider_id, origin_app=origin_app,
                    chat_request_id=chat_request_id,
                    prompt_text=prompt_text, response_text=response_text,
                    usage=usage, cost_eur=0.0, latency_ms=latency_ms,
                )
            except Exception:
                logger.warning('memory audit write failed in _execute', exc_info=True)
            return result
    except Exception as e:
        status_code = _client_error_status(e)
        if status_code is not None:
            _log_usage_event(
                user_id, provider_id, model, None, None,
                'error', error_message=f'HTTP {status_code}', origin_app=origin_app,
            )
            if provider_id == 'ollama' and status_code == 400:
                overflow = _ollama_context_overflow(e)
                if overflow is not None:
                    raise ProviderContextLengthError(provider_id, *overflow) from e
            # A model-unavailable 400 means this specific model cannot be served
            # upstream; route to the configured fallback instead of failing.
            if status_code == 400 and _is_model_unavailable(str(e)):
                raise ProviderModelUnavailableError(provider_id, status_code) from e
            raise ProviderRequestError(provider_id, status_code) from e
        error_type = type(e).__name__
        health_tracker.set_status(provider_id, False, reason=error_type, persistent=True)
        _log_usage_event(
            user_id, provider_id, model, None, None,
            'error', error_message=error_type,
            origin_app=origin_app,
        )
        raise


def dispatch(
    user_id: str,
    provider_id: str,
    model: str,
    messages: list,
    max_tokens: int = 600,
    *,
    fallback_provider_override: Optional[str] = None,
    fallback_model_override: Optional[str] = None,
    fallback_config_override: Optional[dict] = None,
    origin_app: Optional[str] = None,
    tools: Optional[list] = None,
) -> dict:
    """Hauptmethode. Verhalten:

    1. Primary erreichbar (oder optimistisch unbekannt) → execute
    2. Primary down + Fallback konfiguriert → execute via Fallback
    3. Primary down + queue_when_unavailable=True → in Queue
    4. Sonst → Fehler werfen

    Fallback-Quellen (Priorität): Per-Request-Override > DB-ProviderConfig.fallback_provider.
    Per-Request-Override erlaubt Clients (z.B. Bewerbungstracker) ihre eigene
    Fallback-Strategie pro Aufruf zu übergeben, ohne sie in der Service-DB zu
    persistieren.
    """
    pc = ProviderConfig.query.filter_by(user_id=user_id, provider_id=provider_id).first()
    should_queue = pc.queue_when_unavailable if pc else False
    queue_ttl_h = pc.queue_ttl_hours if pc else 24

    # Effektiver Fallback: Per-Request-Override gewinnt vor DB-Config
    if fallback_provider_override:
        fallback = fallback_provider_override
        fallback_model = fallback_model_override or model
        fallback_cfg = fallback_config_override  # None → _load_config aus DB
    else:
        fallback = pc.fallback_provider if pc else None
        fallback_model = pc.fallback_model if pc and pc.fallback_model else model
        fallback_cfg = None

    primary_healthy = health_tracker.is_healthy(provider_id)

    # 1) Primary versuchen, wenn als healthy bekannt (oder unbekannt → optimistisch)
    if primary_healthy:
        try:
            result = _execute(user_id, provider_id, model, messages, max_tokens,
                              origin_app=origin_app, tools=tools)
            return {
                'result': result, 'via': provider_id, 'model': model,
                'fallback_used': False,
            }
        except ProviderRequestError as e:
            if e.status_code in _RETRYABLE_4XX or isinstance(e, ProviderModelUnavailableError):
                logger.info(
                    'Primary %s returned %s for user=%s — trying fallback',
                    provider_id, type(e).__name__, user_id,
                )
                # weiter mit Fallback / Queue
            else:
                raise
        except Exception as e:
            logger.info('Primary %s failed for user=%s: %s', provider_id, user_id, type(e).__name__)
            # weiter mit Fallback / Queue

    # 2) Fallback versuchen
    if fallback:
        # The configured/override fallback_model may carry a provider prefix
        # (e.g. "ollama/qwen3-coder:latest") like a top-level request model.
        # The API layer strips that prefix from the primary model via
        # _parse_model(); the fallback model is passed verbatim, so strip it
        # here to hand the downstream client the bare model name.
        clean_fallback_model = fallback_model
        if isinstance(fallback_model, str) and fallback and fallback_model.startswith(fallback + '/'):
            clean_fallback_model = fallback_model[len(fallback) + 1:]
        try:
            logger.info('Trying fallback %s (model=%s) for user=%s',
                        fallback, clean_fallback_model, user_id)
            result = _execute(user_id, fallback, clean_fallback_model, messages, max_tokens,
                              fallback_cfg, origin_app=origin_app, tools=tools)
            return {
                'result': result, 'via': fallback, 'model': clean_fallback_model,
                'fallback_used': True, 'primary_provider': provider_id,
                'primary_model': model,
            }
        except ProviderRequestError as e:
            if e.status_code in _RETRYABLE_4XX:
                logger.warning(
                    'Fallback %s also returned HTTP %d for user=%s',
                    fallback, e.status_code, user_id,
                )
                # weiter mit Queue / Error
            else:
                raise
        except Exception as e:
            logger.warning(
                'Fallback %s also failed for user=%s: %s', fallback, user_id, type(e).__name__,
            )

    # 3) Queueing
    if should_queue:
        q = RequestQueue(
            id=str(uuid.uuid4()),
            user_id=user_id,
            primary_provider=provider_id,
            payload=json.dumps({
                'provider': provider_id, 'model': model,
                'messages': messages, 'max_tokens': max_tokens,
                'tools': tools,
            }),
            status='pending',
            expires_at=datetime.now(timezone.utc) + timedelta(hours=queue_ttl_h),
        )
        db.session.add(q)
        db.session.commit()
        return {
            'queued': True, 'queue_id': q.id,
            'primary_provider': provider_id,
            'expires_at': q.expires_at.isoformat(),
        }

    # 4) Kein Fallback, kein Queueing → Fehler
    raise ProviderUnavailableError(
        f"Provider {provider_id} nicht erreichbar, kein Fallback/Queue konfiguriert"
    )


def expire_stale_queue_items(now=None) -> int:
    """Mark queue items whose TTL has passed as ``expired``; return the count.

    Clients poll a queued request for only a few seconds, so anything still
    queued when its TTL ends is orphaned. Both statuses must be swept:
    ``processing`` rows are included because the stale-reset in
    ``drain_queue_for_provider`` only revives rows that have *not* expired yet,
    so a worker that died on an expired row left ``status='processing'``
    forever (found 2026-11-18: a row from 2026-05-15 was still ``processing``
    while six orphaned ``pending`` rows waited for a drain that only runs on a
    provider health down->up transition).
    """
    now = now or datetime.now(timezone.utc)
    stale = (RequestQueue.query
             .filter(RequestQueue.status.in_(('pending', 'processing')))
             .filter(RequestQueue.expires_at <= now)
             .all())
    for q in stale:
        q.status = 'expired'
    if stale:
        db.session.commit()
    return len(stale)


def drain_queue_for_provider(provider_id: str, max_items: int = 50) -> dict:
    """Verarbeitet pending Queue-Einträge für einen wieder erreichbaren Provider.
    Wird vom Worker aufgerufen, sobald Provider von down → up wechselt."""
    now = datetime.now(timezone.utc)

    # Stale 'processing' items recover: if a previous drain crashed after
    # marking an item 'processing' but before completing it, reset to
    # 'pending' so it gets picked up now. 30 min = safe upper bound for
    # any provider call. Uses created_at since we lack an updated_at column.
    stale = (RequestQueue.query
             .filter_by(primary_provider=provider_id, status='processing')
             .filter(RequestQueue.expires_at > now)
             .filter(RequestQueue.created_at < now - timedelta(minutes=30))
             .all())
    for q in stale:
        q.status = 'pending'
    if stale:
        db.session.commit()

    pending = (RequestQueue.query
               .filter_by(primary_provider=provider_id, status='pending')
               .filter(RequestQueue.expires_at > now)
               .order_by(RequestQueue.created_at)
               .limit(max_items).all())

    processed = 0
    failed = 0
    for q in pending:
        q.status = 'processing'
        q.attempts = (q.attempts or 0) + 1
        db.session.commit()

        payload = q.get_payload()
        try:
            result = _execute(
                q.user_id, q.primary_provider,
                payload.get('model'), payload.get('messages', []),
                payload.get('max_tokens', 600),
                tools=payload.get('tools'),
                origin_app=None,  # Queued requests lose origin until payload schema extends.
            )
            q.result = json.dumps({'result': result, 'via': q.primary_provider, 'fallback_used': False})
            q.status = 'done'
            q.completed_at = now
            processed += 1
        except Exception as e:
            q.last_error = f"{type(e).__name__}: {str(e)[:500]}"
            q.status = 'pending'  # bei nächstem Drain wieder versuchen
            failed += 1
        db.session.commit()

    # Expired markieren (pending + hängengebliebene processing-Zeilen)
    expired = expire_stale_queue_items(now)

    return {'processed': processed, 'failed': failed, 'expired': expired}
