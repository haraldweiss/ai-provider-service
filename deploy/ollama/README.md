# macOS Ollama hardware profiles

This directory holds the tracked setup for the two active Ollama Macs:

| Host | Hardware | Ollama gateway route |
|---|---|---|
| MacBook (`macbook`) | MacBook Pro, Apple M3 Max, 36 GB unified memory | `http://10.10.0.4:11434` |
| Mac mini (`mini`) | Mac mini, Apple M4 Pro, 24 GB unified memory | `http://10.10.0.2:11434` |

The existing source models and custom prompts remain installed with their
original tags. The task aliases below reuse those source weights; Ollama copies
only a small manifest/config layer, and both the system prompt and template are
verified to match the source model after creation.

## Runtime policy (`profiles.json`)

Applied to both hosts through `com.wolfini.ollama-serve`:

| Variable | Value | Reason |
|---|---:|---|
| `OLLAMA_NUM_PARALLEL` | `1` | Avoid multiplying the context allocation on memory-constrained hosts; old MacBook value was 4. |
| `OLLAMA_MAX_LOADED_MODELS` | `1` | Two resident large models (e.g. 18.5 GB coder + 23 GB Qwen mix) exceeded 36/24 GB and caused heavy swap and 2–3 minute cold loads. Embedding models are tiny and reload quickly. |
| `OLLAMA_KEEP_ALIVE` | `10m` | Keep hot models briefly without retaining large weights all day (old MacBook value was 24h). |
| `OLLAMA_CONTEXT_LENGTH` | `8192` | Safe default when a client does not send `num_ctx`. |
| `OLLAMA_FLASH_ATTENTION` | `1` | Matches the previous MacBook setting and reduces KV memory. |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` | Quantized KV cache to reduce memory use. |

`com.wolfini.ollama-serve` is the only serving launchd job. The installer
disables and unloads duplicate jobs (`sh.brew.ollama`, `com.haraldweiss.ollama`,
`de.wolfini.ollama-env`, `com.wolfinisoftware.ollama-update`) and keeps the
existing `de.wolfinisoftware.ollama-autoupdate` schedule (03:00 MacBook, 03:15
Mini). That updater now runs the tracked `update.sh` helper installed as
`~/bin/ai-provider-ollama-update.sh`; it restarts only
`com.wolfini.ollama-serve` when the Homebrew Ollama binary checksum changes.

Do not run the bundled server from `Ollama.app` alongside the canonical
service. On both Macs the app process was autostarted and its bundled server
competed for `127.0.0.1:11434` (on the Mini it held an IPv4 loopback listener;
on the MacBook it grabbed the port when the canonical service was stopped).
Quit `Ollama.app` or disable its login item before applying or restarting the
canonical service. The gateway uses the WireGuard address, which reaches the
canonical service, but local tests and health checks should verify the listener
owner (the installer checks the canonical PID with `lsof`).

## Task model profiles

### MacBook

| Alias | Source weights | Intended task | `num_ctx` | `num_predict` |
|---|---|---|---:|---:|
| `macbook-fast:latest` | `llama3.1:8b-instruct-q5_K_M` | short chat, structured extraction | 8192 | 2048 |
| `macbook-code:latest` | `qwen3-coder:latest` | coding, tool-based agents | 32768 | 4096 |
| `macbook-reason:latest` | `hf.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF:Q4_K_M` | complex reasoning, larger agent requests | 32768 | 4096 |
| `macbook-vision:latest` | `qwen3.6:latest` | images, multimodal reasoning | 16384 | 4096 |
| `macbook-soc-detect:latest` | `soc-detect:latest` | detection engineering (existing system prompt) | 16384 | 6144 |
| `macbook-soc-analyst:latest` | `soc-analyst:latest` | SOC analysis (existing system prompt) | 24576 | 6144 |

The reason profile uses the source's sampling defaults (`temperature=1.0`,
`top_p=0.95`, `top_k=20`, `min_p=0`, `repeat_penalty=1.0`). The other profiles
use the low-temperature defaults declared in `profiles.json`; parameters not
listed there are inherited from the source model (for example the vision and
SOC temperature/presence settings and stop tokens).

### Mac mini

| Alias | Source weights | Intended task | `num_ctx` | `num_predict` |
|---|---|---|---:|---:|
| `mini-fast:latest` | `qwen2.5:latest` | short chat, structured extraction | 8192 | 2048 |
| `mini-code:latest` | `qwen2.5-coder:14b-instruct-q4_K_M` | everyday coding with lower memory use | 16384 | 4096 |
| `mini-reason:latest` | `qwen4-mini:ud-iq3-xxs` | complex text reasoning with the lighter Qwen4 quant | 16384 | 4096 |

Gateway model IDs are `ollama/<alias>`; model discovery on `oracle-vm` picks
up the aliases from each host's `/api/tags` automatically (the usual model
cache TTL applies).

## Applying

Copy the tracked files to a staging directory on the target Mac, then run the
runtime installer once per Mac. Run it locally on the MacBook and over SSH on
the Mini (system Python 3.9 works):

```bash
stage=/private/tmp/ollama-opt-20261227
mkdir -p "$stage" && chmod 700 "$stage"
scp deploy/ollama/{profiles.json,update.sh,apply_runtime.py,apply_profiles.py} mac-mini:"$stage/"
python3 "$stage/apply_runtime.py" "$stage"
ssh mac-mini "python3 $stage/apply_runtime.py $stage"
```

Then create the profiles for each host:

```bash
python3 "$stage/apply_profiles.py" macbook "$stage/profiles.json"
ssh mac-mini "python3 $stage/apply_profiles.py mini $stage/profiles.json"
```

Both scripts write timestamped, mode-0700 backups under
`~/Library/Application Support/ai-provider-service/ollama-backups/` on the
target Mac:

- runtime backup: previous plists, `state.json` (loaded/disabled state and old
  launchd env values), `applied.json` on success; helper backup when present.
- profile backup: generated Modelfiles, previous Modelfiles for any existing
  aliases, and `applied.json`.

`apply_runtime.py` validates staged plists/helper before changing launchd,
checks that the canonical PID owns port 11434, and restores helper, plists,
environment and every recorded launchd state independently if verification
fails. `apply_profiles.py` verifies parameters, system prompt and template, and
removes newly created aliases or restores previous ones on failure.

## Verification

```bash
launchctl print gui/$(id -u)/com.wolfini.ollama-serve | grep -E 'state =|pid =|OLLAMA_'
/usr/sbin/lsof -nP -iTCP:11434 -sTCP:LISTEN
curl -sS 'http://[::1]:11434/api/version'
curl -sS 'http://[::1]:11434/api/tags' | python3 -m json.tool
launchctl list | grep -i ollama
```

Expected: only `com.wolfini.ollama-serve` is running as a server, the updater
job is loaded (idle until its calendar time), the policy values above are in
the service environment, both hosts' `/api/tags` include the aliases, and the
gateway lists `ollama/macbook-*` / `ollama/mini-*`.

## Rollback

Runtime: stop using the new runtime by copying the recorded `state.json`,
plists and helper back from the timestamped backup, restoring the recorded
`launchctl setenv` values, then `launchctl bootout`/`bootstrap` the affected
labels in `gui/$(id -u)`. Keep the canonical service running while restoring;
the original plists remain readable in the backup directory. Profile aliases
can be removed with `ollama rm <alias>`; source models and custom prompts are
never modified by `apply_profiles.py`.
