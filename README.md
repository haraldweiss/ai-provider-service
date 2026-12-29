# ai-provider-service

Multi-Provider AI-Gateway mit Fallback-Routing und Queue-Persistenz für lokale Provider (Ollama).

**Eine Provider-Verwaltung für alle Apps.** Statt jeder Konsumenten-App
(Bewerbungstracker, loganonymizer, …) eigene API-Key-Verwaltung + CORS-Handling
zu geben, läuft dieser Service einmal zentral und alle Apps fragen ihn an.

Open WebUI nutzt dieses Gateway direkt über die OpenAI-kompatible `/v1`-API.
Der frühere LiteLLM-/Postgres-Stack ist stillgelegt; die zugehörigen Quadlets
sind nur noch [nicht installierbare Archivbeispiele](deploy/open-webui/README.md).
Die aktuelle Open-WebUI-Betriebsanleitung ist dort verlinkt.

## Branch protection and Dependabot

Verified 2026-12-29: active [ruleset 16773690](https://github.com/haraldweiss/ai-provider-service/rules/16773690)
targets only `refs/heads/main`, preventing deletion and non-fast-forward pushes.
It has no bypass actors. Dependabot update branches are outside that scope, so
their automatic rebases do not require a ruleset exception or global bot bypass.
The pip and GitHub Actions update configurations do not disable rebasing.
This verifies the configured rules; no live bot rebase was triggered by the audit.

## Features

- **Provider integrations** (Cline and oMLX disabled by default; see notes below): Claude, Ollama, oMLX, OpenAI, Mammouth, Custom (OpenAI-kompatibel), opencode.ai (Zen), opencode.ai (Go), z.ai (GLM), Cline (api.cline.bot)
- **Provider App Attribution Headers**: Alle Provider-Clients senden App-Identifikations-Header für Rankings, Tracking und Compliance (siehe Abschnitt "Provider App Attribution Headers" unten)
- **Region-Lock Filter**: China-only z.ai Endpoint (`zai/glm-*`) wird per Default von `/v1/models` ausgeschlossen und blockt direkte Dispatch-Calls. GLM-Modelle via globale Gateways (opencode, cline, ollama) bleiben verfügbar. Konfigurierbar via `EXCLUDE_REGION_LOCKED_MODELS` Env-Var.
- **Server-Key-Allowlist** für zentrale Provider-Keys (Claude, z.ai): der zentrale Key ist nur für gelistete User nutzbar; z.ai ist per Default auf `ADMIN_USER_ID` beschränkt — alle anderen brauchen einen eigenen Key (auch für die kostenlosen GLM-Flash-Modelle)
- **Per-User-Konfiguration** mit Fernet-verschlüsselten API-Keys
- **Fallback-Provider**: bei Nicht-Erreichbarkeit automatisch auf z.B. Claude umschalten
  - **Network-Errors** (Timeout, ConnectionError) → sofortiger Fallback
  - **HTTP 429/402** (Rate Limit / Insufficient Balance) → Fallback auf nächsten verfügbaren Provider
  - **HTTP 400/422** (Bad Request) → kein Fallback (request-spezifischer Fehler, würde überall scheitern)
- **Queue-Persistenz**: bei Ollama-Ausfall werden Requests in SQLite gequeued und automatisch nachgearbeitet, sobald Ollama wieder online ist; abgelaufene Einträge — auch hängengebliebene `processing`-Zeilen — schließt der periodische Sweep als `expired` (siehe Abschnitt *Queue*)
- **Health-Filtering**: `/v1/models` zeigt nur Modelle tatsächlich erreichbarer Provider. Seit dem OpenCode-Breach 2026-10-17 ist der **Zen**-Provider (`opencode`, Console-Key wurde invalidiert + Free-Tier weiterhin app-locked) tot; Modelle liefert **`opencode_go`** (Go/Go-Plus-Abo, `OPENCODE_GO_API_KEY`), dessen Chat-Katalog gelistet wird. Die alten Zen-Free-Modelle bleiben versteckt (`OPENCODE_ADVERTISE_FREE_MODELS=1` stellt das alte Verhalten wieder her, sobald upstream den Lock aufhebt)
- **Async Model Cache**: Die `/v1/models`-Liste wird pro User gecacht (TTL `MODEL_CACHE_TTL_SEC`, Default 60s). Der Background-Worker refresht gecachte User bei halber TTL proaktiv; Health-Transitions (Provider up↔down) invalidieren sofort. Erster Request eines Users baut die Liste synchron (Cold-Miss) — danach bedient der Cache, ohne dass Requests auf Provider-`get_models()`-HTTP-Calls warten.
- **Health-Monitoring**: Background-Worker pollt alle Provider regelmäßig
- **Image Generation**: OpenAI-kompatible `/v1/images/generations` via OpenRouter
- **Vision (Multimodal)**: `/v1/chat/completions` forwards `image_url`/`image`/`input_image` content parts to the model — attach an image and pick a vision-capable model to analyze it. Verified working: `openrouter/nvidia/nemotron-nano-12b-v2-vl:free` (correctly described a test image). Note: `cline/qwen/qwen3-vl-8b-instruct` returns empty content / intermittent 500 once the image is forwarded (api.cline.bot upstream limitation, not this service). Text-only messages keep the legacy string form.
- **Grant-Request Workflow**: User können Provider-Zugriff selbst beantragen, Admins reviewen via `/admin/grant-requests`
- **CORS-Handling** zentral (für Browser-direkt-Aufrufe)
- **Bearer-Token-Auth** für Konsumenten-Apps

## Provider App Attribution Headers

Alle Provider-Clients senden App-Identifikations-Header an die Provider-APIs. Dies ermöglicht:
- **Rankings & Visibility**: Unsere App erscheint in Provider-Leaderboards (OpenRouter, Cline)
- **Usage Tracking**: Provider können unseren Traffic besser identifizieren und unterstützen
- **Compliance**: Manche Provider erfordern Identifikation für bestimmte Access-Tiers
- **Debugging**: Erleichtert Troubleshooting mit Provider-Support

### Implementierte Headers nach Provider

| Provider | Header | Status |
|----------|--------|--------|
| **OpenCode (Zen + Go)** | `User-Agent: ai-provider-service/<version>`<br>`x-opencode-session: <stable per-conversation id>` | **Pflicht** für Fremd-Clients (ohne den Header antwortet Go mit `400 MissingSessionID`, erneut verifiziert 2026-11-18; am 2026-10-18 war es HTTP 500) |
| **Cline** | `HTTP-Referer: https://ai-provider-service.wolfinisoftware.de`<br>`X-Title: ai-provider-service`<br>`X-Task-ID: <uuid>` (nur Chat) | Optional (empfohlen) |
| **OpenRouter** | `HTTP-Referer: https://ai-provider-service.wolfinisoftware.de`<br>`X-OpenRouter-Title: ai-provider-service`<br>`X-OpenRouter-Categories: general-chat` | Optional (empfohlen) |
| **OpenAI** | `X-Client-Request-Id: <uuid>` | Optional (Request-Tracking) |
| **Anthropic/Claude** | Keine (Erkennung via System-Prompt-Analyse) | N/A |
| **Z.AI** | Keine dokumentiert | N/A |
| **Ollama/oMLX** | N/A (lokale Provider) | N/A |

### OpenCode (Pflicht für Fremd-Clients)

OpenCode Go erfordert pro Chat-Request einen `x-opencode-session` Header. Laut
Doku muss der Wert eine **stabile Session-ID pro Konversation** sein (Routing +
Prompt-Cache-Affinität), kein globaler Konstante — außerdem muss sich der Client
mit einem **eigenen User-Agent** identifizieren (nicht der generische OpenAI-SDK-Name).

Go erkennt auch die nativen Session-Header bestimmter validierter Clients
(Claude Code, Codex und ZCode). Der aktuelle Hinweis „no longer necessary to
send that specific header" steht beim **ZCode**-Eintrag; er hebt die allgemeine
Session-Anforderung nicht auf. Dieses Gateway sendet weiterhin seinen eigenen
`x-opencode-session`-Header. Der letzte Live-Test ohne diesen Header am
2026-11-18 ergab `400 MissingSessionID`.

**Base-URL-Falle:** Die Console-Doku zeigt unter *Inference API* die generischen
Familien-Basen (`/inference/openai/v1/chat/completions`, `…/responses`,
`/inference/anthropic/v1/messages`, `/inference/google/…`) und eine
Modellliste unter `/inference/v1/models`. Diese generische Basis ist
**Pay-as-you-go** und belastet das Workspace-Guthaben (`402 Insufficient
balance`, wenn es leer ist). Go-Traffic bleibt deshalb auf
`/inference/go/openai/v1` (Chat) und `/inference/go/v1/models` (Modellliste) —
diese Routen sind vom Abo gedeckt. Console übersetzt die Modell-Familien, daher
laufen auch Claude-/Qwen-/Gemini-Modelle über die OpenAI-Chat-Route (live
verifiziert 2026-11-18); GPT-Modelle brauchen `max_tokens >= 16`, weil sie auf
`max_output_tokens` der Responses-API abgebildet werden.

**Implementierung** (`providers/opencode.py`):
```python
# Client-weit: eigener User-Agent statt SDK-Default
self.client = OpenAI(
    api_key=api_key,
    base_url=base_url,
    default_headers={'User-Agent': f'ai-provider-service/{Config.SERVICE_VERSION}'},
)

# Pro Chat-Request: stabile ID aus dem Konversations-Präfix (System + erste User-Turn)
extra_headers = {'x-opencode-session': _conversation_session_id(messages)}
self.client.chat.completions.create(..., extra_headers=extra_headers)
```

### Cline (Optional)

Cline akzeptiert `HTTP-Referer` und `X-Title` für App-Attribution in Rankings sowie
ein optionales `X-Task-ID` (eindeutige Task-ID, nur für Chat-Requests).

**Implementierung** (`providers/cline.py`):
```python
headers = {
    'Authorization': f'Bearer {api_key}',
    'HTTP-Referer': 'https://ai-provider-service.wolfinisoftware.de',
    'X-Title': 'ai-provider-service',
    'X-Task-ID': str(uuid.uuid4()),  # nur bei /chat/completions
}
```

### OpenRouter (Optional)

OpenRouter bietet umfangreiche App-Attribution für Rankings und Analytics.

**Implementierung** (`providers/openrouter.py`):
```python
self.client = OpenAI(
    api_key=api_key,
    base_url=base_url,
    default_headers={
        'HTTP-Referer': 'https://ai-provider-service.wolfinisoftware.de',
        'X-OpenRouter-Title': 'ai-provider-service',
        'X-OpenRouter-Categories': 'general-chat'
    }
)
```

**App-Seite**: `https://openrouter.ai/apps?url=ai-provider-service.wolfinisoftware.de`

**Dokumentationsreview (2026-11-20):** Der Quickstart zeigt jetzt bevorzugt
`/responses`; `/chat/completions` und das OpenAI-SDK bleiben unterstützt.
Unser Chat-Adapter behält daher seine bestehende API. Bearer-Authentifizierung
und App-Header entsprechen weiterhin der aktuellen Dokumentation.

**Dokumentationsreview (2026-12-16):** OpenRouters `~author/family-latest`-Aliase
verfolgen neue Releases; Provider- und Datenrichtlinien können eine ältere
Version auswählen. Für reproduzierbare Ergebnisse eine konkrete Modell-ID
pinnen. Die OpenAI-kompatible Gateway-Antwort meldet im Feld `model` jetzt das
tatsächlich bediente Modell mit Gateway-Providerpräfix, auch in allen SSE-Chunks
und nach einem Fallback (z. B. `openrouter/openai/<konkrete-version>`).
Priorität: Balance-Failover-Modell, Upstream-Modell, vom Dispatcher gewähltes
Modell; ohne diese Angaben bleibt die angefragte ID erhalten. Der Alias wird
unverändert an den Provider gesendet. Aliase sind keine Zusage kostenloser
Inferenz; der Free-only-Zugang bleibt auf bestätigte kostenlose Katalogeinträge
beschränkt. Quellen: [Quickstart](https://openrouter.ai/docs/quickstart.md),
[Latest Model Resolution](https://openrouter.ai/docs/guides/features/latest-resolution.md).

**Dokumentationsreview (2026-11-24):** `X-OpenRouter-Categories` akzeptiert nur
die dokumentierten Marketplace-Werte (`cli-agent`, `general-chat`,
`cloud-agent`, …); unbekannte Werte werden **stillschweigend verworfen**, ein
früheres `ai-gateway` war also wirkungslos. Der Client sendet jetzt
`general-chat`. Außerdem filtert `/v1/models` auf Modelle, die den Endpoint
`/api/v1/chat/completions` bedienen — der Katalog enthält u. a. `:batch`-Varianten,
die nur die asynchrone Batch-API sprechen und für Chat-Clients unbrauchbar sind.
Ein HTTP-200 mit `choices[].error` oder `finish_reason="error"` wird nicht mehr
zur leeren Antwort, sondern als Upstream-Fehler behandelt (Fallback greift).
Auch Free-Inferenz braucht einen gültigen OpenRouter-Key: Nutzer ohne eigenen
Key verwenden den konfigurierten Server-Key, keine anonyme Inferenz.

**Dokumentationsreview (2026-11-26):** Der heutige Quickstart-Alert ergänzt
einen Hinweis für Anthropic-SDK-/Claude-Code-Clients: Sie hängen selbst
`/v1/messages` an und brauchen deshalb `https://openrouter.ai/api` als Basis
([Integrationsanleitung](https://openrouter.ai/docs/cookbook/coding-agents/claude-code-integration)).
Unser OpenRouter-Adapter verwendet das **OpenAI-SDK** und behält
`OPENROUTER_BASE_URL=https://openrouter.ai/api/v1`; daraus entsteht korrekt
`/api/v1/chat/completions`. Der Hinweis gilt auch beim Aufruf von Claude-Modellen
nur für das verwendete Client-Protokoll, nicht für die Modellfamilie.
Keine Runtime-/Env-Änderung und kein Rebuild erforderlich.

Die Image-API bietet neuerdings `response_format=url`; `b64_json` bleibt der
Default. Unser Bridge-Endpoint fordert keine URLs an und liefert weiterhin
Data-URIs. Der Reasoning-Formatname `google-vertex-responses-v1` wurde in
`google-vertex-meta-responses-v1` umbenannt; unser Adapter vergleicht diese Werte
nicht. Daraus ergibt sich keine notwendige Runtime- oder Konfigurationsänderung.
Quellen: [Quickstart](https://openrouter.ai/docs/quickstart),
[API-Referenz](https://openrouter.ai/docs/api_reference/overview),
[Authentifizierung](https://openrouter.ai/docs/api_reference/authentication),
[Changelog](https://openrouter.ai/docs/changelog),
[Image-API](https://openrouter.ai/docs/api/api-reference/images/generate-an-image).

**Dokumentationsreview (2026-12-09):** Die aktuellen Hinweise bestätigen die
bestehende Endpoint-Filterung für Text/Chat. Die Authentifizierungsänderung ist
ein Linkwechsel zur Management-Key-Dokumentation; Bearer-Authentifizierung und
der OpenAI-SDK-Basispfad bleiben korrekt. oMLX ergänzt einen optionalen HTTPS-
Listener (`--tls-port`, `--tls-cert`, `--tls-key`); der bestehende Loopback-
HTTP-Tunnel mit Bearer-Authentifizierung und `/v1` bleibt unterstützt. Keine
Änderung an Provider-Keys, Routing oder lokalen Serverparametern erforderlich.

### OpenAI (Optional)

OpenAI unterstützt `X-Client-Request-Id` für Request-Tracking und Debugging.

**Implementierung** (`providers/openai_client.py`):
```python
import uuid
headers = {
    'Authorization': f'Bearer {api_key}',
    'X-Client-Request-Id': str(uuid.uuid4())
}
```

### Neue Provider hinzufügen

Wenn du einen neuen Provider integrierst:
1. Prüfe die Provider-Dokumentation auf App-Attribution-Header
2. Falls unterstützt, füge die Header im Provider-Client hinzu
3. Verwende konsistente Werte: `https://ai-provider-service.wolfinisoftware.de` für URLs, `ai-provider-service` für Namen
4. Dokumentiere die Header in diesem README und in `AGENTS.md` §3.12

### Provider-Dokumentation überwachen

`scripts/check_provider_docs.py` läuft auf dem Host und nutzt dessen Sendmail.
Der Container enthält kein `/usr/sbin/sendmail`; den alten täglichen
`flask check-provider-docs`-Cron deshalb nicht für Benachrichtigungen verwenden.

Der Monitor prüft 10 aktive öffentliche Quellen für OpenCode Zen/Go, OpenAI,
Claude, OpenRouter, Z.AI und Ollama einschließlich Cloud-Authentifizierung.
oMLX ist inaktiv; seine Quellendefinition bleibt in `INACTIVE_SOURCES` erhalten.
Aktive Quellen und erwartete API-Merkmale stehen in `SOURCES`. Für Mammouth
und benutzerdefinierte Endpoints ist noch keine verifizierte API-Doku-Quelle
hinterlegt. Neue Provider mit öffentlicher API-Doku hier ergänzen.

Vier parallele Fetches mit je einem Transport-Retry lesen begrenzte Antworten;
Markdown-Absätze und HTML-Prosa bleiben über Zeilenumbrüche/Inline-Tags hinweg
vollständig. Header, Authentifizierung, Endpoints, Limits und Deprecations werden
verglichen. Markdown-Tabellen werden vor dem Vergleich normalisiert (Zell-Padding
und Breite der Trennzeilen), damit reine Formatierungs-Edits keine Mail auslösen;
Zellinhalte selbst bleiben verglichen. Die OpenCode-Preisseite muss zusätzlich
den produktiven Preisparser bestehen. Fehlende API-Merkmale, leere Regeln oder
Fetch-Fehler gelten als Monitorproblem; zuletzt gültige Regeln bleiben erhalten.

Host-Sendmail informiert `harald.weiss@wolfinisoftware.de` bei Änderungen,
neuen Problemen und Erholung. Gleiche Probleme und gesunde unveränderte Läufe
bleiben still. Eine fehlgeschlagene Mail-Übergabe erhält die alte Baseline für
den nächsten Versuch. Der erste gesunde Lauf legt die Baseline ohne Mail an.
Monitoring senkt das Risiko, kann Ausfälle aber nicht ausschließen: Anbieter
können unangekündigt ändern.
Es verändert keine Provider-Konfiguration, ruft keine bezahlten Completions auf
und deployed keine Reparaturen. Meldungen erfordern Review und Tests.

**Dokumentationsreview (2026-12-03):** Die sechs Meldungen vom 26. November bis
3. Dezember erfordern keine Runtime-Änderung. Ollama Cloud akzeptiert beim
gehosteten `/v1/messages` jetzt zusätzlich `x-api-key`; der native Gateway-Client
nutzt unverändert Bearer-Auth mit `/api/tags` und `/api/chat`.
Anthropics Developer-API-Key-/CLI-Erklärungen ändern den bestehenden SDK-Pfad
nicht; die Models API bleibt bei `after_id`/`before_id`. Für dieses Gateway
einen Workspace-gebundenen Claude-Key verwenden: ein organisationsweiter Key,
der mehrere Workspaces bedienen kann, benötigt zusätzlich eine explizite
Workspace-Auswahl, die der aktuelle Client nicht konfiguriert.
OpenCodes neue Anmeldeanleitung betrifft dessen eigene Oberfläche; API-Keys,
Go-Basen, eigener User-Agent und Session-Header bleiben gültig. **Beam
Contributor** benötigt wie Muse Spark Contributor die Workspace-Einstellung
„Allow paid endpoints that train on request data". Die Workspace-Einstellung wurde bei diesem Review nicht
geändert; ein Katalogeintrag allein belegt keine Berechtigung zur Inferenz.
Quellen: [Ollama-Authentifizierung](https://docs.ollama.com/api/authentication.md),
[Claude API](https://platform.claude.com/docs/en/api/overview.md),
[Claude Models API](https://platform.claude.com/docs/en/api/models/list.md),
[OpenCode Go](https://opencode.ai/docs/console/go/).

Der Host streamt den Collector mit `docker exec -i ai-provider python - --collect`
in den bestehenden Container. Keine Dateien im Container werden gepatcht, kein
Gateway-Neustart oder Image-Rebuild ist zur Installation nötig. Host benötigt
Python 3.9+, Docker und Sendmail. `--snapshot`, `--recipient` und `--container`
überschreiben die Defaults.

Installation auf oracle-vm aus dem committed Checkout:

```bash
sudo install -d -m 0755 /usr/local/libexec/ai-provider
sudo install -d -m 0700 /var/lib/ai-provider-monitor
sudo install -o root -g root -m 0644 scripts/check_provider_docs.py /usr/local/libexec/ai-provider/check_provider_docs.py
sudo install -o root -g root -m 0644 deploy/ai-provider-docs.logrotate /etc/logrotate.d/ai-provider-docs
sudo /usr/bin/timeout 600 /usr/bin/flock -n /run/lock/ai-provider-docs.lock /usr/bin/python3 /usr/local/libexec/ai-provider/check_provider_docs.py
# Nach erfolgreichem Erstlauf: Root-Crontab sicher sichern und nur den alten
# aktiven check-provider-docs-Eintrag entfernen; andere Jobs erhalten.
sudo install -o root -g root -m 0644 deploy/ai-provider-docs.cron /etc/cron.d/ai-provider-docs
sudo logrotate --debug /etc/logrotate.d/ai-provider-docs
```

**Installiert und geprüft am 2026-11-12** ([PR #63](https://github.com/haraldweiss/ai-provider-service/pull/63)):
Erstlauf und Wiederholung unter dem echten Cron-Kommando: 13 Quellen,
keine Fehler, keine Mail. Der alte tägliche Root-Cron wurde gesichert und
ersetzt; alle anderen Jobs sind erhalten. Gateway-Image `f6b42a4` unverändert.

Zeitplan: **00:17, 06:17, 12:17, 18:17 UTC**, mit `timeout 600` und
nicht überlappendem `flock`. Log: `/var/log/ai-provider-docs-check.log`,
14 tägliche Rotationen (0640). Snapshot:
`/var/lib/ai-provider-monitor/provider-docs.json` (0600 in root-only Verzeichnis).
Exit 0 = gesund; Exit 1 = Problem/fehlgeschlagener Check. Der eigenständige
OpenRouter-Modellmonitor um 02:00 UTC bleibt zusätzlich aktiv.

Der Legacy-CLI bleibt für manuelle OpenCode/Cline-Snapshots verfügbar
(`PROVIDER_DOCS_SNAPSHOT`, Default neben `VAULT_PATH`):
```bash
docker exec ai-provider flask check-provider-docs --no-notify
```
Dieser Befehl schreibt den Legacy-Snapshot, verschickt aber keine Mail.

`flask update-opencode-pricing` liest die Console-Preistabelle unter
`https://opencode.ai/docs/console/models/` und schreibt `pricing_overrides.json`.
Durchgestrichene Altpreise (`<del>`) werden ignoriert; Modell-IDs kommen aus der
Endpoint-Tabelle. Nur tatsächlich aufgeführte Free-Modelle werden übernommen.
Unvollständige oder unlesbare Preiszeilen brechen den Sync ab und erhalten die
vorhandene Override-Datei. Kontextstaffeln teilen weiterhin einen Eintrag pro
Modell; wie bisher gilt die zuletzt aufgeführte Staffel. Dies ist keine
kontextabhängige Preisberechnung. Die Regressionfixture
`tests/fixtures/opencode_console_models.html` enthält die Endpoint- und
Preistabellen vom 2026-11-12; Tests prüfen auch, dass eine fehlende ID-Tabelle
oder teilweise unlesbare Preise die vorhandene Override-Datei erhalten.
Die Console-Scraper sind seit 2026-11-12 mit Image `f6b42a4` auf oracle-vm
aktiv ([PR #61](https://github.com/haraldweiss/ai-provider-service/pull/61));
live geprüft: 92 Preis-IDs und alle vier Doku-Quellen, Gateway gesund.

### OpenCode Free-Tier (Stand 2026-09-23)

opencode.ai liefert die Free-Modelle nur noch an die OpenCode-App
(`403 FreeTierError: "OpenCode's free tier can only be used from within
OpenCode"`). Ein UA-Spoofing-Workaround (`opencode/latest`, `opencode/1.18.x`,
`opencode/latest/1.3.15/cli`, mit/ohne `x-opencode-client: cli`) wurde live
gegen **alle 9** Free-Modelle getestet und **funktioniert nicht** — daher
bleiben die Free-Modelle in `/v1/models` versteckt. Sobald upstream die Sperre
aufhebt, genügt `OPENCODE_ADVERTISE_FREE_MODELS=1`.

## Architektur

```
┌──────────────────┐         ┌────────────────────────┐
│  Bewerbungstracker│         │  loganonymizer (Browser)│
│   (VPS Backend)  │         │                        │
└─────────┬────────┘         └───────────┬────────────┘
          │                              │
          │  POST /chat                  │  POST /chat (CORS)
          ▼                              ▼
       ┌─────────────────────────────────────┐
       │       ai-provider-service           │
       │  ┌───────────────────────────────┐  │
       │  │ Dispatcher (sync/fallback/q)  │  │
       │  └──┬───────────┬───────────┬────┘  │
       │     │           │           │       │
       │   Claude     Ollama      OpenAI…    │
       └─────┼──────────┼───────────┼────────┘
             │          │           │
        api.anthropic   │       api.openai.com
                        │
              ┌─────────▼────────────┐
              │ Mac-Localhost (Reverse-SSH-Tunnel)
              │ → 127.0.0.1:11434    │
              └──────────────────────┘
```

## Voraussetzungen

- **Python 3.11+** (auf VPS aktuell 3.12 — Rocky 9 Standard-Repos)
- SQLite (im Standard-Library-Set)
- Optional: Ollama lokal für Local-LLM-Provider

## Documentation Index

- **[README.md](README.md)** — Overview, setup, and API reference (this file)
- **[OPERATIONS.md](OPERATIONS.md)** — Production operations, monitoring, troubleshooting
- **[MIGRATION.md](MIGRATION.md)** — Integration guide for client apps
- **[INTEGRATION_TEMPLATES.md](INTEGRATION_TEMPLATES.md)** — Copy-paste code templates
- **[ROLLOUT_PLAN.md](ROLLOUT_PLAN.md)** — Phase-by-phase implementation timeline

## Local Dev Setup

```bash
git clone <this-repo>
cd ai-provider-service

python3.12 -m venv venv     # oder python3, mindestens 3.11
. venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# In .env eintragen:
#   MASTER_KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
#   SERVICE_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")

python3 app.py
# → Service läuft auf http://127.0.0.1:8767
```

Smoke-Test:
```bash
curl http://127.0.0.1:8767/health
```

## Deployment (oracle-vm Docker)

Der Service läuft als Docker-Container auf **oracle-vm** (Oracle Linux 9, aarch64)
hinter Apache Reverse-Proxy.

### Deploy (Quick)

Produktion wird aus `/opt/ai-provider-service` auf oracle-vm betrieben.
Vorher einen privaten SQLite-Snapshot und die aktuelle Container-/Compose-
Konfiguration sichern sowie das bisherige Image als Rollback behalten.

```bash
ssh oracle-vm
cd /opt/ai-provider-service
sudo git fetch origin
sudo git merge --ff-only origin/main
release_sha=$(git rev-parse --short HEAD)
sudo bash build.sh "$release_sha"
sudo python3 security/cryptography/smoke-image.py "localhost/ai-provider:$release_sha"
```

Nach erfolgreicher isolierter Boot-/Health-Prüfung den bestehenden
`docker-compose.override.yml`-Image-Pin gesichert auf den geprüften SHA-Tag
setzen; andere Overrides erhalten. Erst dann aktivieren:

```bash
sudo docker compose up -d --no-build --force-recreate ai-provider
```

Die installierte `deploy/ai-provider-docker.service` muss beim Boot **beide**
Compose-Dateien explizit mit `-f` laden. Ein einzelnes `-f docker-compose.yml`
berücksichtigt den SHA-Pin im Override nicht. Die Unit verlangt die Override-
Datei und startet mit `--no-build --pull never`; nach einem Unit-Update
`systemctl daemon-reload` ausführen und `systemctl show -p ExecStart` prüfen.

Env-Datei und `SERVICE_TOKEN` bleiben erhalten. Nachher effektive Image-ID,
Container-/DB-Health, unveränderte Mounts/Ports/Runtime-Konfiguration und
öffentliche `/health`-Antwort prüfen. Das Image enthält die gepinnte
cryptography-51.0.1-/OpenSSL-3.5.9-Build-Rezeptur; ein Stock-Wheel ist kein Ersatz.
Rollback: den gesicherten Image-Pin wiederherstellen und denselben Compose-
Recreate ausführen; eine Produktionsdatenbank nach neuem Traffic nicht zurückspielen.
Details und aktuelle Betriebsbelege: `AGENTS.md` §6/§7 und
[Crypto-Runbook](security/cryptography/README.md).

### Provider-Keys setzen/rotieren (`scripts/set-env-key.sh`)

Die Env-Datei `/etc/ai-provider/ai-provider.env` liegt root-geschützt auf
oracle-vm und wird nur beim Container-*Create* gelesen. Der Helfer schreibt
einen Wert dort hinein, ohne das Secret je in eine Kommandozeile (lokal **oder**
remote), in die Shell-History oder in ein Log zu bringen:

```bash
./scripts/set-env-key.sh                              # OPENCODE_GO_API_KEY (versteckter Prompt)
./scripts/set-env-key.sh --remove OPENCODE_API_KEY    # toten Key entfernen
printf '%s' "$KEY" | ./scripts/set-env-key.sh SOME_API_KEY   # non-interactive
```

Er legt ein Backup unter `/root/<datei>.bak-<UTC>` an, ersetzt vorhandene Zeilen
derselben Variablen (keine Duplikate), schreibt atomar mit `chmod 600`, prüft das
Ergebnis über den sha256-Fingerprint und macht danach eine Live-Probe
(`GET /models` + Chat mit `x-opencode-session`). Exit 5 heißt: Wert gespeichert,
aber Upstream lehnt ihn ab. Danach den Container neu erstellen
(`sudo docker compose up -d --force-recreate ai-provider`) — ein `restart`
liest die Env **nicht** neu.

### First-Time Setup (oracle-vm)

```bash
# 1) Env-Datei anlegen
sudo mkdir -p /etc/ai-provider
sudo nano /etc/ai-provider/ai-provider.env
# → MASTER_KEY, SERVICE_TOKEN, SECRET_KEY, FERNET_KEY eintragen

# 2) Env-Datei schützen
sudo chmod 600 /etc/ai-provider/ai-provider.env

# 3) Datenverzeichnis
sudo mkdir -p /opt/ai-provider-data
sudo chown opc:opc /opt/ai-provider-data

# 4) Apache VHost (eigener VirtualHost)
# /etc/httpd/conf.d/ai-provider-service.wolfinisoftware.de.conf:
#   <VirtualHost *:443>
#     ServerName ai-provider-service.wolfinisoftware.de
#     SSLProxyEngine On
#     ProxyPreserveHost On
#     ProxyPass / http://127.0.0.1:8767/ retry=0 timeout=600
#     ProxyPassReverse / http://127.0.0.1:8767/
#   </VirtualHost>
sudo systemctl reload httpd

# 5) SSL-Zertifikat (falls nötig)
sudo certbot --apache -d ai-provider-service.wolfinisoftware.de
```

### docker-compose.yml

```yaml
services:
  ai-provider:
    build: .
    container_name: ai-provider
    restart: always
    ports:
      - 127.0.0.1:8767:8767
    volumes:
      - /opt/ai-provider-data:/app/data
      - /opt/ai-provider-data/pricing_overrides.json:/app/pricing_overrides.json
    env_file: /etc/ai-provider/ai-provider.env
    extra_hosts:
      - host.docker.internal:host-gateway  # für Ollama-Tunnel-Zugriff
    healthcheck:
      test: ["CMD-SHELL", "curl -fsS http://127.0.0.1:8767/health || exit 1"]
      interval: 30s
      timeout: 15s
      retries: 3
```

Gunicorn läuft im Container mit `gthread` (`2` Worker, `4` Threads pro Worker),
damit leichte Requests wie `/health` nicht hinter langsamen Ollama-Calls
verhungern.

**OLLAMA_URL:** Container-intern `http://host.docker.internal:11434` verwenden
(löst über Docker-DNS zum Host-Loopback auf — überlebt Bridge-IP-Wechsel).

### Apache-Config

Siehe `deploy/apache-vhost.conf`.

### systemd-Unit (Boot-Order)

`/etc/systemd/system/ai-provider-docker.service` (siehe `deploy/ai-provider-docker.service`)
startet den Container nach `docker.service` + `network.target`.

```bash
sudo systemctl enable ai-provider-docker.service
sudo systemctl start ai-provider-docker.service
```

### Mac (für Ollama-Tunnel)

Ollama läuft lokal auf dem Mac. Damit der oracle-vm-Container Ollama erreicht, brauchen
wir einen persistenten Reverse-SSH-Tunnel.

1) autossh installieren:
```bash
brew install autossh
```

2) SSH-Key auf oracle-vm hinterlegen (passwordless-Login):
```bash
ssh-copy-id opc@oracle-vm
```

3) LaunchAgent installieren:
```bash
cp deploy/com.ai-provider.ollama-tunnel.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.ai-provider.ollama-tunnel.plist
```

4) Status prüfen:
```bash
launchctl list | grep ai-provider
# Auf oracle-vm:
ssh opc@oracle-vm 'curl -s http://127.0.0.1:11434/api/tags'
```

Der Tunnel restarted sich automatisch bei Drop / Mac-Reboot. Wenn der Mac aus ist
oder schläft, ist Ollama nicht erreichbar — der Service queued Requests dann
automatisch und arbeitet sie ab, sobald der Mac (und damit der Tunnel) wieder da
ist.

**Wichtig:** Container-intern wird `host.docker.internal` statt `127.0.0.1`
für Ollama-URLs verwendet (siehe docker-compose.yml `extra_hosts`).

## Ollama Pool Mode (Load-Balanced Multi-Mac)

Ab Mai 2026 kann der Service **mehrere** Ollama-Endpoints parallel ansprechen
und Requests round-robin über sie verteilen. Genutzt z.B. um Macbook (über
VPS-Port 11434) und Mac mini (über VPS-Port 11435) als gemeinsamen Worker-Pool
laufen zu lassen.

### Aktivierung

In der `.env`:

```bash
# Single endpoint (Standard, legacy):
OLLAMA_URL=http://127.0.0.1:11434

# Pool mode — komma-separierte Liste, eine URL pro Backend-Mac:
OLLAMA_URLS=http://127.0.0.1:11434,http://127.0.0.1:11435
```

Ist `OLLAMA_URLS` leer/nicht gesetzt, fällt der Client auf `OLLAMA_URL`
zurück (1:1 wie vorher). Mit zwei oder mehr Endpoints wird Pool-Mode aktiv —
beim Service-Start erscheint im Log:

```
[INFO] providers.ollama: Ollama pool mode: 2 endpoints: ['http://127.0.0.1:11434', 'http://127.0.0.1:11435']
```

### Per-Call Timeout und Fehler-Priorität im Pool

```bash
# Max-Wartezeit pro Ollama-Call in Sekunden (Default 120).
# MUSS unter dem gunicorn --timeout (180s) bleiben, sonst killt gunicorn den
# Worker, bevor Ollama den Fehler zurückgeben kann. Nur erhöhen, wenn der
# gunicorn-Timeout mit angehoben wird.
OLLAMA_TIMEOUT=120
```

Ein 3B-Modell auf einem 2-vCPU-Host kann einen Websuche-großen Prompt (~180
Dokumente) nicht in 120 s prefilled bekommen. Wichtig ist dann, **was der Client
sieht**: Endpunkte, die das Modell laut Model-Map **nicht** hosten, antworten mit
404 — das ist ein *erwarteter* Fehlschlag und überschreibt nie den echten Fehler
(Timeout/5xx) des hostenden Endpunkts. Ein zu langsames Modell meldet sich also
als Timeout, nicht als „model not found".

### Predictive Per-Model Routing

Verschiedene Macs haben oft nicht dieselben Modelle gepullt — kleinere Maschinen
können die großen 23-GB-Modelle gar nicht laden. Damit qwen3.6-Calls nicht
50% der Zeit auf der falschen Maschine landen, hält der Pool eine **Map** der
verfügbaren Modelle pro Endpoint:

- Beim ersten Request (und periodisch alle **5 Minuten**) wird `/api/tags`
  auf jedem Endpoint abgefragt und das Resultat gecacht.
- Bei einem Chat-Request werden bevorzugt Endpoints kontaktiert, die das
  angefragte Modell laut Map auch haben. Endpoints ohne das Modell werden
  als Last-Resort-Fallback angehängt (lässt eine stale Map selbst-heilen).
- Erhält ein Endpoint trotzdem mal 404 für ein Modell (z.B. weil das Modell
  zwischendurch entfernt wurde), wird der Map-Eintrag invalidiert und der
  nächste Endpoint versucht — fully self-healing.

Refresh-Status sieht man jederzeit im Service-Log:

```
[INFO] providers.ollama: Ollama model-map refreshed: 127.0.0.1:11434=9, 127.0.0.1:11435=8
```

### Failover-Verhalten

| Fall | Was passiert |
|---|---|
| Ein Endpoint nicht erreichbar (`ConnectionError`/`Timeout`) | Pool nimmt den nächsten in der RR-Reihenfolge |
| Endpoint antwortet mit 5xx | Pool retry'd nächsten (transient/load-related) |
| Endpoint antwortet mit 404 für das Modell | Pool retry'd nächsten + invalidiert Map-Eintrag |
| Endpoint antwortet mit 4xx (außer 404) | Bubbelt durch — deterministischer Client-Fehler |
| Alle Endpoints down | Wie vorher: Dispatcher fällt auf `fallback_provider` (z.B. Claude) zurück, oder queued in `request_queue` |

### Mac-Tunnels für Pool-Setup

Zweiter (und dritter, vierter…) Mac wird genauso angeschlossen wie der erste,
nur mit **anderem VPS-seitigen Port** im Reverse-Tunnel. Beispiel für den
Mac mini auf VPS-Port 11435:

```xml
<!-- ~/Library/LaunchAgents/com.ai-provider.ollama-tunnel.plist auf dem Mini -->
<string>-R</string>
<string>11435:127.0.0.1:11434</string>
```

VPS-side dann in `.env`:

```bash
OLLAMA_URLS=http://127.0.0.1:11434,http://127.0.0.1:11435
```

Anschließend `systemctl restart ai-provider-service`. Der Pool fragt beide
Endpoints beim nächsten Request automatisch nach ihren Modellen und routet
ab dann passend.

### Hardware-Anpassungen pro Mac

Kleinere Macs (z.B. M4 mini mit 24 GB unified memory) sollten reduzierte
`OLLAMA_*`-Werte bekommen, damit sie unter Drain-Last nicht swappen:

- `OLLAMA_NUM_PARALLEL`: **1** auf 24-GB-Maschinen (statt 4 auf 32-GB+),
  spart eine Slot-Wert KV-Cache.
- `OLLAMA_MAX_LOADED_MODELS`: **1** auf 24 GB (statt 2).
- Modell-Quant: auf 24 GB lieber **Q4_K_M** statt Q5_K_M — z.B. dev-coder
  basiert auf 24 GB vom `qwen2.5-coder:14b-instruct-q4_K_M` (9 GB),
  auf 32 GB+ vom q5 (10 GB). Schon ein GB Headroom entscheidet zwischen
  3-7s/Call und 60-90s/Call (swap-death).

Die konkrete Konfiguration für MacBook (M3 Max/36 GB) und Mac mini (M4 Pro/24 GB)
liegt versioniert in `deploy/ollama/` (`profiles.json`, `apply_runtime.py`,
`apply_profiles.py`, `update.sh`, `README.md`). Auf beiden läuft nur der
kanonische LaunchAgent `com.wolfini.ollama-serve` mit
`OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`,
`OLLAMA_KEEP_ALIVE=10m`, `OLLAMA_CONTEXT_LENGTH=8192`,
`OLLAMA_FLASH_ATTENTION=1` und `OLLAMA_KV_CACHE_TYPE=q8_0`; doppelte
Ollama-Jobs und der gebündelte `Ollama.app`-Server dürfen nicht parallel
laufen. Task-Aliase ohne neue Gewichte:
`ollama/macbook-fast|code|reason|vision|soc-detect|soc-analyst` sowie
`ollama/mini-fast|code|reason` (Details, Installation, Verifikation und
Rollback in `deploy/ollama/README.md`). Bestehende Modellnamen bleiben gültig;
neue Aliase erscheinen automatisch in `/v1/models`.

## LLM-Tracing (OpenTelemetry → Arize Phoenix)

Tracing ist **optional** und standardmäßig aus: ohne `OTEL_EXPORTER_OTLP_ENDPOINT`
sind alle Helfer in `observability/tracing.py` strikt no-op.

```bash
# /etc/ai-provider/ai-provider.env (wird nur beim Container-Create gelesen)
OTEL_EXPORTER_OTLP_ENDPOINT=http://phoenix:6006   # Basis-URL oder .../v1/traces
OTEL_SERVICE_NAME=ai-provider                     # optional
```

Anschließend `docker compose build && docker compose up -d`. Der Container muss
im selben Docker-Netz wie der Collector laufen (im Wolfini-Setup:
`ai-provider-service_default`, Container `phoenix` auf oracle-vm,
UI `https://ai-admin.wolfinisoftware.de/phoenix/`).

Was getraced wird:

| Ebene | Span | Attribute |
|---|---|---|
| HTTP-Request | `POST /chat`, `POST /v1/chat/completions`, … (Flask) | URL, Status (`/health` ist ausgenommen) |
| Provider-Call | `chat <provider>/<model>` | `gen_ai.system`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `wolfini.user_id`, `wolfini.origin_app`, `wolfini.latency_ms`, `wolfini.cost_usd` |

Fehler markieren den Span als `ERROR` (mit `error.type` + Exception-Event) und
werden unverändert weitergereicht — Tracing darf das Verhalten nie ändern.

**Prompt/Response-Capture (optional).** Phoenix kann zusätzlich den tatsächlichen
Prompt und die Antwort anzeigen:

```bash
OTEL_CAPTURE_PROMPTS=true      # default: false
OTEL_CAPTURE_MAX_CHARS=4000    # default: 4000
```

Der Span bekommt dann `input.value`/`input.mime_type=application/json` und
`output.value`/`output.mime_type=text/plain` (OpenInference-Namen, die Phoenix als
Input/Output-Panes rendert). Beide Seiten werden auf `OTEL_CAPTURE_MAX_CHARS`
gekürzt (`…[truncated N chars]`), damit ein Websuche-Prompt mit ~180 Dokumenten
den Trace-Store nicht aufbläht. **Achtung:** Damit landen Nutzer-Prompts und
Antworten im Phoenix-SQLite (30 Tage Retention) — bewusst einschalten, nicht
nebenbei; `false` + Container neu erstellen schaltet es restlos ab.

Weitere Details und Betriebsgrenzen: `AGENTS.md` §7 (2026-10-21).

## API-Übersicht

Alle Endpoints (außer `/health`) brauchen einen Bearer-Token. Unterstützt sind
`SERVICE_TOKEN`, `ADMIN_TOKEN` und ein admin-ausgestellter persönlicher
User-Token. Ein User-Token ist fest an genau eine `user_id` gebunden.

### Providers

```
GET /providers?user_id=<id>
  → Liste nutzbarer Provider mit configured/healthy/last_check
GET /providers/<id>/models?user_id=<id>
  → Live-Models vom Provider
POST /providers/<id>/test  { "user_id": "..." }
  → Verbindungs-Test (model count + sample)
GET /providers/<id>/health
  → aktueller Health-Status (gecacht)
```

Key-pflichtige Provider, für die der angefragte User weder einen persönlichen
API-Key noch einen erlaubten Server-Key hat, werden aus `providers` ausgelassen.
Lokales `ollama` bleibt immer sichtbar. Die Response enthält zusätzlich
`hidden_providers` mit neutralen Provider-Namen und `availability_hint`, damit
Clients einen Hinweis wie "mehr Provider nach Hinterlegen eines API-Keys"
anzeigen können, ohne Keys oder interne Fehlerdetails offenzulegen.

### oMLX (MacBook, inactive since 2026-12-23)

The owner is no longer using oMLX. `OMLX_ENABLED` defaults to `false`:
provider/model/settings discovery and health polling exclude it, and factory
and direct-adapter calls reject it even with saved settings or a supplied key.
The host documentation monitor excludes oMLX from its ten active sources;
its source definition remains in `INACTIVE_SOURCES`. Archive the old monitor
snapshot before installing the updated host script; retain that archive as
history rather than replacing active-source baselines to silence notices.

Keep `OMLX_BASE_URL`, `OMLX_API_KEY`, encrypted per-user configurations,
grants, usage and queue history, plus the tunnel/bridge configuration. This
change deletes none of them and does not migrate requests to another provider.
To reactivate after owner approval, check the MacBook service/tunnel and current
API contract, set `OMLX_ENABLED=true`, and recreate the gateway container.
Review retained grants/routes and pending queue entries before activation:
normal expiry still applies while inactive, and a later health recovery may
drain pending requests. Restore the oMLX source from `INACTIVE_SOURCES` to
`SOURCES` and install the host monitor if documentation watching is wanted.
Restarting an existing container does not reread its environment file.

Deployment verified on 2026-12-23 after [PR #112](https://github.com/haraldweiss/ai-provider-service/pull/112)
merged as `2df60044`. The native image `c48e065a2981…` is healthy with zero
restarts and the original runtime contract; provider/model discovery excludes
oMLX and its requests return 400. The existing key, seven grants and 46 usage
records are retained. The installed host monitor has ten healthy active sources
and sends no notice for unchanged rules; its old snapshot is archived. Native
751 tests/86.78% coverage, isolated boot, crypto/image gates, live local JSON/SSE
and public health checks pass. Evidence and consistent backup are private on
Oracle at `/root/omlx-disable-20261223/`; the stopped predecessor is
`ai-provider-pre-crypto-omlx-20261223` with restart disabled. Stop the candidate
before rollback and preserve the current database.

Retained connection reference:

oMLX is a separate, OpenAI-compatible Apple-Silicon backend. Its server stays
on MacBook loopback (`127.0.0.1:8000`) and reaches Oracle through a dedicated
reverse-SSH port `11442`; the Oracle `ai-provider-omlx-11442` socat bridge
exposes it only to Docker. The container uses
`OMLX_BASE_URL=http://host.docker.internal:11442/v1`. `OMLX_API_KEY` is an
opaque server secret stored only in `/etc/ai-provider/ai-provider.env`, never
in the repository. After deliberate reactivation, shared access can use
`UNGATED_PROVIDERS=ollama,omlx`; otherwise use an admin grant. Neither setting
can bypass `OMLX_ENABLED=false`.

### Configs

```
GET    /configs/<user_id>                     → alle Configs des Users
GET    /configs/<user_id>/<provider_id>       → eine Config (ohne API-Keys)
POST   /configs/<user_id>/<provider_id>       → erstellen/updaten
DELETE /configs/<user_id>/<provider_id>       → entfernen
```

POST-Body Beispiel (OpenAI):
```json
{
  "config": {
    "api_key": "sk-...",
    "organization_id": "org-..."
  },
  "fallback_provider": "claude",
  "queue_when_unavailable": false
}
```

Persönliche Keys werden für `claude`, `opencode`, `opencode_go`, `openai`,
`zai` und `ollama_cloud` unterstützt. Sie liegen Fernet-verschlüsselt in
`ProviderConfig` und werden nie zurückgegeben; Responses enthalten nur
`has_api_key`. Beispiel mit persönlichem User-Token:

```bash
curl -X POST https://<service>/configs/lisa/ollama_cloud \
  -H 'Authorization: Bearer aips_<one-time-token>' \
  -H 'Content-Type: application/json' \
  -d '{"config":{"api_key":"<OLLAMA_API_KEY>"}}'
```

Ollama Cloud ist ein eigener Provider und spricht `https://ollama.com/api`.
Er teilt weder Pool-, Tunnel- noch Health-Routing-Zustand mit lokalem `ollama`.

POST-Body Beispiel (Ollama mit Fallback auf Claude):
```json
{
  "config": {},
  "fallback_provider": "claude",
  "fallback_model": "claude-haiku-4-5-20251001",
  "queue_when_unavailable": true,
  "queue_ttl_hours": 24
}
```

`fallback_model` ist optional. Fehlt es, nutzt der Dispatcher für den Fallback
denselben Modellnamen wie im Request — das schlägt fehl, wenn der Fallback-Provider
das Modell nicht hostet. Enthält der Wert ein Provider-Präfix (z.B.
`ollama/oracle-llama3.2:3b`), wird dieses vor dem Aufruf abgetrennt.

### Chat

```
POST /chat
  Body: {
    user_id, provider, model, messages, max_tokens,
    // optional Per-Request-Fallback (übersteuert DB-stored ProviderConfig.fallback_provider):
    fallback_provider?, fallback_model?, fallback_config?
  }
```

**Fallback-Quellen** (Priorität von hoch nach niedrig):
1. `fallback_provider` im Request-Body — pro Aufruf
2. `ProviderConfig.fallback_provider` in der DB — pro User+Provider gespeichert

**Wann wird Fallback ausgelöst?**
- **Network-Fehler** (ConnectionError, Timeout) — Provider nicht erreichbar
- **HTTP 429 Too Many Requests** — Rate Limit / Quota erschöpft
- **HTTP 402 Payment Required** — Insufficient Balance (opencode, z.ai, Cline)

**Wann wird KEIN Fallback ausgelöst?**
- **HTTP 400/422** (Bad Request, Unprocessable Entity) — der Fehler beschreibt die Anfrage selbst und würde bei jedem Provider gleich scheitern
- **HTTP 401/403** (Unauthorized/Forbidden) — falscher API-Key oder fehlende Berechtigung

**opencode.ai Sonderfall:** opencode hat zusätzlich einen internen Free-Modell-Failover bei Insufficient Balance: zuerst wird `{model}-free` probiert, dann alle anderen Discovery-Free-Modelle. Erst wenn auch alle Free-Modelle scheitern, wird der Dispatch-Level-Fallback aktiviert.

Per-Request-Override erlaubt Clients, eine eigene Fallback-Strategie pro Aufruf
mitzugeben, ohne sie in der Service-DB zu persistieren. Nützlich, wenn der
Client (z.B. Bewerbungstracker) den Fallback-Provider in seiner eigenen User-DB
verwaltet (`user.ai_provider_backup`).

`fallback_config` ist ein optionales Dict (z.B. `{"api_key": "..."}`), das
einmalig statt der DB-Config verwendet wird — nützlich für Admin-User mit
Server-Key, wo nichts persistiert werden soll.

Antwort sync:
```json
{ "result": { "content": [{"text": "..."}], "usage": {...} },
  "via": "ollama", "fallback_used": false }
```

Antwort fallback:
```json
{ "result": {...}, "via": "claude",
  "fallback_used": true, "primary_provider": "ollama" }
```

Antwort queued (Ollama down + queue=on):
```json
{ "queued": true, "queue_id": "abc-123",
  "primary_provider": "ollama", "expires_at": "..." }
```


### OpenAI-compatible Endpoint (v1)

```
GET /v1/models
  → Dynamisch aus den aktuell verfügbaren Provider-Modellen generierte Liste
    im OpenAI-Format

 POST /v1/chat/completions
   Body (OpenAI-Format): {
     "model": "ollama/qwen3.6:latest",
     "messages": [{"role": "user", "content": "..."}],
     "stream": true,       // SSE streaming
     "max_tokens": 4096    // or OpenAI's current max_completion_tokens
   }
```

`/v1/models` fragt die für den authentifizierten User konfigurierten Provider
per `get_models()` ab. **Health-Filter:** Provider die laut `health_tracker`
unhealthy sind (z.B. nach fehlgeschlagenem Chat-Call) werden ausgelassen.
Key-pflichtige Provider ohne persönlichen oder erlaubten Server-Key werden
ebenfalls ausgelassen; `hidden_providers` + `availability_hint` geben Clients
einen neutralen Hinweis, dass nach Hinterlegen eines passenden API-Keys mehr
Modelle verfügbar sind.

**Region-Lock Filter:** Der China-only z.ai Endpoint (`zai/glm-*`) wird per
Default von `/v1/models` ausgeschlossen und blockt direkte Dispatch-Calls mit
400 "Model region-locked". GLM-Modelle via globale Gateways (opencode, cline,
ollama) bleiben verfügbar. Konfigurierbar via `EXCLUDE_REGION_LOCKED_MODELS`
Env-Var (Provider-scoped: `zai/glm-5` blockt nur `zai/glm-5`, nicht
`opencode/glm-5`).

**Free-only Provider:** Ohne persönlichen opencode-API-Key listet **Zen**
(`opencode`) seit 2026-09-18 keine Modelle mehr (Free-Tier ist upstream auf die
OpenCode-App gelockt; jeder Gateway-Call endet in 403 FreeTierError). Der
Console-Key wurde zusätzlich mit dem OpenCode-Breach vom 2026-10-17
invalidiert, und das Zen-Guthaben ist leer — Zen kann dem Gateway daher
derzeit nichts liefern. Modelle kommen aus **`opencode_go`** (Go/Go-Plus-Abo,
`OPENCODE_GO_API_KEY`): der Chat-Katalog wird gelistet, inklusive der im
Abo enthaltenen Chat-Modelle. Explizite Typen wie `video`, `image`, `embedding`,
`decision`, `realtime` und `transcription` werden nicht als Chat angeboten.
Einträge ohne Typ-Metadaten bleiben als Upstream-Legacy-Fallback sichtbar.
Das gilt auch für Zen und dessen Free-Modell-Discovery; der separate
`/tmp/opencode_free_chat_models.json`-Cache ersetzt den alten gemischten Cache. Der Client nutzt die **v2-Dokumentierten
App-Endpoints** — Chat `https://opencode.ai/inference/go/openai/v1` und
Modellliste `https://opencode.ai/inference/go/v1/models`
(`OPENCODE_GO_BASE_URL` / `OPENCODE_GO_MODELS_BASE_URL`; beide auf
`https://opencode.ai/zen/go/v1` umstellbar, das bedient beides unter einer
Basis). Der `x-opencode-session` Header ist dort Pflicht für Fremd-Clients (ohne
ihn `400 MissingSessionID`, Stand 2026-11-18). Die in der Console-Doku gezeigte
generische Basis `/inference/openai/v1` ist **Pay-as-you-go** (`402 Insufficient
balance` bei leerem Guthaben) und bleibt für Go-Traffic ungenutzt.
Eine eigene `opencode_go`-ProviderConfig schlägt den Server-Key; über
`OPENCODE_GO_SERVER_KEY_ALLOWED_USERS` (leer = alle User) lässt sich das
Abo-Kontingent einschränken.
OpenRouter ist ohne persönlichen Key ebenfalls sichtbar, listet dann aber nur
dynamisch erkannte Free-Modelle. Die Inferenz verwendet dabei den konfigurierten
Server-Key; auch Free-Modelle erlauben keine anonyme Inferenz.
`flask refresh-free-models` aktualisiert beide
Free-Modell-Caches; OpenRouter fällt bei einem Refresh-Fehler auf den letzten
Cache zurück. Lokale Ollama-Modelle erscheinen automatisch, sobald sie auf
einem Tunnel-Backend verfügbar sind (z.B. `ollama/ornith:latest`).

Ein Katalogeintrag garantiert keine erfolgreiche Completion: OpenRouter kann
ein Modell weiterhin listen, obwohl dessen Upstream 404, Rate Limits oder
Kapazitätsfehler liefert (am 2026-10-21 bei
`nvidia/nemotron-3-super-120b-a12b:free` bzw. Nano Omni beobachtet).
Bei Störungen neben `/models` eine kurze Completion mit dem betroffenen
Modell prüfen; auch bei HTTP 200 auf `error`, nicht-leeren Content und
`finish_reason` achten. Für Betriebsjobs nur aktuell erfolgreich geprüfte
Modelle in `MEMORY_FREE_MODELS` verwenden; die Liste wird beim Containerstart
gelesen. Details zum Check vom 2026-10-21 stehen in `AGENTS.md` §7.

 Das Model-Format ist `provider/model_name`, z.B.:

 | Model-ID | Provider |
 |---|---|
 | `ollama/qwen3.6:latest` | Lokales Ollama |
 | `ollama/ornith:latest` | Lokales Ollama |
 | `opencode_go/deepseek-v4.1-flash` | opencode.ai Go-Abo (Subventioniert; Session-Header Pflicht) |
 | `opencode_go/kimi-k3` | opencode.ai Go-Abo, weiteres Modell derselben Abo-Quelle |
 | `opencode/glm-5.1` | GLM via opencode Zen (global gateway; seit dem Breach 2026-10-17 ohne gültigen Server-Key — Modelle nur mit persönlichem Key) |
 | `claude/claude-sonnet-5-5` | Claude, wenn konfiguriert und API-Key gesetzt (Modelle live via Anthropic Models API) |
 | `cline/anthropic/claude-sonnet-4-6` | Cline (api.cline.bot), wenn konfiguriert und API-Key gesetzt |

**Streaming:** `stream=true` liefert SSE (Server-Sent Events) — auch wenn der
Backend-Provider synchron aufgerufen wird, kommt die Antwort als ein Chunk.
Jedes `choices[]`-Element enthält ein `finish_reason`-Feld; Zwischenchunks
setzen es auf `null`, der Abschlusschunk auf z.B. `"stop"` oder
`"tool_calls"`. Der erste Chunk enthält außerdem `delta.role="assistant"` und
`delta.content=""`, damit strengere OpenAI-kompatible Stream-Parser den Stream
nicht als "ended without finish_reason" verwerfen.

**Tool calls:** OpenAI-kompatible `tools` werden an alle Provider mit Tool-Support
durchgereicht — sowohl via `/v1/chat/completions` als auch via `/chat`.
Lokales `ollama` erhält sie über `/api/chat` und echte
Ollama-Toolcalls werden als OpenAI-`message.tool_calls` bzw. Streaming-
`delta.tool_calls` zurückgegeben. Einige lokale Modelle geben stattdessen
DeepSeek/DSML-Toolcall-Markup im Text aus; der Gateway konvertiert dieses
Markup nur dann in strukturierte Toolcalls, wenn der Client das jeweilige Tool
explizit in `tools` angeboten hat. Der gleiche Guard gilt für lokale Modelle,
die statt DSML ein einzelnes JSON-Objekt wie
`{"name":"get_weather","arguments":{"city":"Berlin"}}` als normalen Text
zurückgeben, oder Claude-artige XML-Tags wie
`<read><path>/tmp/example.txt</path></read>` ausgeben: nur angebotene
Toolnamen werden in strukturierte Toolcalls umgewandelt, unbekannte Tools
bleiben Text. DSML wird tolerant geparst (Wrapper optional, JSON-Codefences in
Parametern erlaubt, ASCII-DSML-Tagvariante akzeptiert), aber ebenfalls nur für
angebotene Tools. XML-Text-Toolcalls müssen wohlgeformt sein; Attribute und
direkte Child-Tags werden als Argumente übernommen. Modelle ohne sauberen
Toolcall-Support können weiterhin andere Tool-Syntax als Text halluzinieren;
Clients sollten nur strukturierte `tool_calls` als ausführbare Aktionen
behandeln. Wenn Ollama im nativen Toolmodus mit einem lokalen Modell einen
Grammar-400 wie `Value looks like object, but can't find closing '}'`
zurückgibt, retryt der Gateway den gleichen Ollama-Call ohne native `tools` und
lässt die DSML/JSON-Text-Konvertierung greifen.

**DSML compatibility (2026-11-19):** The shared dispatch boundary also recovers
complete DSML invocations leaked by hosted providers, including Cline Pass
DeepSeek V4.1 (`<｜DSML｜ calls>`) and legacy `tool_calls` envelopes. Single or
double fullwidth/ASCII pipes and bare complete invocations are supported. Only
tools explicitly offered by the caller are eligible; unknown calls, malformed
parameters, fenced examples and truncated responses remain text. Native call IDs
and arguments take precedence, identical textual duplicates are suppressed, and
an empty native placeholder is repaired only from one unambiguous complete
matching invocation. Non-tool prose, model and usage/cost metadata are preserved.
This applies to `/chat`, OpenAI JSON/SSE responses and fallback requests. It does
not intercept Cline's direct built-in ClinePass connection.
Deployed on Oracle as `localhost/ai-provider:5d4717f` after CI and a sanitized,
network-isolated JSON/SSE replay. Real Cline Pass tool-call probes also passed
in both formats (native upstream calls; no execution). Recovery metadata and
image-only Compose override: `/root/ai-provider-dsml-20261119T064327Z/`; preserve
current application data when rolling back.

**Provider documentation review (2026-11-19):** The 06:17 UTC monitor alert only
changes OpenAI overview wording/link formatting and adds the deprecation link.
There is no new endpoint, authentication, header or payload requirement; the
existing SDK authentication, UUID request IDs and dynamic model discovery remain
correct. Review sources: [API overview](https://developers.openai.com/api/reference/overview.md)
and [deprecations](https://developers.openai.com/api/docs/deprecations.md).

**Tool-Argument-Normalisierung für Ollama (Fix 2026-09-22):** OpenAI-Clients
(pi, Open WebUI, OpenAI-SDK) senden `messages[].tool_calls[].function.arguments`
als JSON-*String* (OpenAI-Spec), Ollamas `/api/chat` erwartet aber ein
JSON-*Objekt*. Der Gateway wandelt die Argumente deshalb vor dem Ollama-Call in
ein Objekt um (best-effort `json.loads`, nicht parsebar/nicht-Objekt → `{}`),
ohne die Caller-Messages zu mutieren. Ohne das schlug jede Folge-Runde mit
Tool-Historie mit `Value looks like object, but can't find closing '}'` (HTTP
400) fehl — Runde 1 (Modell gibt Toolcall aus) ging, Runde 2 nicht. Der
obige „retry ohne native tools"-Pfad konnte das nicht heilen, weil der
fehlerhafte Wert in `messages`, nicht in `tools` steht.

**Tool-Call-Weiterleitung (Fix 2026-07-25):** Alle 7 OpenAI-kompatiblen Provider
(`opencode`, `zai`, `cline`, `ollama_cloud`, `openai_client`, `custom`,
`mammouth`) leiten `tools` jetzt an die upstream API weiter.
Der `/chat`-Endpoint extrahiert `tools` aus dem Body, und auch Queued-Requests
verlieren ihre Tool-Definitionen nicht mehr (serialisiert im Queue-Payload).

**Streaming-Tool-Calls (Fix 2026-07-25):** Im SSE-Streaming werden Tool-Calls
pro Einzelchunk mit inkrementellem `index` ausgegeben — strengere OpenAI-Parser
erwarten dies. Chunk-Sequenz: `role` → `content` (optional) → `tool_calls`
(einer pro Call, mit `index`) → `finish_reason` → `[DONE]`.

**Response-Metadaten aller Provider (Fix 2026-10-08):** Jeder Provider-Client
gibt jetzt das *tatsächliche* Upstream-`model`, eine normalisierte
`tool_calls`-Liste und einen vom Provider gemeldeten `cost_usd` zurück
(`providers/response_metadata.py`). Dadurch funktionieren Tool-Calls auch für
`openai`, `openrouter`, `opencode`, `zai`, `cline`, `custom`, `mammouth` und
`omlx` — vorher wurden sie bei diesen Providern verworfen, weil
`_openai_tool_calls()` ein Top-Level-`tool_calls` erwartet. Das Usage-Event wird
unter dem tatsächlich genutzten Modell geloggt (z.B. das Free-Failover-Modell
statt des angefragten), und ein vom Provider gemeldeter Preis (auch `0`) hat
Vorrang vor der Preistabelle; ungültige Werte (negativ/NaN/Inf) werden ignoriert.

**Anthropic-Cache-Tokens:** `dispatcher` zählt `cache_creation_input_tokens`,
`cache_read_input_tokens` und `cache_creation_1h_input_tokens` in die
gespeicherten `input_tokens` und `pricing.calc_cost_usd()` bepreist sie mit den
Anthropic-Multiplikatoren (1.25×/2× für Writes). Reads kosten 0.1× der
Basis-Input-Rate, bei den neuesten Modellen weniger (0.025× bei Fable/Mythos
5.x, 0.05× bei Opus 5.5/Sonnet 5.5). Claude Haiku 5.5 bepreist Prompts über
100k Input-Tokens (inkl. Cache-Writes/-Reads) mit 5× — beides modellabhängig.

**OpenAI-Content-Parts:** `messages[].content` darf ein String oder eine
OpenAI-kompatible Content-Part-Liste sein, z.B.
`[{"type":"text","text":"Hallo"}]`. Der Gateway normalisiert diese Parts vor
dem Provider-Dispatch zu String-Content, weil Ollama `/api/chat` sonst mit
`400` auf Array-Content reagiert.

**Provider-Ausfälle:** Wenn ein Provider beim Chat-Call nicht nutzbar ist und
für den User weder Fallback noch Queue konfiguriert ist, antwortet
`/v1/chat/completions` mit `503 service_unavailable` statt internem `500`.
Ein `429 Insufficient Balance` oder ein
temporär nicht nutzbarer Ollama-Backend-Call lösen dagegen automatisch
den konfigurierten Fallback aus (siehe oben). Erst wenn auch der Fallback
scheitert, wird gequeued oder ein Fehler zurückgegeben. Das ist ein
erwartbarer Upstream-/Konfigurationszustand, kein Flask-Crash.

**Auth:** Gleicher Bearer-Token wie `/chat` (`@require_token`).  
`@require_provider_access` ist **deaktiviert** — der Decorator sucht `provider` 
im JSON-Body, nicht im Model-Namen (`zai/glm-4-flash`). Für OpenAI-kompatible 
Clients reicht die Token-Authentisierung.

**Zweck:** Ermöglicht Pi und anderen OpenAI-kompatiblen Clients den Zugriff
auf den Service. Pi-Extension in `~/.pi/agent/extensions/ai-provider-service.ts`
registriert den Service automatisch.

Beispiel (non-streaming):
```bash
 curl -s https://<service>/v1/chat/completions   -H 'Authorization: Bearer <token>'   -H 'Content-Type: application/json'   -d '{"model":"opencode_go/deepseek-v4.1-flash","messages":[{"role":"user","content":"Hallo"}],"stream":false}'
```

Beispiel (streaming):
```bash
 curl -sN https://<service>/v1/chat/completions   -H 'Authorization: Bearer <token>'   -H 'Content-Type: application/json'   -d '{"model":"opencode_go/deepseek-v4.1-flash","messages":[{"role":"user","content":"Hallo"}],"stream":true}'
```

### Pi-Einrichtung

Damit Pi den Service als OpenAI-kompatiblen Provider nutzen kann:

1. **Extension** in `~/.pi/agent/extensions/ai-provider-service.ts` — registriert den
   Service per `pi.registerProvider()` mit `api: "openai-completions"`.
2. **Env-Variablen** in `~/.pi/agent/.env` setzen:
   ```bash
   SERVICE_TOKEN=<gleicher Token wie im ai-provider-service .env>
   AI_PROVIDER_SERVICE_URL=http://localhost:8767  # oder https://service.domain.de/ai-provider
   ```
  3. **Modelle** sind dann als `ai-provider-service/...` in Pi wählbar:
     - `--model ai-provider-service/opencode_go/kimi-k3` — opencode.ai Go (global gateway)
     - `--model ai-provider-service/ollama/qwen3.6:latest` — Lokales Ollama
     - `--model ai-provider-service/claude/claude-sonnet-5-5` — Claude

**Hinweis:** Der Service läuft auf dem **oracle-vm** hinter Apache Reverse-Proxy.
Die URL ist `https://ai-provider-service.wolfinisoftware.de/`. Bei lokalem
Betrieb (`http://localhost:8767`) kann die Extension direkt verbinden.

The Mini now serves `ollama/qwen4-mini:ud-iq3-xxs` (text/tools/thinking,
8192-token local default); its direct, gateway and structured tool-call probes
passed. Restart Pi to reload the extension/catalog.

Hardware-specific Qwen4 choices for the M3 Max/36 GB MacBook and M4 Pro/24 GB
Mac mini are recorded in [the local-model assessment](docs/qwen4-local-models-2026-12-27.md).

**Pi/Ollama context errors:** A terminal chat can succeed while Pi fails because
Pi also sends project instructions, tool descriptions and conversation history.
The local Ollama adapter caps its context allocation at **65536 tokens**.
Recognized native Ollama overflows return HTTP 400 with a safe
`context_length_exceeded` message containing the request/limit token counts.
Pi recognizes this signal; other 400 errors retain their existing handling.
The verified production pool reaches the MacBook/Mini over their configured
WireGuard addresses (`10.10.0.4` / `10.10.0.2`); historical reverse-SSH ports
are not the active routes for these two hosts.
Production uses `OLLAMA_TIMEOUT=170` (health checks stay short) after a measured
57k-token Qwen4 cold request took 162.8 s, including model load and prefill.
If the system prompt itself is too large, compacting chat history cannot fix it:
keep current rules in AGENTS.md and move long historical records into linked
files with owner approval, then restart Pi to rebuild its system instructions.
Verify that the exact model is still present in `ollama list` before testing.

### Image Generation (OpenRouter)

```
GET /v1/images/models
  → Liste image-fähiger Modelle mit Preis/Qualität-Sortierung
    Query-Parameter: sort=price|quality, order=asc|desc
                     details=0  → nur {id,name} (Legacy-Payload)
    Jede Zeile enthält zusätzlich `capabilities`:
      { aspect_ratios: [...], resolutions: [...], qualities: [...],
        output_formats: [...], backgrounds: [...], max_n: N,
        supports_seed: bool, input_references: {min,max},
        supports_streaming: bool }
    → damit kann ein Picker-UI nur gültige Optionen anbieten

POST /v1/images/generations
  Body: {
    "model": "black-forest-labs/flux.2-pro",
    "prompt": "A cat wearing a hat",
    "n": 1,
    "aspect_ratio": "16:9",      # 1:1, 3:2, 2:3, 16:9, 9:16, 4:3, 3:4, 21:9 … / "auto"
    "resolution": "2K",          # 512 | 1K | 2K | 4K
    "quality": "high",           # auto | low | medium | high
    "output_format": "jpeg",     # png | jpeg | webp | svg
    "background": "opaque",      # auto | transparent | opaque
    "output_compression": 90,    # 0-100 (webp/jpeg)
    "seed": 42,                  # deterministisch, wo unterstützt
    "size": "1024x1024",         # Alternative zu aspect_ratio
    "input_references": ["data:image/png;base64,…"]  # Image-to-Image
  }
  → OpenAI-kompatible Response mit b64_json als Data-URI
    + `usage.cost` (USD, echte Kosten von OpenRouter)
    + `params` (die tatsächlich weitergegebenen Parameter)
```

Image-Generation wird via OpenRouter `/images` Endpoint proxyt. Kosten werden
in `UsageEvent` für KI-Usage-Tracker geloggt. Die Response enthält `b64_json`
als Data-URI (MIME-Type preserved, damit Clients z.B. image/jpeg korrekt
identifizieren).

Die optionalen Parameter (`aspect_ratio`, `resolution`, `quality`,
`output_format`, `background`, `output_compression`, `seed`,
`input_references`) werden validiert (Whitelist/Range) und 1:1 an OpenRouter
weitergereicht; unbekannte/ungültige Werte liefern **400** mit
`invalid <feld>: …`. Welche Parameter ein Modell unterstützt, steht in
`capabilities` aus `/v1/images/models`. Beispiel-Nutzer: die NightCafe-artige
Oberfläche „Wolfini AI Studio“ (`chat.wolfinisoftware.de/studio/`,
Quelle: `wolfini_de_web/studio/`).

**Hinweis `size` vs. `aspect_ratio`:** Der Legacy-Minimum-Pixel-Fallback
(`bytedance-seed/seedream-4.5` → `2048x2048`) wird nur injiziert, wenn weder
`size` noch `aspect_ratio` gesendet wurde — sonst würden sich beide widersprechen.

### Video / Animation Generation (OpenRouter, async)

Video generation is asynchronous — the same submit/poll/download lifecycle as
OpenRouter's `/videos` API, but the OpenRouter token stays server-side.

```
GET /v1/videos/models
  → nur video-fähige Modelle mit `capabilities`:
    { aspect_ratios, resolutions, durations, sizes, frame_images,
      generate_audio, supports_seed, passthrough,
      pricing: { currency, tiers:[{resolution,audio,kind,usd_per_second}],
                 per_image_usd, minimum_usd, token_based, megapixel_based },
      price_hint }
    Die `pricing_skus` von OpenRouter sind pro Familie unterschiedlich und
    werden zu `/s`-Tiers normalisiert, damit ein UI vorab schätzen kann.

POST /v1/videos/generations
  Body: {
    "model": "alibaba/wan-2.7",
    "prompt": "A red balloon rising",
    "duration": 5,               # nur erlaubte Werte aus capabilities.durations
    "resolution": "720p",        # 480p|720p|768p|1080p|1K|2K|4K
    "aspect_ratio": "16:9",
    "size": "1280x720",          # Alternative zu resolution+aspect_ratio
    "generate_audio": true,
    "seed": 42,
    "frame_images": [{"type":"image_url","image_url":{"url":"…"},"frame_type":"first_frame"}],
    "input_references": ["data:image/png;base64,…"]
  }
  → 202 { id, status, model, params, estimate_usd }

GET /v1/videos/generations/<id>          # pollen (pending|in_progress|completed|failed)
  → { status, content_count, error, usage:{cost} }
    Bei `completed` wird `usage.cost` einmalig als UsageEvent gebucht.

GET /v1/videos/generations/<id>/content?index=0
  → gestreamte Video-Bytes (Content-Type video/mp4, `Range` wird durchgereicht)
```

Frame-/Referenzbilder werden validiert und auf OpenRouters `frame_images` /
`input_references` abgebildet. Beispiel-Nutzer: der Animationsmodus (🎬) im
„Wolfini AI Studio“. **ZDR-Hinweis:** bei aktiver Zero-Data-Retention im
OpenRouter-Konto schließt OpenRouter Endpunkte aus (Google Vertex/x.ai → 404
„ZDR violation"); die Meldung wird durchgereicht.

### Model Evaluation (Eval API)

Misst, wie gut die konfigurierten Modelle die `eval_tasks` (Prompt + Bewertungs-
kriterien je Kategorie) lösen, und leitet daraus Empfehlungen ab. Konsument ist
u.a. die Hub-Kachel „🏆 Model Evaluation“ in `wolfini_de_web`.

```
GET  /eval/tasks                 # aktive Tasks (Service-Token)
POST /eval/tasks                 # Task anlegen (Admin-Token)
GET  /eval/runs                  # letzte 50 Runs — reapt dabei verwaiste Runs
GET  /eval/run                   # (POST) Run starten, läuft im Hintergrund-Thread
GET  /eval/runs/<id>             # Run + Einzel-Ergebnisse
GET  /eval/leaderboard           # aggregiertes Ranking (nach avg_score)
GET  /recommend?category=coding  # Top-Modelle je Kategorie
```

`POST /eval/run` (Admin-Token) Body optional: `categories[]`, `model_ids[]`,
`max_models`, `force`.

- **`max_models` default = `EVAL_MAX_MODELS` (10).** Ohne Cap würde ein einziger
  Request jedes angebotene Modell bewerten (im Bestand ~530 Modelle × 7 Tasks ×
  2,5 s ≈ Stunden) — genau so entstand der nie beendete Run `363e1cf2`.
- **Ein aktiver Run blockiert neue Runs** (HTTP 409 mit `run_id`) — `{"force": true}`
  erzwingt einen zweiten. Verhindert überlappende Runs, die sich gegenseitig in
  Ratelimits drücken.
- Läuft in einem Daemon-Thread (`eval.runner.run_eval_run`) mit eigener Session;
  nur App-Objekt + Primitive (Run-ID, Modell-Dicts) überqueren die Thread-Grenze.
- **Verwaiste Runs** (Worker-Prozess tot, Container neu gebaut) werden von
  `reap_stale_runs()` beim nächsten `GET /eval/runs`/`POST /eval/run` auf `failed`
  gesetzt (`EVAL_STALE_HOURS`, Default 3) — sonst bliebe die Kachel ewig auf
  „running“ und der 409-Guard würde alles blockieren.

| Env-Var | Default | Bedeutung |
|---|---|---|
| `EVAL_JUDGE_PROVIDER` / `EVAL_JUDGE_MODEL` | `opencode_go` / `deepseek-v4.1-flash` | LLM-Judge für den Qualitätsscore (vorher Zen `big-pickle` — seit dem Breach 2026-10-17 tot) |
| `EVAL_REQUEST_DELAY` | `2.5` | Sekunden zwischen zwei Requests (Ratelimit-Schutz) |
| `EVAL_MAX_MODELS` | `10` | Modell-Cap, wenn `max_models` fehlt |
| `EVAL_STALE_HOURS` | `3` | Ab wann ein hängender Run als verwaist gilt |

### Grant-Request + Notifications

User können Provider-Zugriff selbst beantragen, Admins können Anfragen reviewen:

```
# User self-service (public, kein Admin-Token nötig)
POST /grant-requests
  Body: { "user_id": "...", "provider_id": "claude", "reason": "..." }
  → 201 Created

GET /grant-requests?user_id=<id>
  → Eigene Grant-Requests mit Status (pending/approved/denied)

# Admin review
GET /admin/grant-requests[?status=pending]
  → Alle Grant-Requests für Admin-Review

PATCH /admin/grant-requests/<id>
  Body: { "action": "approve"|"deny", "note": "..." }
  → Approve erstellt/reactiviert ProviderGrant; Deny markiert als abgelehnt

GET /admin/pending-counts
  → { "pending_grant_requests": N, "unread_notifications": M }
```

**Notifications:** `NotificationService` (in `api/notifications.py`) sendet
In-App-Benachrichtigungen + optionale E-Mails bei Grant-Reviews, neuen Usern,
etc. Konfigurierbar via `NOTIFY_ON_GRANT_REQUEST` und `NOTIFY_ON_USER_REGISTER`
Env-Vars.

### Queue

```
GET    /queue/<id>                              → Status + Result
GET    /queue?user_id=<id>&status=<s>           → Liste
DELETE /queue/<id>                              → cancel
```

**Lebenszyklus:** Requests werden nur gequeued, wenn der Provider nicht
erreichbar ist und `queue_when_unavailable` gesetzt ist (`queue_ttl_hours`,
Default 24). Abgearbeitet wird beim Health-Übergang down→up
(`health_tracker.just_recovered()`).

**Ablauf-Sweep (seit 2026-11-18):** `expire_stale_queue_items()` schließt
Einträge mit `status IN ('pending','processing')`, deren `expires_at` vorbei ist,
als `expired`. Er läuft einmal pro Drain-Zyklus (Default 60 s), unabhängig von
einem Recovery — vorher hing die Ablaufmarkierung an einem Provider-Flap, sodass
eine abgestürzte `processing`-Zeile dauerhaft „processing" blieb (in Produktion
fünf Monate lang). Bewusst **kein** erneuter Versuch abgelaufener Payloads:
Clients pollen ein gequeutes Item nur wenige Sekunden (die WordPress-AIC
beispielsweise 5 × 2 s), ein Nacharbeiten würde also Tokens für ein Ergebnis
verbrauchen, das niemand mehr abholt. Ein Provider, dessen Health-Check grün
bleibt, während einzelne Modellaufrufe in den Timeout laufen, kann seine
Queue-Einträge deshalb nicht nachträglich bedienen — der Aufrufer muss neu
anfragen.

## Integration aus Konsumenten-Apps

### Aus Bewerbungstracker (Python-Backend)

```python
import requests, os

SVC = 'http://127.0.0.1:8767'
TOKEN = os.getenv('AI_PROVIDER_TOKEN')

def chat(user_id, provider, model, messages, max_tokens=600,
         fallback_provider=None, fallback_model=None):
    body = {
        'user_id': user_id, 'provider': provider,
        'model': model, 'messages': messages, 'max_tokens': max_tokens,
    }
    # Optional: Per-Request-Fallback (übersteuert DB-Config)
    if fallback_provider:
        body['fallback_provider'] = fallback_provider
    if fallback_model:
        body['fallback_model'] = fallback_model
    r = requests.post(f'{SVC}/chat', json=body,
                      headers={'Authorization': f'Bearer {TOKEN}'}, timeout=120)
    r.raise_for_status()
    return r.json()
```

### Aus loganonymizer (Browser, JS)

Über Apache-Reverse-Proxy auf der gleichen Origin → kein CORS-Problem:

```javascript
const r = await fetch('/ai-provider/chat', {
    method: 'POST',
    headers: {
        'Authorization': `Bearer ${SERVICE_TOKEN}`,
        'Content-Type': 'application/json',
    },
    body: JSON.stringify({
        user_id: 'loganonymizer-default',
        provider: 'ollama',
        model: 'mistral',
        messages: [{role: 'user', content: '...'}],
    }),
});
const data = await r.json();
if (data.queued) {
    // Polling auf /ai-provider/queue/<id>
}
```

## MASTER_KEY-Rotation

Bei Kompromittierung des MASTER_KEY:

1) Alle Configs aus DB exportieren (vorher mit altem Key entschlüsseln)
2) Neuen MASTER_KEY in `.env` setzen
3) Configs mit neuem Key neu speichern (POST /configs/...)

Skript für 1) + 3) ist nicht enthalten — bei Bedarf manuell oder neuer
Migrations-Endpoint.

## Access control (provider gating)

The gateway gates server-funded non-`ollama` providers behind admin approval.
A personal key authorizes its owning user for that provider because that user
bears the cost. Authorization precedence is: gate kill switch, ungated provider,
admin, owning personal key, active grant.

- **ollama** — available to all callers (configurable via `UNGATED_PROVIDERS`)
- **claude, opencode, openai, zai, ollama_cloud, cline** — an owning personal key
  bypasses approval; server-key use still follows grant/allowlist rules.
- **mammouth, custom** — require an active `ProviderGrant` or admin access.

A failed personal key never silently falls back to a server-funded key. Removing
the personal config restores the normal grant/allowlist behavior.

### Zentrale Provider-Keys (Server-Key-Allowlist)

Claude und z.ai können einen zentralen Server-Key nutzen, der per Allowlist
auf bestimmte `user_id`s beschränkt ist:

- **Claude** (`CLAUDE_SERVER_KEY_ALLOWED_USERS`) — leer = offen für alle
  (single-tenant Default).
- **Claude models** (`CLAUDE_MODEL_LIST`) — Komma-separierte Modell-Liste,
  überschreibt sowohl das Models API (live) als auch die statische
  `KNOWN_MODELS`-Fallback-Liste aus `providers/claude.py`.
  Ohne Setzung werden die vom API-Key nutzbaren Modelle angeboten.
- **z.ai** (`ZAI_SERVER_KEY_ALLOWED_USERS`) — leer = **nur `ADMIN_USER_ID`**
  darf den zentralen `ZAI_API_KEY` nutzen (Owner-only Default, inkl. der
  kostenlosen GLM-Flash-Modelle). Alle anderen User müssen einen eigenen
  z.ai-Key unter `/configs/<user_id>/zai` hinterlegen.

### z.ai (GLM) Tarif-Sync

Die GLM-Preise werden in `pricing.py` als statischer Snapshot gepflegt und
durch eine eigene Override-Datei `pricing_overrides_zai.json` ergänzt (getrennt
von `pricing_overrides.json`, damit der opencode-Cron sie nicht überschreibt):

- `flask update-zai-pricing` — lädt die z.ai-Preisseite
  (`docs.z.ai/guides/overview/pricing.md`), parst die Rate-Card, vergleicht sie
  mit dem letzten Snapshot, speichert sie und **mailt den Owner bei jeder
  Tarif-Änderung** (neue/entfernte Modelle, Preisänderungen).

Täglich ausführen (analog zum opencode-Pricing-Cron, 06:00 UTC), auf
oracle-vm via Host-Crontab gegen den Docker-Container:

```cron
0 6 * * * docker exec ai-provider flask update-zai-pricing >> /var/log/ai-provider-zai-pricing.log 2>&1
```

### Pi: Ollama und Cline Pass (historischer Stand vor der Abschaltung)

Die gepflegte [Pi-Extension](integrations/pi/README.md) kennzeichnet Abo-Modelle
als `Cline Pass · <model>`; API-IDs bleiben `cline/cline-pass/<model>`.
Installiert und live verifiziert am 2026-11-14:
[PR #65](https://github.com/haraldweiss/ai-provider-service/pull/65), Gateway-Image
`:6b7e119`. Pi findet 15 aktuelle Pass-Modelle; direkte Ollama- und ClinePass-
Anfragen durch Pi erfolgreich. Die lokale Ollama-Liste entspricht neun
installierten Chat-Modellen; Embeddings und veraltete IDs sind ausgeblendet.

Direktes Ollama benötigt für Pis `openai-completions` den Base-URL
`http://localhost:11434/v1`. Nach Installation oder Konfigurationsänderungen
`/reload` in Pi ausführen. Neue Ollama-Modelle erhalten konservativ 32768 Tokens
Kontext; lange Cloud-Chats vor dem Wechsel kompaktieren.

### Cline: disabled after account removal (2026-12-17)

The owner removed Cline and requested gateway disablement. `CLINE_ENABLED`
defaults to `false`: Cline is absent from provider/model/settings lists, stored
keys cannot load through dispatch, and both the factory and direct adapter
reject calls before any HTTP request. The retained catalog commands return
without fetching or notifying while disabled. Existing usage and completed
queue history remain available for accounting.

[Cline's announcement](https://cline.bot/) closes new sign-ups on December 16,
2026; existing credits/ClinePass remain usable until January 15, 2027 and
subscriptions stop renewing. The source remains Apache 2.0. The acquisition
does not provide a replacement Replit inference endpoint; do not redirect keys
or requests there.

Oracle's Cline catalog cron is removed. The host documentation monitor now
watches 10 active sources; Cline auth/models and oMLX sources are inactive. Archive the
old state before installing the updated monitor. Never advance an active
source's baseline merely to silence an alert.

Operational retirement: take a consistent SQLite backup, remove only Cline
provider credentials, revoke its grants, and check references in saved fallback
fields and consumer settings. Do not copy a Cline credential to another provider
or introduce paid inference. Preserve usage/queue history and rollback evidence.
Re-enable only after explicit owner approval and provider/account review:
`CLINE_ENABLED=true`, recreate the container, then configure a new credential
and deliberately restore reviewed grants/routes. Old credentials are not restored
automatically. Restarting alone does not reread environment variables.

### Provider documentation review — 2026-12-17

[OpenCode Go](https://opencode.ai/docs/console/go/) removed its Muse Spark
Contributor privacy-toggle note. Its Go-specific endpoint, stable conversation
session header and own User-Agent requirements remain compatible with this
adapter. No routing/privacy setting change is required.
[OpenRouter authentication](https://openrouter.ai/docs/api_reference/authentication.md)
now explains one-time key copying. The adapter already passes its selected
OpenRouter key explicitly; no key rotation or endpoint migration is indicated.
The December 16 served-model fix remains in place.

### OpenRouter daily server check

Oracle runs `scripts/check_openrouter_models.py` daily at **02:00 UTC**,
before the 02:30 UTC summary job. It uses host cron and host sendmail; no
Codex, ChatGPT, or running Mac is required. The host needs only Python 3.9+,
Docker, `timeout`, `flock`, and `/usr/sbin/sendmail`.

The monitor compares model IDs, pricing, context sizes, modalities and supported
parameters with its last successful catalog snapshot. It also checks whether
configured free models disappeared from the gateway, and makes short synthetic
completions against the OpenRouter models in `MEMORY_FREE_MODELS` and DB fallback
settings. Only models with explicitly zero pricing and text output are probed;
dynamic-price routers (`-1`) and paid models are never called. Up to eight free
models are probed concurrently (three workers), with one retry on failure;
excess models are reported as unchecked without suppressing catalog changes.
HTTP 200 error payloads, empty completions and truncated responses are failures.

Model changes, confirmed availability problems and recoveries are mailed to
`harald.weiss@wolfinisoftware.de`. Unchanged healthy runs only write the log.
Invalid/empty catalogs, collection errors and failed notification submission
preserve the previous snapshot. The monitor never edits routing or production
configuration. The existing 05:00 UTC `refresh-free-models` cron remains active.

Install/update from the committed server checkout as root:

```bash
sudo install -d -m 0755 /usr/local/libexec/ai-provider
sudo install -d -m 0700 /var/lib/ai-provider-monitor
sudo install -o root -g root -m 0644 scripts/check_openrouter_models.py /usr/local/libexec/ai-provider/check_openrouter_models.py
sudo install -o root -g root -m 0644 deploy/ai-provider-openrouter.cron /etc/cron.d/ai-provider-openrouter
sudo install -o root -g root -m 0644 deploy/ai-provider-openrouter.logrotate /etc/logrotate.d/ai-provider-openrouter
sudo /usr/bin/timeout 600 /usr/bin/flock -n /run/lock/ai-provider-openrouter.lock /usr/bin/python3 /usr/local/libexec/ai-provider/check_openrouter_models.py
```

Snapshot: `/var/lib/ai-provider-monitor/openrouter.json` (root-only directory,
atomic updates). Log: `/var/log/ai-provider-openrouter-check.log` (14 daily
rotations). `--snapshot`, `--recipient`, and `--container` override the defaults.
The first healthy run seeds the baseline without email; first-run model failures
still alert. Exit 0 means checks passed; exit 1 means a problem or failed check.

The root-owned host script streams its collector into the container's Python
using `docker exec -i ... python - --collect`. It reads the container's `Config`
and DB settings without putting secrets in argv, writing files into the image,
or starting an extra Flask worker. This is a host monitoring utility: installing
it does not modify the gateway application and needs no image rebuild/restart.

### Tokens

| Token | Role | `user_id` resolution |
|---|---|---|
| `ADMIN_TOKEN` | admin | always `Config.ADMIN_USER_ID` (env, default `harald`) |
| `SERVICE_TOKEN` | user | from request body/query (current behavior) |
| `aips_…` user token | user | fixed DB association; another `user_id` returns 403 |

### Admin UI

The admin UI is served at `/admin/ui/`.
- **via ai-admin.wolfinisoftware.de** — Apache Basic Auth + `X-Forwarded-User` auto-auth
  (requires `TRUST_FORWARDED_USER=true` and an explicit `TRUSTED_PROXY_IPS`
  allowlist). For the production Docker network, set
  `TRUSTED_PROXY_IPS=172.20.0.1`; Apache reaches the container through that
  bridge gateway rather than as loopback. `docker-compose.yml` pins the compose
  network subnet to `172.20.0.0/16` so this gateway address is stable across
  container/network recreations — do not remove that pin, otherwise Docker may
  hand out a different subnet (e.g. `172.18.0.1`) and the `X-Forwarded-User`
  auto-login silently breaks, dropping users onto the separate login form.
  Keep the allowlist limited to the reverse-proxy source address(es); this
  check uses the original proxy peer, not Apache's client-IP forwarding header. An authenticated request to
  `/admin/ui/login` is redirected to the admin UI, so no second login step is
  needed.
- **direct access** — log in with `ADMIN_USER_ID`/`ADMIN_PASSWORD` or
  `ADMIN_TOKEN` via the form or URL (`/admin/ui?token=<ADMIN_TOKEN>`).
After login, the URL is `/admin/ui/users`.

Shows per-user roster with configured providers, active grants, and
30-day usage rollup. Approve/revoke buttons hit `/admin/grants` via the
session cookie. The user-detail page also issues, rotates, or revokes a
personal token. Its plaintext is shown exactly once.

### Personal settings UI

Users open `https://<service>/settings/login`, enter the one-time `aips_…`
token, and manage personal keys at `/settings/providers`. The signed session
stores only the user identity and token generation—not the token or provider
keys. Rotation/revocation invalidates existing settings sessions. Save, test,
remove, and logout actions are CSRF-protected; provider errors are sanitized.

### Admin REST API

`Authorization: Bearer <ADMIN_TOKEN>` on every endpoint.

```
POST   /admin/grants           {user_id, provider_id, note?}  → 201
GET    /admin/grants[?user_id=&provider_id=&include_revoked=true]
DELETE /admin/grants/<id>      → 204 (soft-delete)
POST   /admin/users/<user_id>/token   → 201 + plaintext token (shown once)
DELETE /admin/users/<user_id>/token   → 204 (also invalidates UI sessions)
GET    /admin/overview         → {users: [...]}

# Grant-Request Review (WIP)
GET    /admin/grant-requests[?status=pending|approved|denied]
PATCH  /admin/grant-requests/<id>   {action: "approve"|"deny", note?}
GET    /admin/pending-counts   → {pending_grant_requests, unread_notifications}
```

## Markdown memory (Phase 1)

Per-user audit + app-written notes are persisted in the DB and rendered as
`.md` files under `VAULT_PATH`. Open the vault in Obsidian or rsync it down
via `GET /memory/vault.tar.gz`.

**Required env vars** (`.env`):

```
MEMORY_ENABLED=true
VAULT_PATH=/app/data/vault
SUMMARY_PROFILE=cheap-first
SUMMARY_MAX_NOTES_PER_DAY=200
MEMORY_FREE_MODELS=openrouter::nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free,openrouter::nvidia/nemotron-3-ultra-550b-a55b:free,openrouter::recursive/flint-v1.0:free,ollama::oracle-llama3.2:3b
```

`MEMORY_FREE_MODELS` is read at container start (change it with
`docker compose up -d --force-recreate ai-provider`). List several entries —
the job tries them in order and fails hard (no paid fallback) if all fail.

Source of truth is SQLite. The vault directory is a regenerable cache —
do not back it up, do not edit files directly. See
`docs/superpowers/specs/2026-06-05-markdown-memory-design.md` for the
design rationale.

CLI:
- `flask summary-job --period=day --yesterday` — nightly aggregate
- `flask vault-render --rebuild` — full re-render from DB
- `flask vault-render --check-stale` — self-heal cron entrypoint

## Limitationen

- **Single-Instance:** SQLite-DB ist nicht für mehrere Service-Instanzen
  ausgelegt. Bei Last-Bedarf später auf PostgreSQL + Redis migrieren.
  Gegen **Schreibkonflikte innerhalb** einer Instanz ist die DB gehärtet:
  `database.configure_sqlite_engine()` setzt pro Verbindung
  `busy_timeout=30000` und `synchronous=NORMAL` (dazu
  `connect_args={'timeout': 30}` aus `Config.SQLALCHEMY_ENGINE_OPTIONS`) —
  ohne das verliert der Verlierer eines Schreibrennens seine Zeile mit
  „database is locked“, still und nur als Warnung im Log (2026-09-29: 54
  verworfene Usage-Event-/Memory-Audit-Writes in 30 min, während ein
  Eval-Run Ergebnisse schrieb). WAL legt `-wal`/`-shm`-Dateien neben der DB
  an — wer die DB im Betrieb per Datei-Kopie sichert, muss vorher
  `PRAGMA wal_checkpoint(TRUNCATE)` ausführen oder alle drei Dateien kopieren.
  Beim Start sperrt `database.sqlite_startup()` die Sidecar-Datei
  `<DB-Pfad>.startup.lock`, bevor eine Verbindung geöffnet wird. Innerhalb
  dieser Sperre werden WAL aktiviert, sämtliche Tabellen angelegt, die
  additive E-Mail-Migration ausgeführt und die FTS-Trigger installiert.
  Weitere Gunicorn-Worker warten, bis das Schema vollständig ist; Fehler
  brechen den Start ab. Die Sperre wird auch bei Fehlern/Prozessende freigegeben.
  Das DB-Verzeichnis muss für den Dienst schreibbar sein; die Sidecar-Datei
  bleibt bestehen und darf während des Betriebs nicht gelöscht werden.
  In-Memory-SQLite benötigt keine Datei-Sperre.
- **Health-Cache pro Worker:** bei mehreren Gunicorn-Workern hat jeder einen
  eigenen Health-Cache (akzeptabel — Stale-Detection ist konservativ).
- **Keine Cost-Tracking-API:** Cost-Logs bleiben in der Konsumenten-App
  (z.B. Bewerbungstracker `ApiCall`-Tabelle).
**Anthropic-Models live:** der Client fragt das Models API (`GET /v1/models`)
und bietet nur die für den jeweiligen API-Key nutzbaren Modelle an (active und
deprecated, nie retired); die Liste wird 10 Minuten pro Prozess gecacht. Nur
wenn der Call scheitert, greift die statische Fallback-Liste in
`providers/claude.py:KNOWN_MODELS`. `CLAUDE_MODEL_LIST` überschreibt beides.

## Security

- **cryptography >= 50.0.0** (2026-08-03): Bleichenbacher-Oracle in PKCS#7
  `EnvelopedData` Decryption (`>= 44.0.0, < 50.0.0`) behoben — Pin in
  `requirements.txt` auf `>=50.0.0,<51.0` angehoben. Keine Code-Änderung
  nötig (Fernet-Nutzung in `storage/encryption.py` nicht betroffen).
  Deployed auf oracle-vm (Image `localhost/ai-provider:612f4af`).


## Community and maintenance

[Security policy](SECURITY.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Dependency updates](.github/dependabot.yml).

The 10 November 2026 dependency refresh raises the compatible minimums to
SQLAlchemy 2.1.8, OpenAI 3.46.0 and Anthropic 2.6.0, retaining each existing major
upper bound. Python 3.12 verification passes all 616 tests with 85.05% coverage;
CI also builds and boots the container and checks health/provider discovery.
Repository dependency merges do not deploy the running gateway.

### Coding-agent credential safety (2026-11-09)

Local Claude permission rules and saved agent transcripts may contain literal
credentials. Keep them outside Git; shared `.claude/settings.json` must use
variable references rather than secrets. `Secret safety` CI rejects tracked local
agent state and scans introduced commits with Gitleaks, including documentation,
example files, and password-bearing commands. Existing history was audited
separately; this CI job is not a claim that historical credentials are safe.
If a credential was committed, revoke or rotate it before considering the leak
resolved. Do not print secret values in scan logs, reviews, or handoffs.


### Container cryptography build (2026-11-23)

Container builds compile cryptography **51.0.1** with static **OpenSSL 3.5.9**
from SHA-256-pinned sources; the public 51.0.1 wheel bundles OpenSSL 4.1.1.
Allow several minutes and native compiler resources for a cold build. The final
image checks both versions, disposable-key operations and dependency consistency;
CI also checks the existing runtime user, entrypoint and ports. Future incompatible
cryptography bounds deliberately fail the build until this recipe is reviewed.
Build and migration commands, prerequisites and rollback constraints are in
[security/cryptography/README.md](security/cryptography/README.md).


Dependency maintenance on 2026-12-22 raises the reviewed SDK and telemetry
minimums while preserving their major upper bounds and the static OpenSSL
3.5.9 build. Operational validation and deployment evidence are recorded in
[the maintenance report](https://github.com/haraldweiss/wolfini_de_web/blob/main/docs/security-maintenance-2026-12-22.md).
