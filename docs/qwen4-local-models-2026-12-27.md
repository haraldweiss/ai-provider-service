# Qwen4 choices for Harald’s Macs — 2026-12-27

Hardware was read directly: MacBook Pro, Apple M3 Max, 36 GB unified memory;
Mac mini, Apple M4 Pro (12 CPU cores), 24 GB unified memory. Ollama versions
were 0.40.25 and 0.40.26 respectively.

| Machine | Recommended fresh-install candidate | Initial context for a benchmark |
|---|---|---|
| MacBook Pro, 36 GB | `hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL` | 8k–16k; test 64k separately for Pi |
| Mac mini, 24 GB | `hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-IQ3_XXS` | 8k; raise only after measuring memory and latency |

These are fit recommendations, not measured speed or quality winners. Unsloth
lists 3-bit working memory around 17–19 GB and 4-bit around 21–25 GB, and
recommends its Q4_K_XL tier for 32 GB Macs. My conservative Mini choice reserves
more memory for macOS and other applications than its quality-oriented
24 GB IQ4_XS recommendation. [Publisher’s hardware guide](https://unsloth.ai/docs/models/qwen4)

The current Unsloth file catalog lists about 36.2 GB for UD-Q4_K_XL, 28.7 GB
for UD-IQ3_XXS and 32 GB for UD-IQ4_XS. File size is not resident memory.
[Publisher’s model catalog](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF)

For the simplest standard Ollama installation, the explicit
`qwen4:35b-a3b-q4_K_M` tag is available, approximately 37 GB including its
projector. Pin an explicit variant rather than relying on `latest` when
comparing backends. [Ollama catalog](https://ollama.com/library/qwen4:35b-a3b-q4_K_M)

Your existing `OpenUncensored/...:Q4_K_M` is also a reasonable MacBook candidate;
restoring it establishes whether the original gateway problem is fixed without
changing model weights at the same time. It is not being installed on the Mini.
The publisher explains its disk-backed n-gram table and Q4 use on 32 GB Macs.
[Existing model’s notes](https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF)

The original Pi failure was a 280k-token injected prompt, not evidence that the
Q4 quantization was unsuitable. The gateway allocation is capped at 65,536
tokens. Owner-approved instruction archival reduced a replay of the system
prompt plus 67 tools from 284,723 to 56,748 tokens with the local Mistral
tokenizer; Qwen4 requires its own live check. Begin new Pi sessions after the
instruction/extension changes, and use a much lighter project prompt for an
8k Mini benchmark. The user then requested installation on the Mini; its import and smoke-test
results are recorded below.

## Ollama installation of the sharded Mini variant

Ollama 0.40.26 rejects a registry pull of the Unsloth variant because its GGUF
is split. The Mini already has `llama-gguf-split`; download both shards from
one pinned repository revision, verify their published SHA-256 values, then
merge and import locally. Ollama documents local import as the workaround.
[Ollama maintainer’s issue](https://github.com/ollama/ollama/issues/5245)

The selected source revision is
`3260a77d6f04ad2a5b227b1915b6a1d148140fad`, directory `UD-IQ3_XXS` (28.74 GB).
The installation uses this Modelfile with the merged GGUF path substituted:

```dockerfile
FROM ./Qwen4-35B-A3B-UD-IQ3_XXS-merged.gguf
PARAMETER num_ctx 8192
PARAMETER num_predict 4096
PARAMETER temperature 1.0
PARAMETER top_p 0.95
PARAMETER top_k 20
PARAMETER min_p 0.0
PARAMETER repeat_penalty 1.0
```

Import as `qwen4-mini:ud-iq3-xxs`; gateway selection is
`ollama/qwen4-mini:ud-iq3-xxs`. This distinct ID keeps its pool route separate
from the MacBook’s existing four-bit model. The context parameter is the model’s
local default; gateway request options can override it, so it is not a hard
per-model gateway ceiling.


## Installed and verified

The MacBook retains its existing OpenUncensored Q4_K_M model. The Mini now has
`qwen4-mini:ud-iq3-xxs`, confirmed by Ollama as IQ3_XXS with completion,
thinking and tool capabilities. No vision projector was imported on the Mini.
Its resident model allocation was 16,674,445,064 bytes (about 15.5 GiB) at 8192
context tokens; this is one measured allocation, not total system memory use.

| Live probe | Result | Elapsed |
|---|---|---:|
| MacBook direct, reduced Pi system + 67 tools | HTTP 200 / ROUTE_OK, 57,138 input tokens | 162.80 s cold |
| MacBook public gateway, reduced Pi system + 67 tools | HTTP 200 / ROUTE_OK, 57,137 input tokens | 149.33 s |
| Original oversized Pi system through gateway | HTTP 400 / safe context_length_exceeded, 280,631 vs 65,536 tokens | 2.20 s |
| Mini native, 8k context | HTTP 200 / MINI_OK | 4.07 s |
| Mini public gateway | HTTP 200 / MINI_OK, exact Mini model ID | 31.68 s |
| Mini public gateway, offered ping function | HTTP 200 / structured ping with valid MINI_OK argument | 21.70 s |

No returned tool was executed. These probes establish routing and basic
compatibility, not a standardized speed or answer-quality comparison.
The gateway now uses OLLAMA_TIMEOUT=170 after the measured large cold call;
health checks retain their short budgets. Image source ea5f184 was built with
build.sh and passed CI, native crypto/runtime gates, and an isolated boot canary.
The rollout preserved application configuration, runtime and SQLite integrity.
[Gateway fix](https://github.com/haraldweiss/ai-provider-service/pull/114),
[owner-approved instruction archival](https://github.com/haraldweiss/wolfini_de_web/pull/309).

Both Mini shard hashes were verified before import. After confirming that
Ollama retained an independent blob, 57.47 GB of temporary shard/merged files
were removed; source.json, Modelfile and import.log remain in the task's Mini
Library/Caches directory. To use it locally:

```sh
ollama run qwen4-mini:ud-iq3-xxs
```

In Pi select `ai-provider-service` and `ollama/qwen4-mini:ud-iq3-xxs` after
restarting/reloading. Use the MacBook model for the verified large WordPress
project prompt; the Mini has only been checked with the smaller probes above.
