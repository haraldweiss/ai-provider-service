"""Provider-Factory: erstellt Clients basierend auf provider_id + Config."""

from __future__ import annotations
from typing import Optional
from providers.base import BaseClient
from config import Config


PROVIDER_REGISTRY = {
    'claude': {
        'name': 'Claude (Anthropic)',
        'system': True,
        'requires': [],
        'optional': ['api_key'],
        'personal_api_key': True,
    },
    'ollama': {
        'name': 'Ollama (lokal)',
        'system': True,
        'requires': [],
        'optional': [],
        'personal_api_key': False,
    },
    'omlx': {
        'name': 'oMLX (MacBook)',
        'system': True,
        'requires': [],
        'optional': ['api_key', 'api_endpoint'],
        'personal_api_key': False,
    },
    'openai': {
        'name': 'ChatGPT / OpenAI',
        'system': False,
        'requires': ['api_key'],
        'optional': ['organization_id'],
        'personal_api_key': True,
    },
    'mammouth': {
        'name': 'Mammouth',
        'system': False,
        'requires': ['api_endpoint'],
        'optional': [],
        'personal_api_key': False,
    },
    'custom': {
        'name': 'Custom OpenAI-compatible Endpoint',
        'system': False,
        'requires': ['api_endpoint'],
        'optional': ['api_key', 'name'],
        'personal_api_key': False,
    },
    'opencode': {
        'name': 'opencode.ai (Zen)',
        'system': True,
        'requires': [],
        'optional': ['api_key', 'api_endpoint'],
        'personal_api_key': True,
    },
    'opencode_go': {
        'name': 'opencode.ai (Go)',
        'system': True,
        'requires': [],
        'optional': ['api_key', 'api_endpoint'],
        'personal_api_key': True,
    },
    'zai': {
        'name': 'z.ai (GLM)',
        'system': True,
        'requires': [],
        'optional': ['api_key', 'api_endpoint'],
        'personal_api_key': True,
    },
    'ollama_cloud': {
        'name': 'Ollama Cloud',
        'system': False,
        'requires': ['api_key'],
        'optional': ['api_endpoint'],
        'personal_api_key': True,
    },
    'openrouter': {
        'name': 'OpenRouter',
        'system': True,
        'requires': [],
        'optional': ['api_key', 'api_endpoint'],
        'personal_api_key': True,
    },
    'cline': {
        'name': 'Cline (api.cline.bot)',
        'system': False,
        'requires': ['api_key'],
        'optional': ['api_endpoint'],
        'personal_api_key': True,
    },
}


# Bind the advertised registry at process startup; changing this needs recreation.
if not Config.CLINE_ENABLED:
    PROVIDER_REGISTRY.pop('cline', None)
if not Config.OMLX_ENABLED:
    PROVIDER_REGISTRY.pop('omlx', None)


def provider_supports_personal_key(provider_id: str) -> bool:
    return bool(PROVIDER_REGISTRY.get(provider_id, {}).get('personal_api_key'))


def get_client(provider_id: str, config: Optional[dict] = None) -> BaseClient:
    """Erstellt einen Client für den angegebenen Provider.

    `config` enthält die provider-spezifischen Felder (api_key, api_endpoint, ...).
    Für System-Provider (Claude, Ollama) wird Config aus Environment gezogen.
    """
    if provider_id == 'cline' and not Config.CLINE_ENABLED:
        raise ValueError('Cline provider is disabled')
    if provider_id == 'omlx' and not Config.OMLX_ENABLED:
        raise ValueError('oMLX provider is disabled')
    config = config or {}

    if provider_id == 'claude':
        from providers.claude import ClaudeClient
        return ClaudeClient(config)
    if provider_id == 'ollama':
        from providers.ollama import OllamaClient
        return OllamaClient(config)
    if provider_id == 'omlx':
        from providers.omlx import OmlxClient
        return OmlxClient(config)
    if provider_id == 'openai':
        from providers.openai_client import OpenAIClient
        return OpenAIClient(config)
    if provider_id == 'mammouth':
        from providers.mammouth import MammouthClient
        return MammouthClient(config)
    if provider_id == 'custom':
        from providers.custom import CustomClient
        return CustomClient(config)
    if provider_id == 'opencode':
        from providers.opencode import OpencodeClient
        return OpencodeClient(config)
    if provider_id == 'opencode_go':
        from providers.opencode import OpencodeGoClient
        return OpencodeGoClient(config)
    if provider_id == 'zai':
        from providers.zai import ZaiClient
        return ZaiClient(config)
    if provider_id == 'ollama_cloud':
        from providers.ollama_cloud import OllamaCloudClient
        return OllamaCloudClient(config)
    if provider_id == 'openrouter':
        from providers.openrouter import OpenRouterClient
        return OpenRouterClient(config)
    if provider_id == 'cline':
        from providers.cline import ClineClient
        return ClineClient(config)

    raise ValueError(f"Unbekannter Provider: {provider_id}")


def list_provider_ids() -> list[str]:
    return list(PROVIDER_REGISTRY.keys())
