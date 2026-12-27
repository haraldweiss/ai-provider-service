"""Service-Konfiguration aus Umgebungsvariablen."""

import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    HOST = os.getenv('HOST', '127.0.0.1')
    PORT = int(os.getenv('PORT', '8767'))

    # Advertised service version — used for /health, the index endpoint and
    # outbound User-Agent headers (opencode Go requires clients to identify
    # themselves with their own user agent, not a generic SDK name).
    SERVICE_VERSION = os.getenv('SERVICE_VERSION', '0.1.0')

    MASTER_KEY = os.getenv('MASTER_KEY', '')
    SERVICE_TOKEN = os.getenv('SERVICE_TOKEN', '')

    ALLOWED_ORIGINS = [
        o.strip() for o in os.getenv('ALLOWED_ORIGINS', '').split(',') if o.strip()
    ]

    ANTHROPIC_API_KEY = os.getenv('ANTHROPIC_API_KEY', '')
    OLLAMA_URL = os.getenv('OLLAMA_URL', 'http://127.0.0.1:11434')
    OLLAMA_URLS = os.getenv('OLLAMA_URLS', '')
    # Dormant backend; retain credentials and endpoint for explicit reactivation.
    OMLX_ENABLED = os.getenv('OMLX_ENABLED', 'false').lower() == 'true'
    OMLX_BASE_URL = os.getenv('OMLX_BASE_URL', 'http://host.docker.internal:11442/v1')
    OMLX_API_KEY = os.getenv('OMLX_API_KEY', '')

    DATABASE_URL = os.getenv('DATABASE_URL', 'sqlite:///storage.db')

    QUEUE_TTL_HOURS = int(os.getenv('QUEUE_TTL_HOURS', '24'))
    HEALTH_CHECK_INTERVAL_SEC = int(os.getenv('HEALTH_CHECK_INTERVAL_SEC', '30'))
    QUEUE_DRAIN_INTERVAL_SEC = int(os.getenv('QUEUE_DRAIN_INTERVAL_SEC', '60'))
    # TTL für den /v1/models-Async-Cache (model_cache.py). Der Worker refresht
    # gecachte User in diesem Intervall im Hintergrund.
    MODEL_CACHE_TTL_SEC = int(os.getenv('MODEL_CACHE_TTL_SEC', '60'))

    SQLALCHEMY_DATABASE_URI = DATABASE_URL
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # SQLite sees concurrent writers (gunicorn workers + the health/queue worker
    # + the eval run thread): without a busy timeout the loser of a write race
    # drops its row with "database is locked". WAL + the 30 s busy timeout are
    # configured by database.configure_sqlite_engine()/sqlite_startup().
    if DATABASE_URL.startswith('sqlite'):
        SQLALCHEMY_ENGINE_OPTIONS = {
            'pool_pre_ping': True,
            'connect_args': {'timeout': 30},
        }

    # Access control (provider gating)
    ADMIN_TOKEN = os.getenv('ADMIN_TOKEN', '')
    ADMIN_PASSWORD = os.getenv('ADMIN_PASSWORD', '')
    ADMIN_USER_ID = os.getenv('ADMIN_USER_ID', 'harald')
    UNGATED_PROVIDERS = set(
        p.strip() for p in (os.getenv('UNGATED_PROVIDERS') or 'ollama').split(',') if p.strip()
    )
    GATE_ENABLED = os.getenv('GATE_ENABLED', 'false').lower() == 'true'

    # opencode.ai provider
    OPENCODE_BASE_URL = os.getenv('OPENCODE_BASE_URL', 'https://opencode.ai/zen/v1')
    OPENCODE_API_KEY = os.getenv('OPENCODE_API_KEY', '')

    # opencode.ai Go plan — subscription-backed OpenAI-compatible endpoint.
    # Distinct from the Zen/Console key above: Go serves the plan's model
    # catalog (paid models included) and the x-opencode-session header stays
    # mandatory for third-party clients (upstream answers 400 MissingSessionID
    # without it; re-verified 2026-11-18 — AGENTS §3.12).
    #
    # Never point Go traffic at the generic /inference/openai/v1 base shown on
    # the Console "Inference API" page: that route is pay-as-you-go and bills
    # the workspace balance (402 Insufficient balance when empty), while
    # /inference/go/* is covered by the Go subscription. The generic
    # /inference/v1/models list is likewise not the Go model list.
    #
    # OpenCode v2 documents two separate application-facing bases for Go (the
    # "Endpoints" table in /v2/docs/console/go): chat lives under
    # /inference/go/openai/v1, the model list at /inference/go/v1/models — they
    # are not siblings, hence the second setting. The older /zen/go/v1 route
    # (used by the OpenCode app itself) serves both and still works; override
    # both vars to use it instead.
    #
    # An empty allowlist means the server key is open to all users, matching
    # how `opencode` was funded before; set
    # OPENCODE_GO_SERVER_KEY_ALLOWED_USERS to restrict a shared Go plan.
    OPENCODE_GO_BASE_URL = os.getenv(
        'OPENCODE_GO_BASE_URL', 'https://opencode.ai/inference/go/openai/v1')
    OPENCODE_GO_MODELS_BASE_URL = os.getenv(
        'OPENCODE_GO_MODELS_BASE_URL', 'https://opencode.ai/inference/go/v1')
    OPENCODE_GO_API_KEY = os.getenv('OPENCODE_GO_API_KEY', '')
    OPENCODE_GO_SERVER_KEY_ALLOWED_USERS = os.getenv('OPENCODE_GO_SERVER_KEY_ALLOWED_USERS', '')

    # z.ai (Zhipu / GLM) provider — OpenAI-compatible endpoint.
    # The central ZAI_API_KEY is restricted to the owner (see
    # ZAI_SERVER_KEY_ALLOWED_USERS); all other users must configure their own
    # key. Leave the allowlist empty to default to ADMIN_USER_ID only.
    ZAI_BASE_URL = os.getenv('ZAI_BASE_URL', 'https://api.z.ai/api/paas/v4')
    ZAI_API_KEY = os.getenv('ZAI_API_KEY', '')
    ZAI_SERVER_KEY_ALLOWED_USERS = os.getenv('ZAI_SERVER_KEY_ALLOWED_USERS', '')

    # openrouter.ai provider — OpenAI-compatible endpoint
    OPENROUTER_BASE_URL = os.getenv('OPENROUTER_BASE_URL', 'https://openrouter.ai/api/v1')
    OPENROUTER_API_KEY = os.getenv('OPENROUTER_API_KEY', '')

    # Cline provider — OpenAI-compatible hosted gateway (https://api.cline.bot).
    # Cline has no shared server key: each user configures their own Bearer
    # API key via ProviderConfig. The base URL is overridable for self-hosted
    # or proxied Cline-compatible endpoints.
    # Hosted Cline is winding down; opt in only after a new account review.
    CLINE_ENABLED = os.getenv('CLINE_ENABLED', 'false').lower() == 'true'
    CLINE_BASE_URL = os.getenv('CLINE_BASE_URL', 'https://api.cline.bot/api/v1')
    CLINE_API_KEY = os.getenv('CLINE_API_KEY', '')

    # Claude model list (comma-separated, overrides static KNOWN_MODELS)
    CLAUDE_MODEL_LIST = os.getenv('CLAUDE_MODEL_LIST', '')

    # Flask sessions (admin UI cookie)
    SECRET_KEY = os.getenv('SECRET_KEY', '')
    # Email notifications (admin alerts)
    SMTP_HOST = os.getenv('SMTP_HOST', '')
    SMTP_PORT = int(os.getenv('SMTP_PORT', '587'))
    SMTP_USER = os.getenv('SMTP_USER', '')
    SMTP_PASSWORD = os.getenv('SMTP_PASSWORD', '')
    SMTP_FROM = os.getenv('SMTP_FROM', '')
    SMTP_TLS = os.getenv('SMTP_TLS', 'true').lower() == 'true'
    ADMIN_EMAIL = os.getenv('ADMIN_EMAIL', '')
    NOTIFY_ON_GRANT_REQUEST = os.getenv('NOTIFY_ON_GRANT_REQUEST', 'true').lower() == 'true'
    NOTIFY_ON_USER_REGISTER = os.getenv('NOTIFY_ON_USER_REGISTER', 'true').lower() == 'true'


    # Admin UI auto-auth via X-Forwarded-User (set by Apache Basic Auth).
    # Must be explicitly enabled.  The source address must also be in the
    # explicit proxy allowlist; Docker delivers host-Apache traffic via its
    # bridge gateway rather than as loopback inside the container.
    TRUST_FORWARDED_USER = os.getenv('TRUST_FORWARDED_USER', 'false').lower() == 'true'
    TRUSTED_PROXY_IPS = {
        address.strip()
        for address in os.getenv('TRUSTED_PROXY_IPS', '127.0.0.1,::1').split(',')
        if address.strip()
    }

    # Markdown memory (Phase 1)
    VAULT_PATH = os.getenv('VAULT_PATH', os.path.join(os.path.dirname(__file__), 'vault'))
    MEMORY_ENABLED = os.getenv('MEMORY_ENABLED', 'false').lower() == 'true'
    SUMMARY_PROFILE = os.getenv('SUMMARY_PROFILE', 'cheap-first')
    SUMMARY_MAX_NOTES_PER_DAY = int(os.getenv('SUMMARY_MAX_NOTES_PER_DAY', '200'))
    MEMORY_FREE_MODELS = [
        m.strip() for m in os.getenv('MEMORY_FREE_MODELS', '').split(',') if m.strip()
    ]

    # Provider documentation watcher (`flask check-provider-docs`, daily cron).
    # Snapshots the rule-relevant lines of the provider docs so a change in
    # required headers / free-tier policy is reported. Defaults next to the
    # vault (i.e. /app/data in the container) so it survives image rebuilds.
    PROVIDER_DOCS_SNAPSHOT = os.getenv(
        'PROVIDER_DOCS_SNAPSHOT',
        os.path.join(os.path.dirname(VAULT_PATH), 'provider_docs_snapshot.json'),
    )
    PROVIDER_DOCS_NOTIFY_EMAIL = os.getenv(
        'PROVIDER_DOCS_NOTIFY_EMAIL', 'harald.weiss@wolfinisoftware.de')

    # LLM judge for the evaluation runner. The previous default (Zen
    # `big-pickle`) stopped working when OpenCode invalidated the Console key
    # with its 2026-10-17 breach response — see AGENTS §7.
    EVAL_JUDGE_PROVIDER = os.getenv('EVAL_JUDGE_PROVIDER', 'opencode_go')
    EVAL_JUDGE_MODEL = os.getenv('EVAL_JUDGE_MODEL', 'deepseek-v4.1-flash')
    EVAL_REQUEST_DELAY = os.getenv('EVAL_REQUEST_DELAY', '2.5')  # seconds between requests (rate limit protection)
    # Cap applied by the HTTP path (POST /eval/run) when the caller does not pass
    # max_models. Without it a single request would evaluate every advertised
    # model (hundreds) at EVAL_REQUEST_DELAY each — run 363e1cf2 did exactly
    # that and never finished.
    EVAL_MAX_MODELS = os.getenv('EVAL_MAX_MODELS', '10')
    # A run that is still 'pending'/'running' after this many hours is treated as
    # abandoned (worker died / container was recreated) and marked 'failed' by
    # reap_stale_runs(), so the Hub tile never shows a permanent "running".
    EVAL_STALE_HOURS = os.getenv('EVAL_STALE_HOURS', '3')

    # Region-locked model exclusion — comma-separated entries. Each entry may
    # be a bare model prefix (applies to every provider) or a `provider/prefix`
    # pair (applies only to that provider). Hidden from /v1/models and blocked
    # from dispatch. Default excludes the z.ai (Zhipu) China-hosted endpoint
    # models; GLM models served via global gateways (opencode/openrouter)
    # remain available. Set EXCLUDE_REGION_LOCKED_MODELS= to disable.
    EXCLUDE_REGION_LOCKED_MODELS = [
        m.strip() for m in os.getenv('EXCLUDE_REGION_LOCKED_MODELS',
            'zai/glm-5,zai/glm-4.7,zai/glm-4.6,zai/glm-4.5,zai/glm-4-32b,'
            'zai/glm-5v,zai/glm-4.6v,zai/glm-4.5v,zai/glm-ocr').split(',') if m.strip()
    ]

    @classmethod
    def validate(cls):
        missing = []
        if not cls.MASTER_KEY:
            missing.append('MASTER_KEY')
        if not cls.SERVICE_TOKEN:
            missing.append('SERVICE_TOKEN')
        if missing:
            raise RuntimeError(
                f"Pflicht-Env-Vars fehlen: {', '.join(missing)}. "
                "Siehe .env.example"
            )
