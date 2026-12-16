"""OpenAI-compatible API endpoint for Pi and other OpenAI-compatible clients.

Endpoints:
  GET  /v1/models              — list available models
  POST /v1/chat/completions    — streaming chat completion (SSE)
"""

import json
import logging
import time
import uuid
from flask import Blueprint, jsonify, request, Response, stream_with_context
from api.auth import require_token
# from api.gate import require_provider_access
from api.provider_visibility import availability_hint, hidden_key_provider_rows
from api.validation import parse_max_tokens
from dispatcher import (
    dispatch, _extract_response_text, _load_config, ProviderRequestError,
    ProviderUnavailableError,
)
from providers import PROVIDER_REGISTRY, get_client
from flask import g
import health_tracker
import model_cache
from config import Config

logger = logging.getLogger(__name__)

# Models matching these prefixes are excluded (region-locked / China-only).
# Configured via EXCLUDE_REGION_LOCKED_MODELS env var.
_EXCLUDED_PREFIXES = tuple(Config.EXCLUDE_REGION_LOCKED_MODELS)


def _is_region_locked(provider_id: str, model_name: str) -> bool:
    """Return True if the model is served by a region-locked endpoint.

    Entries may be `provider/prefix` (scoped to that provider) or a bare
    prefix (applies to all providers). GLM models reachable via global
    gateways (opencode/openrouter) are NOT blocked — only the China-hosted
    z.ai endpoint entries in the default config.
    """
    mid = f'{provider_id}/{model_name}'.lower()
    ml = model_name.lower()
    for rule in _EXCLUDED_PREFIXES:
        rule_l = rule.lower()
        if '/' in rule_l:
            if mid.startswith(rule_l):
                return True
        elif ml.startswith(rule_l):
            return True
    return False


openai_bp = Blueprint('openai', __name__)


def _parse_model(model: str) -> tuple[str, str, str | None]:
    """Split 'zai/glm-4-flash' → ('zai', 'glm-4-flash', origin_app)."""
    if '/' in model:
        prefix, name = model.split('/', 1)
        if prefix == 'wolfinichat':
            return 'ollama', name, 'chat.wolfinisoftware.de'
        return prefix, name, None
    return 'claude', model, None


def _principal_user_id() -> str:
    """Extract user_id from g.principal.

    For SERVICE_TOKEN (credential='service'), a missing user_id defaults to
    ADMIN_USER_ID — the server's own token sees all providers. This is needed
    for GET requests like /v1/models where no body user_id can be asserted.

    For user tokens (credential='user_token'), a missing user_id is a real
    error and raises ValueError -> 401.
    """
    principal = getattr(g, 'principal', None)
    if principal is not None:
        uid = getattr(principal, 'user_id', None)
        if uid:
            return uid
        if getattr(principal, 'credential', '') == 'service':
            from config import Config
            return Config.ADMIN_USER_ID
    raise ValueError('principal user_id is missing')


def _model_id(provider_id: str, model_name: str) -> str:
    return f'{provider_id}/{model_name}'


def _available_model_rows(user_id: str) -> list[dict]:
    """Liefert Model-Rows aus dem Async-Cache; Cold-Miss baut synchron.

    Frische Einträge werden direkt bedient. Der Hintergrund-Worker (worker.py
    → _refresh_model_cache) hält bereits gecachte User aktuell, damit Requests
    nie auf Provider-HTTP-Calls warten müssen.
    """
    rows = model_cache.get(user_id)
    if rows is not None:
        return rows
    rows = _build_model_rows(user_id)
    model_cache.put(user_id, rows)
    return rows


def _build_model_rows(user_id: str) -> list[dict]:
    """Network-bound: fragt get_models() bei allen konfigurierten Providern."""
    now = int(time.time())
    rows = []
    seen = set()
    for provider_id in PROVIDER_REGISTRY:
        cfg = _load_config(user_id, provider_id)
        if cfg is None:
            continue
        if not health_tracker.is_healthy(provider_id):
            logger.info('Skipping unhealthy provider %s in /v1/models', provider_id)
            continue
        try:
            models = get_client(provider_id, cfg).get_models()
        except Exception as e:
            logger.info('Skipping unavailable provider %s in /v1/models: %s',
                        provider_id, type(e).__name__)
            continue
        for model_name in models:
            if not model_name:
                continue
            if _is_region_locked(provider_id, model_name):
                logger.debug('Skipping region-locked model %s/%s', provider_id, model_name)
                continue
            mid = _model_id(provider_id, str(model_name))
            if mid in seen:
                continue
            seen.add(mid)
            rows.append({
                'id': mid,
                'object': 'model',
                'created': now,
                'owned_by': provider_id,
            })
    return rows


def _openai_stream_chunk(
    model: str, content: str = '', index: int = 0,
    finish_reason: str | None = None, tool_calls: list[dict] | None = None,
):
    """Build an OpenAI-style SSE chunk."""
    delta = {}
    if content or (finish_reason is None and not tool_calls):
        delta = {'role': 'assistant', 'content': content}
    if tool_calls:
        delta['tool_calls'] = tool_calls
    choice: dict = {'index': index, 'delta': delta, 'finish_reason': finish_reason}
    return {
        'id': f'chatcmpl-{uuid.uuid4().hex[:12]}',
        'object': 'chat.completion.chunk',
        'created': int(time.time()),
        'model': model,
        'choices': [choice],
    }


def _openai_finish_reason(result_data: dict) -> str:
    reason = result_data.get('stop_reason') or result_data.get('done_reason')
    if reason in ('length', 'max_tokens'):
        return 'length'
    if reason in ('tool_use', 'tool_calls'):
        return 'tool_calls'
    if reason == 'content_filter':
        return 'content_filter'
    return 'stop'


def _tool_arguments(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value or {})


def _openai_tool_calls(result_data: dict) -> list[dict]:
    calls = []
    for call in result_data.get('tool_calls') or []:
        if not isinstance(call, dict):
            continue
        name = call.get('name') or ''
        if not name:
            continue
        calls.append({
            'id': call.get('id') or f'call_{len(calls)}',
            'type': 'function',
            'function': {
                'name': name,
                'arguments': _tool_arguments(call.get('input', {})),
            },
        })
    return calls


def _openai_tool_call_deltas(tool_calls: list[dict]) -> list[dict]:
    deltas = []
    for index, call in enumerate(tool_calls):
        item = dict(call)
        item['index'] = index
        deltas.append(item)
    return deltas


_IMAGE_TYPES = ('image_url', 'image', 'input_image')


def _content_part_text(part) -> str:
    if isinstance(part, str):
        return part
    if isinstance(part, dict):
        text = part.get('text')
        if isinstance(text, str):
            return text
    return ''


def _content_part_is_image(part) -> bool:
    """Detect multimodal image content parts.

    Open WebUI / OpenAI-compatible clients send image content as list items of
    type ``image_url`` (with ``image_url.url`` = data-URL), some clients use
    ``image`` (Ollama-style base64) or Claude-style ``input_image``. A dict that
    carries one of those types — or a bare ``image`` field — is treated as an
    image part and preserved so it reaches the model.
    """
    if not isinstance(part, dict):
        return False
    ptype = part.get('type')
    if isinstance(ptype, str) and ptype in _IMAGE_TYPES:
        return True
    if ptype is None and 'image' in part:
        return True
    return False


def _normalize_message_content(content) -> str | list[dict]:
    """Normalize a message's ``content`` for downstream providers.

    Legacy behaviour: a list of content parts is flattened to a plain string of
    its text segments (so prompt-based providers and audit logging get text).

    Multimodal (vision) behaviour: if the list contains image parts, they are
    preserved alongside the text so image analysis reaches the model via the
    OpenAI SDK (which forwards ``image_url`` parts to the upstream API). Returns
    a content list in that case; a plain string otherwise.
    """
    if isinstance(content, str):
        return content
    if content is None:
        return ''
    if isinstance(content, list):
        text_parts: list[str] = []
        image_parts: list[dict] = []
        for part in content:
            if _content_part_is_image(part):
                image_parts.append(part)
            else:
                text = _content_part_text(part)
                if text:
                    text_parts.append(text)
        if not image_parts:
            return '\n'.join(text_parts)
        parts: list[dict] = []
        if text_parts:
            parts.append({'type': 'text', 'text': '\n'.join(text_parts)})
        parts.extend(image_parts)
        return parts
    return str(content)


def _normalize_messages(messages: list) -> list:
    normalized = []
    for message in messages:
        if not isinstance(message, dict):
            normalized.append(message)
            continue
        item = dict(message)
        item['content'] = _normalize_message_content(item.get('content'))
        normalized.append(item)
    return normalized


def _omlx_request_metadata(body: dict) -> dict:
    """Return oMLX-safe request diagnostics without retaining content values."""
    messages = body.get('messages') if isinstance(body.get('messages'), list) else []
    return {
        'request_keys': sorted(str(key) for key in body),
        'message_count': len(messages),
        'message_roles': [str(message.get('role', '')) if isinstance(message, dict) else type(message).__name__
                          for message in messages],
        'message_content_types': [type(message.get('content')).__name__ if isinstance(message, dict)
                                  else type(message).__name__ for message in messages],
        'message_content_lengths': [len(message.get('content')) if isinstance(message, dict)
                                    and hasattr(message.get('content'), '__len__') else None for message in messages],
        'stream': body.get('stream') is True,
        'max_tokens_type': type(body.get('max_tokens')).__name__,
        'max_completion_tokens_type': type(body.get('max_completion_tokens')).__name__,
        'tool_count': len(body.get('tools')) if isinstance(body.get('tools'), list) else 0,
    }


# ─── Endpoints ────────────────────────────────────────────────────────────


@openai_bp.get('/v1/models')
@require_token
def list_models():
    """Return list of available models in OpenAI format."""
    try:
        user_id = _principal_user_id()
    except ValueError:
        return jsonify({'error': {'message': 'authenticated principal has no user_id',
                                   'type': 'invalid_request'}}), 401
    hidden = hidden_key_provider_rows(user_id)
    return jsonify({
        'object': 'list',
        'data': _available_model_rows(user_id),
        'hidden_providers': hidden,
        'availability_hint': availability_hint(hidden),
    })


@openai_bp.post('/v1/chat/completions')
@require_token
# @require_provider_access('provider')
def chat_completions():
    """OpenAI-compatible chat completion (streaming + non-streaming).

    Model format:  provider/model_name
    e.g. "zai/glm-4-flash", "ollama/qwen3.6:latest"
    """
    body = request.get_json(silent=True) or {}
    model = body.get('model', '')
    raw_messages = body.get('messages')
    stream = body.get('stream', False)
    tools = body.get('tools') if isinstance(body.get('tools'), list) else None

    if not model:
        return jsonify({'error': {'message': 'model is required', 'type': 'invalid_request'}}), 400
    if raw_messages is not None and not isinstance(raw_messages, list):
        return jsonify({'error': {'message': 'messages must be a list',
                                  'type': 'invalid_request'}}), 400
    messages = _normalize_messages(raw_messages or [])
    if not messages:
        return jsonify({'error': {'message': 'messages is required', 'type': 'invalid_request'}}), 400
    try:
        requested_max_tokens = body.get('max_completion_tokens')
        if requested_max_tokens is None:
            requested_max_tokens = body.get('max_tokens')
        max_tokens = parse_max_tokens(requested_max_tokens, default=4096)
    except ValueError as e:
        return jsonify({'error': {'message': str(e), 'type': 'invalid_request'}}), 400

    provider_id, model_name, origin_app = _parse_model(model)

    if _is_region_locked(provider_id, model_name):
        return jsonify({
            'error': {'message': f'Model region-locked: {model}', 'type': 'invalid_request'},
        }), 400

    if provider_id not in PROVIDER_REGISTRY:
        return jsonify({
            'error': {'message': f'Unknown provider: {provider_id}', 'type': 'invalid_request'},
        }), 400

    try:
        user_id = _principal_user_id()
    except ValueError:
        return jsonify({'error': {'message': 'authenticated principal has no user_id',
                                   'type': 'invalid_request'}}), 401

    try:
        result = dispatch(
            user_id=user_id,
            provider_id=provider_id,
            model=model_name,
            messages=messages,
            max_tokens=max_tokens,
            origin_app=origin_app,
            tools=tools,
        )
    except ProviderRequestError as e:
        if e.provider_id == 'omlx':
            logger.warning('oMLX rejected request metadata: %s', _omlx_request_metadata(body))
        return jsonify({
            'error': {'message': str(e), 'type': 'invalid_request'},
        }), e.status_code
    except ProviderUnavailableError as e:
        logger.warning(f'v1/chat/completions provider unavailable: {e}')
        return jsonify({
            'error': {'message': str(e), 'type': 'service_unavailable'},
        }), 503
    except Exception as e:
        logger.exception(f'v1/chat/completions dispatch failed: {e}')
        return jsonify({
            'error': {'message': str(e), 'type': 'server_error'},
        }), 500

    result_data = result.get('result', {})
    # Aliases and fallbacks can serve a different model from the request.
    # Match the dispatcher's accounting priority and retain gateway prefixes.
    served_model = next((value for value in (
        result_data.get('balance_failover_model'), result_data.get('model'),
        result.get('model'),
    ) if isinstance(value, str) and value.strip()), None)
    response_model = model
    if served_model is not None:
        served_provider = result.get('via') or provider_id
        prefix = f'{served_provider}/'
        response_model = served_model if served_model.startswith(prefix) else prefix + served_model
    text = _extract_response_text(result_data)
    finish_reason = _openai_finish_reason(result_data)
    tool_calls = _openai_tool_calls(result_data)

    usage = result_data.get('usage', {})
    openai_usage = {
        'prompt_tokens': usage.get('input_tokens', 0) or 0,
        'completion_tokens': usage.get('output_tokens', 0) or 0,
        'total_tokens': (usage.get('input_tokens', 0) or 0) + (usage.get('output_tokens', 0) or 0),
    }

    if stream:
        def generate():
            # Role chunk (empty content, signals start)
            chunk = _openai_stream_chunk(response_model, '')
            yield f'data: {json.dumps(chunk)}\n\n'

            # Content chunk (full response — backend is sync)
            if text:
                content_chunk = _openai_stream_chunk(response_model, text)
                yield f'data: {json.dumps(content_chunk)}\n\n'

            # Tool call chunks — one per call with incremental index
            # required by strict OpenAI-compatible parsers
            if tool_calls:
                for index, call in enumerate(tool_calls):
                    delta_call = dict(call)
                    delta_call['index'] = index
                    tool_chunk = _openai_stream_chunk(
                        response_model, tool_calls=[delta_call],
                    )
                    yield f'data: {json.dumps(tool_chunk)}\n\n'

            # Final chunk with usage
            finish = _openai_stream_chunk(response_model, '', finish_reason=finish_reason)
            finish['usage'] = openai_usage
            yield f'data: {json.dumps(finish)}\n\n'

            yield 'data: [DONE]\n\n'

        return Response(
            stream_with_context(generate()),
            mimetype='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'X-Accel-Buffering': 'no',
            },
        )

    message = {'role': 'assistant', 'content': text}
    if tool_calls:
        message['tool_calls'] = tool_calls

    # Non-streaming response
    return jsonify({
        'id': f'chatcmpl-{uuid.uuid4().hex[:12]}',
        'object': 'chat.completion',
        'created': int(time.time()),
        'model': response_model,
        'choices': [{
            'index': 0,
            'message': message,
            'finish_reason': finish_reason,
        }],
        'usage': openai_usage,
    })
