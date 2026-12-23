# Kimi K 2.8 preview CLI model slug, pricing, and projected v2 authoring cost

In the local Kimi Code CLI (`kimi` version `2.10.1` at `/Users/hamidadesokan/.local/bin/kimi`), **Kimi K 2.8 preview** is configured under the alias `kimi-code/kimi-for-coding` (underlying model ID `kimi-for-coding`, display name `K2.8 Preview`, context window `1,048,576` tokens), and it is already the CLI's `default_model`. Do not pass `kimi-k2.8-preview` to `kimi -m`. That slug is used by external API gateways and is not a configured alias in `~/.kimi-code/config.toml`. Because the Kimi Code CLI uses an OAuth subscription pool rather than per-token billing, we value the projected 600 to 750 artifact PPC World Model v2 run at published third-party API-equivalent rates (`$1.00` uncached input, `$0.25` cached input, and `$4.00` output per 1 million tokens). With CLI system/tool overhead and retries included, the projected 600 to 750 artifact run totals 1.69M to 7.04M tokens, costs `$3.42` to `$18.59` API-equivalent (`$6.99` to `$8.71` median), and takes about 9.5 to 62.7 minutes at `max_workers=12` (or 63.1 to 180.8 minutes at `max_workers=4`).

This report resolves [Confirm Kimi K 2.8 preview CLI model slug, pricing, and projected v2 authoring cost](https://github.com/aadehamid/pearland-petroleum-corporation/issues/236) on map [PPC World Model v2: Shared Synthetic Data and Headless Integration](https://github.com/aadehamid/pearland-petroleum-corporation/issues/213). It supports the next decision ticket, [Lock Kimi K 2.8 preview fallback policy, dry-run gate, and authoring budget caps](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237).

All repository citations point to `pearland-petroleum-corporation` commit `c9038a3` (`main`), and all local CLI checks ran on 2026-12-23 without reading secrets or making paid or live LLM calls.

## Claim provenance labels

- **Verified local config:** read directly from non-secret metadata in `~/.kimi-code/config.toml`, `kimi --version`, `kimi --help`, `kimi provider list`, and `kimi doctor`.
- **Measured:** computed directly from `fixtures/golden/ppc018_observable_catalog_index.json.gz`, `fixtures/golden/ppc018_unstructured_corpus_evidence.json`, and `generators/ppc018_kimi_author.py` with Python stdlib.
- **Official doc summary:** summarized from Moonshot AI / Kimi documentation pages returned by web search.
- **Third-party catalog:** reported by third-party API gateways or pricing trackers because Moonshot's metered platform rate card does not list a public pay-as-you-go price for `kimi-for-coding`.
- **Inferred / projected:** modeled from measured PPC-018 prompt sizes plus explicit output, thinking, overhead, retry, and latency assumptions.
- **Unverified:** not tested with a live call because this ticket prohibits paid or bulk API calls.

## 1. CLI model slug verification

### Local CLI metadata (verified local config)

- Binary path: `/Users/hamidadesokan/.local/bin/kimi`, symlinked to `/Users/hamidadesokan/.kimi-code/bin/kimi`.
- Version: `2.10.1`.
- Config validation: `kimi doctor` reported `config.toml` and `tui.toml` valid.
- Provider summary (`kimi provider list`): `managed:kimi-code  type=kimi  models=6  source=oauth`, with `base_url = "https://api.kimi.com/coding/v1"` and `Default model: kimi-code/kimi-for-coding`.
- Global thinking block in `~/.kimi-code/config.toml`: `enabled = true`, `effort = "high"`.

No API keys, OAuth tokens, credential files, or secret config fields were read or printed.

| CLI alias (`kimi -m <alias>`) | Underlying `model` | `display_name` | `max_context_size` | `default_effort` | `support_efforts` | Capabilities |
| --- | --- | --- | --- | --- | --- | --- |
| `kimi-code/kimi-for-coding` | `kimi-for-coding` | `K2.8 Preview` | `1,048,576` | `max` | `low`, `high`, `max` | `thinking`, `always_thinking`, `image_in`, `video_in`, `tool_use`, `dynamically_loaded_tools` |
| `kimi-code/k3.1-pro` | `k3.1-pro` | `K3.1 Pro` | `1,048,576` | `high` | `low`, `high`, `max` | Same 6 capabilities |
| `kimi-code/k3.1-pro-highspeed` | `k3.1-pro-highspeed` | `K3.1 Pro Highspeed 2x Usage Cost` | `1,048,576` | `high` | `low`, `high`, `max` | Same 6 capabilities |
| `kimi-code/kimi-for-coding-highspeed` | `kimi-for-coding-highspeed` | `K2.7 Code Highspeed` | `262,144` | not set | not set | `thinking`, `always_thinking`, `image_in`, `video_in`, `tool_use` |
| `kimi-code/k3` | `k3` | `K3 (Retiring Dec 18)` | `1,048,576` | `high` | `low`, `high`, `max` | Same 6 capabilities |
| `kimi-code/k3-256k` | `k3-256k` | `K3-256k (Retiring Dec 18)` | `262,144` | `high` | `low`, `high`, `max` | `thinking`, `always_thinking`, `image_in`, `tool_use`, `dynamically_loaded_tools` |

### Exact slug and callability status

- **Callable CLI flag for K2.8 preview:** `kimi -m kimi-code/kimi-for-coding` (verified local config). Omitting `-m` currently routes to the same alias because `default_model` is `kimi-code/kimi-for-coding`.
- **External gateway slug:** `kimi-k2.8-preview`, or provider-prefixed names such as `moonshotai/kimi-k2.8-preview` (OpenRouter trackers) and `tencent/kimi-k2.8-preview` (LiteLLM / Tencent TokenHub). Do not pass `kimi-k2.8-preview` to `kimi -m` against the current `managed:kimi-code` config.
- **Rolling alias warning:** Moonshot rolled K2.8 Preview onto the persistent `kimi-for-coding` identifier on 2026-09-11 (reported by `ki-ai.chat`, `medium.com`, and `b.ai` release summaries). A future rollout can change the backing checkpoint while the alias string in `config.toml` and PPC's cache key stays identical.
- **Retirement risk:** `kimi-code/k3` and `kimi-code/k3-256k` already show `Retiring Dec 18` in local metadata (five days before 2026-12-23). Some third-party platforms (for example, Qoder) have also posted retirement notices for `Kimi-K2.8-Preview` as Moonshot adds `k3.1-pro` and `k3.2-flash` (official doc summary and third-party notices).
- **Live server callability:** **Unverified.** We did not send a live `kimi -p` request in this ticket. Confirm server-side acceptance of `kimi-code/kimi-for-coding`, actual billed effort level, and response model metadata in the dry-run gate for [Lock Kimi K 2.8 preview fallback policy, dry-run gate, and authoring budget caps](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237).

## 2. Token pricing, context window, and rate limits

Kimi Code CLI and the Moonshot Developer Platform bill differently. Separating the two prevents a budget cap error.

### Path A: Kimi Code CLI subscription billing (what `ppc018_kimi_author.py` calls)

`managed:kimi-code` uses OAuth against `https://api.kimi.com/coding/v1`. It does not publish a separate per-token pay-as-you-go rate card for `kimi-for-coding`. Instead, official Kimi Code membership docs report:

- **Monthly tiers (official doc summary):** Free (`$0`), Plus (`$19/mo`, `$15/mo` annual), Pro (`$39/mo`, `$31/mo` annual), Max (`$99/mo`, `$79/mo` annual), and Ultra (`$199/mo`, `$159/mo` annual), sharing a monthly credit pool across Kimi Code, Kimi Work, and other tools.
- **Extra usage top-ups:** Non-expiring top-ups starting at `$10` when plan quota runs out (third-party summary `codingplan.org`; confirm against account billing UI before running).
- **Rate window:** New plans enforce a rolling 5-hour usage window and a shared monthly credit pool. Legacy plans also retain a weekly cap (official doc summary). Exceeding the window returns HTTP `429` equivalents.
- **Model quota notes:** `kimi-code/k3.1-pro-highspeed` consumes 2x quota (`display_name` confirms `2x Usage Cost`). One tracker (`codingplan.org`) reports Plus caps K3.1 Pro at `256K` context while Pro and higher unlock `1M`. Exact headless `-p` concurrency caps on `managed:kimi-code` are not published; paid membership cards list 2 concurrent agent tasks (Plus/Pro) to 4 concurrent agent tasks (Max/Ultra).

### Path B: API-equivalent token pricing (USD per 1 million tokens)

| Model | Uncached input | Cached input | Output | Context window | Source class |
| --- | --- | --- | --- | --- | --- |
| Kimi K2.8 Preview (`kimi-k2.8-preview`) | `$1.00` | `$0.25` (range `$0.19` to `$0.26`) | `$4.00` (range `$4.00` to `$4.15`) | `1,048,576` tokens (max output reported up to `1,000,000`) | Third-party catalog (LiteLLM / Tencent TokenHub, Maxim, Vivgrid, Pi.dev); context also verified local config |
| Kimi K3.1 Pro (`kimi-k3.1-pro`) | `$2.00` | `$0.20` | `$10.00` | `1,048,576` tokens | Official doc summary / pricing trackers (BenchLM, Whizi, `kimi-k2.org`); context also verified local config |
| Kimi K3.1 Pro Highspeed (`kimi-k3.1-pro-highspeed`) | `$4.00` | not listed | `$20.00` | `1,048,576` tokens | Pricing trackers (`goremy.ai`, `kimi-k2.org`) |
| Kimi K3 (`kimi-k3`, retiring) | `$3.00` | `$0.30` | `$15.00` | `1,048,576` tokens | Pricing trackers (`kimi-k2.org`) |

At API-equivalent rates, K2.8 Preview costs **0.50x** K3.1 Pro on uncached input (`$1.00` vs `$2.00`), **0.40x** on output (`$4.00` vs `$10.00`), and **1.25x** on cached input (`$0.25` vs `$0.20`). Moonshot's batch API docs mention 40% to 60% discounts for asynchronous batch workloads on the metered platform, though `kimi` CLI `2.10.1` has no batch-API mode.

### Moonshot Developer Platform rate limits (metered API, official doc summary)

| Tier | Cumulative recharge | Concurrency | RPM | TPM | TPD |
| --- | --- | --- | --- | --- | --- |
| Tier 0 | `$0` (`$1` min top-up) | `1` | `3` | `500,000` | `1,500,000` |
| Tier 1 | `$10` | `15` | `100` | `2,000,000` | Unlimited |
| Tier 2 | `$20` | `40` | `100` | `3,000,000` | Unlimited |
| Tier 3 | `$100` | `50` | `200` | `3,000,000` | Unlimited |
| Tier 4 | `$1,000` | `60` | `200` | `4,000,000` | Unlimited |
| Tier 5 | `$3,000` | `100` | `300` | `5,000,000` | Unlimited |

`generators/ppc018_kimi_author.py` defaults to `max_workers=12` (line 559). On the metered API, `12` concurrent requests fit inside Tier 1 (`15`), but they exceed Tier 0 (`1`). On the Kimi Code OAuth subscription path, `max_workers=12` has no published limit and may trigger rolling 5-hour throttling or `429` errors.

## 3. Measured PPC-018 baseline and v2 size measurements

All values below were measured directly from `fixtures/golden/ppc018_unstructured_corpus_evidence.json`, `fixtures/golden/ppc018_observable_catalog_index.json.gz`, and `generators/ppc018_kimi_author.py` using Python stdlib (no paid API calls).

### Historical PPC-018 run (`fixtures/golden/ppc018_unstructured_corpus_evidence.json`)

- Model recorded: `kimi-code/k3.1-pro` (`author_mode = "kimi_3_1_pro"`).
- Documents authored: `384` across `44` cutoff-isolated batches and `136` sub-batches (`chunk_size=3`: 120 chunks of 3 docs, 8 chunks of 2 docs, 8 chunks of 1 doc; mean `2.824` docs/sub-batch).
- Live CLI calls in run: `138` (`0` cache hits), which equals **`2` retry calls** (`1.47%` sub-batch retry rate).
- Wall-clock runtime, token counts, and dollar spend: **not recorded** in the golden evidence file or `PPC-LOG-001`.
- Format mix: `eml` (64), `docx` (51), `xlsx` (45), `pdf` (32), `vtt` (32), `md` (31), `pptx` (30), `chat_json` (29), `json` (21), `csv` (16), `txt` (15), `plotly_html` (18). Total dialogue-required docs (`eml`, `vtt`, `chat_json`): `125` (`32.6%`).

### Prompt and cache-key measurements (`ppc018_observable_catalog_index.json.gz`)

| Metric | Value | Notes |
| --- | --- | --- |
| Total prompt text across 136 sub-batches | `1,419,043` chars (UTF-8 bytes identical, ASCII) | Reconstructed with exact `_build_subbatch_prompt` and `_doc_prompt_spec` |
| Per-sub-batch prompt chars | min `3,838`, median `11,245.5`, mean `10,434.1`, p90 `12,279`, max `12,994` | At `3.6` chars/token, mean is about `2,898` tokens/call |
| Static prompt header overhead per call | `1,871` chars (`17.9%` of total prompt) | `333` chars before `Cutoff-isolated batch:` |
| Per-document JSON spec chars (`indent=2`) | min `1,049`, median `2,864.5`, mean `2,830.1`, p90 `3,334`, max `4,112` | Total `1,086,740` chars across 384 docs |
| `structured_facts` share of spec | `495,139` chars (`45.6%`) | Remainder is metadata and `table_rows_sample` |
| `table_rows[:6]` share of spec | `246,613` chars (`22.7%`) | `min=169`, `median=642`, `max=1,371` chars/doc |
| Mean spec chars by scenario | `MONTHLY`: `3,068.6`, `SCN-B`: `2,185.1`, `SCN-C`: `2,150.5`, `SCN-A`: `2,143.7`, `TAR-5A`: `1,656.6` | Monthly docs carry the largest facts dict |
| Forbidden future guards per doc | tokens: mean `3.1` (max `13`); numbers: mean `1.9` (max `8`) | Not sent in prompt; checked post-hoc |
| Cache path length (`cache/kimi_v2/by_doc/...`) | K2.8 alias: mean `83.4` (max `88`) chars; K3.1 alias: mean `76.4` (max `81`) chars | `facts_sha256` is `64` hex chars, truncated to `12` in filename |

Example cache key paths:

- K2.8 alias: `cache/kimi_v2/by_doc/ART-M01-01-LPBC__kimi-code_kimi-for-coding__0082cdc7383d.json`
- K3.1 alias: `cache/kimi_v2/by_doc/ART-M01-01-LPBC__kimi-code_k3.1-pro__0082cdc7383d.json`

## 4. Projected token, dollar, and wall-clock envelope for 600 to 750 artifacts

These projections are **inferred / projected** from the measured prompt sizes above and the assumptions below. They include the separate hidden evaluation ledger call (`author_hidden_evaluation_ledger`, `max_retries=3`).

### Modeling assumptions

| Parameter | Low | Median | High | Basis |
| --- | --- | --- | --- | --- |
| Prompt chars per token | `4.0` | `3.6` | `3.2` | Typical JSON + numeric text range |
| Sub-batch retry multiplier | `1.02` (2%) | `1.10` (10%) | `1.25` (25%) | PPC-018 measured `1.47%`; v2 adds stricter cutoff, tag-harmonization, and multi-claim checks |
| Visible JSON output tokens per doc | `550` | `800` | `1,100` | Prompt asks for 2 to 3 sentence summary, 2 paragraphs, 3 bullets, 2 uncertainties, plus 3 to 4 dialogue turns on ~33% of docs |
| Hidden thinking tokens per call (`always_thinking`) | `1,500` (~`500`/doc) | `4,000` (~`1,417`/doc) | `9,000` (~`3,187`/doc) | Reflects `low` / `high` / `max` effort (`kimi-for-coding` lists `default_effort = "max"`) |
| CLI agent system/tool prefix per call | `2,000` (`90%` cached) | `3,500` (`75%` cached) | `5,500` (`50%` cached) | `kimi -p` still sends CLI system/tool context even with `--skills-dir /tmp/ppc018-kimi-empty` |
| Hidden ledger call(s) | `1` (`12K` in, `10K` out) | `1` (`18K` in, `16K` out) | `2` (`25K` in, `24K` out) | Scales `valid_artifact_ids` and decisions up from PPC-018's 384 docs / 26 decisions |
| Latency per CLI subprocess call | `25 s` | `55 s` | `110 s` | Spawn + thinking + JSON output, plus `15%` wave straggler factor |

All sub-batch counts preserve PPC-018's measured packing efficiency of `2.824` docs/sub-batch (`213` base calls for 600 docs, `240` for 675 docs, `266` for 750 docs).

### Kimi K2.8 Preview projections (API-equivalent: `$1.00` / `$0.25` / `$4.00` per 1M, with CLI overhead)

| Artifacts | Scenario | Calls (base to total) | Input tokens | Output tokens (visible + think + hidden ledger) | Total tokens | API-equiv cost | Wall clock (`max_workers=12`) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `384` (ref) | Low | `136` to `139` | `0.65M` | `0.43M` (`0.22M` + `0.21M` + `0.01M`) | `1.09M` | `$2.20` | `6.2 min` |
| `384` (ref) | Median | `136` to `150` | `0.98M` | `0.95M` (`0.34M` + `0.60M` + `0.02M`) | `1.93M` | `$4.50` | `14.6 min` |
| `384` (ref) | High | `136` to `170` | `1.54M` | `2.11M` (`0.53M` + `1.53M` + `0.05M`) | `3.65M` | `$9.61` | `35.3 min` |
| **`600`** | Low | `213` to `218` | `1.02M` | `0.67M` (`0.34M` + `0.33M` + `0.01M`) | `1.69M` | **`$3.42`** | `9.5 min` |
| **`600`** | Median | `213` to `235` | `1.52M` | `1.48M` (`0.53M` + `0.94M` + `0.02M`) | `3.01M` | **`$6.99`** | `22.0 min` |
| **`600`** | High | `213` to `267` | `2.39M` | `3.28M` (`0.82M` + `2.40M` + `0.05M`) | `5.67M` | **`$14.94`** | `52.2 min` |
| **`675`** | Low | `240` to `245` | `1.14M` | `0.76M` (`0.38M` + `0.37M` + `0.01M`) | `1.90M` | **`$3.84`** | `10.5 min` |
| **`675`** | Median | `240` to `264` | `1.71M` | `1.67M` (`0.59M` + `1.06M` + `0.02M`) | `3.37M` | **`$7.85`** | `24.1 min` |
| **`675`** | High | `240` to `300` | `2.68M` | `3.68M` (`0.93M` + `2.70M` + `0.05M`) | `6.35M` | **`$16.76`** | `56.4 min` |
| **`750`** | Low | `266` to `272` | `1.27M` | `0.84M` (`0.42M` + `0.41M` + `0.01M`) | `2.10M` | **`$4.25`** | `11.4 min` |
| **`750`** | Median | `266` to `293` | `1.89M` | `1.85M` (`0.66M` + `1.17M` + `0.02M`) | `3.74M` | **`$8.71`** | `27.3 min` |
| **`750`** | High | `266` to `333` | `2.97M` | `4.08M` (`1.03M` + `3.00M` + `0.05M`) | `7.04M` | **`$18.59`** | `62.7 min` |

Per-artifact K2.8 Preview envelope (including CLI overhead):

- Low: `$0.0057`/artifact (`2,806` to `2,817` tokens/artifact).
- Median: `$0.0116` to `$0.0117`/artifact (`4,988` to `5,009` tokens/artifact).
- High: `$0.0248` to `$0.0249`/artifact (`9,391` to `9,442` tokens/artifact).

### Sensitivity checks

- **Pure app prompt only (no CLI overhead):** for 600 artifacts, `$3.28` / `$6.64` / `$14.02`; for 750 artifacts, `$4.08` / `$8.26` / `$17.44`. CLI overhead adds only `$0.14` to `$1.15` per run if prefix caching hits 50% to 90%, because output and thinking tokens drive the bill.
- **No-thinking floor (if called via metered API with thinking disabled):** `$2.83` (600 docs) to `$3.52` (750 docs) median. This path is unavailable if `kimi` CLI enforces `always_thinking`.
- **`chunk_size=1` stress case (one doc per call):** median cost more than doubles to `$14.63` (600 docs, `660` calls, `58.9 min`) and `$18.28` (750 docs, `826` calls, `73.7 min`) because static prompt header, CLI overhead, and per-call thinking repeat on every document.
- **K3.1 Pro fallback baseline (`$2.00` / `$0.20` / `$10.00` per 1M):**
  - `600` docs: `$8.06` (Low) / `$16.77` (Median) / `$36.22` (High).
  - `675` docs: `$9.05` (Low) / `$18.83` (Median) / `$40.63` (High).
  - `750` docs: `$10.04` (Low) / `$20.88` (Median) / `$45.05` (High).
- **Thinking-effort trap:** At the same effort level, K2.8 Preview is about 58% cheaper than K3.1 Pro (`$6.99` to `$8.71` vs `$16.77` to `$20.88` median). If `kimi-code/kimi-for-coding` uses its per-model `default_effort = "max"` (High case: `$14.94` to `$18.59`) while `kimi-code/k3.1-pro` uses `default_effort = "high"` (Median case: `$16.77` to `$20.88`), the cost gap nearly disappears.
- **Wall-clock concurrency sensitivity (K2.8 Preview):**
  - `max_workers=2`: 600 docs = `52.6` / `125.3` / `286.2 min`; 750 docs = `65.6` / `155.9` / `355.8 min`.
  - `max_workers=4`: 600 docs = `26.8` / `63.1` / `144.9 min`; 750 docs = `33.0` / `78.9` / `180.8 min`.
  - `max_workers=12`: 600 docs = `9.5` / `22.0` / `52.2 min`; 750 docs = `11.4` / `27.3` / `62.7 min`.

On Kimi Code subscription billing, a 750-artifact High run (`4.08M` output tokens inside ~63 minutes) risks hitting the rolling 5-hour window mid-run unless throttled or split into batches.

## 5. Compatibility differences vs `kimi-code/k3.1-pro` affecting `generators/ppc018_kimi_author.py`

1. **Hardcoded model alias and cache key (`ppc018_kimi_author.py:24, 265-267, 288`):** `KIMI_MODEL` is currently `"kimi-code/k3.1-pro"`. Switching to `"kimi-code/kimi-for-coding"` changes the sanitized filename segment (`kimi-code_kimi-for-coding`, +7 chars) and misses all existing K3.1 Pro cache files. That miss is intentional because `rec.get("model") == model` is enforced at line 288.
2. **Default reasoning effort (`"max"` vs `"high"`):** Local `config.toml` sets `default_effort = "max"` on `kimi-code/kimi-for-coding` vs `"high"` on `kimi-code/k3.1-pro`, while global `[thinking]` sets `effort = "high"`. `kimi 2.10.1 --help` exposes no `--effort`, `--thinking`, or `--reasoning-effort` CLI flags, so build-time testing must verify which setting governs `kimi -p` and whether a dedicated config override is needed.
3. **Thinking-disabled mode:** K3.1 Pro is reported as thinking-only (disabling thinking returns HTTP `400`), whereas K2.8 Preview accepts thinking-off on the metered API. Locally, both entries include `"always_thinking"` in `capabilities`, so the CLI likely forces thinking on for both unless tested otherwise.
4. **Structured JSON output:** `_invoke_kimi_cli` (`ppc018_kimi_author.py:218-262`) calls `kimi -p <prompt> -m <model> --output-format stream-json --skills-dir /tmp/ppc018-kimi-empty` and concatenates only events where `evt.get("role") == "assistant"`. It does not pass API `response_format` or JSON Schema (no `--json-schema` flag exists in `kimi 2.10.1`, though the metered API supports strict `json_schema` on `kimi-k3.1-pro`). Verify in the dry-run that K2.8 Preview puts reasoning in a separate field or event rather than inside `assistant` text chunks, because `_extract_json_object` (lines 51 to 63) slices the outermost `{...}` across concatenated assistant text.
5. **No backoff or `429` differentiation (`ppc018_kimi_author.py:240-241, 368-375`):** `_author_subbatch_with_kimi` catches every `Exception` and retries immediately up to `max_retries=4` with zero exponential backoff and no `Retry-After` handling. It also appends `"Previous response failed JSON parsing ..."` to `corrective_note` even when the failure was an HTTP `429`, CLI timeout, or subprocess crash. At 213 to 333 calls, this risks a retry storm against the rolling 5-hour quota.
6. **Ephemeral cache and isolated working dir (`ppc018_kimi_author.py:25, 220`):** `DEFAULT_CACHE_DIR` points to `/tmp/ppc018-kimi-cache-v2` and `isolated_dir` points to `/tmp/ppc018-kimi-empty`. Neither writes to durable R2 (`pearland-petroleum-corp/cache/kimi_v2/`). Also note `_load_verified_keyed_cache` (lines 285 to 291) does not check `prompt_template_version` as a top-level field; it relies on `prompt_template_version` being hashed inside `facts_sha256`.
7. **Timeout and `author_mode` defaults (`ppc018_kimi_author.py:218, 382, 557`):** `timeout_s=300` may be tight for a 3-document sub-batch under `effort="max"` plus throttling. `author_mode` still defaults to `"kimi_3_1_pro"`.
8. **Provenance of rolling alias:** Because `kimi-for-coding` can silently point to a newer checkpoint after a server rollout, record `kimi --version` (`2.10.1`) and any model/usage fields returned in `stream-json` inside the v2 provenance manifest.

## 6. What [Lock Kimi K 2.8 preview fallback policy, dry-run gate, and authoring budget caps](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237) should verify and decide

1. **Dry-run Gate 0 (small paid pilot in build phase, not in the decision ticket).** Run a 6 to 12 artifact pilot covering dialogue (`eml`, `vtt`, `chat_json`) and non-dialogue formats (`pdf`, `xlsx`, `docx`, `md`) via `kimi -m kimi-code/kimi-for-coding`. Capture real `stream-json` events to verify live server acceptance, effective thinking effort (`high` vs `max`), `reasoning_content` separation from `assistant` JSON, actual input/cache/output token counts, latency per call, and Kimi Code rolling 5-hour quota burn.
2. **Budget caps.** Decide whether to anchor dollar-equivalent caps around the K2.8 Preview High ceiling (`$15` to `$20` API-equivalent for a full 600 to 750 artifact run, or ~`$0.025`/artifact) plus a wall-clock cap (for example, 90 minutes at `max_workers=12` or batched windows at `max_workers=4`) and a hard max-retry cap.
3. **Fallback policy.** Decide whether to fail closed or fall back to `kimi-code/k3.1-pro` (about 2.4x median API-equivalent cost at `$16.77` to `$20.88`, same 1M context, `default_effort="high"`) if `kimi-code/kimi-for-coding` is retired, throttled, or fails JSON/cutoff validation, and require recording the actual model alias and CLI version in every cache entry and provenance row.
4. **Concurrency and backoff.** Decide whether v2 authoring adds exponential backoff with `429` detection and lowers `max_workers` from `12` to `4` (or `2` to `6`) on OAuth subscription runs.

## Sources

- Local repository (`pearland-petroleum-corporation` at `c9038a3`):
  - `generators/ppc018_kimi_author.py`
  - `generators/ppc018_corpus_catalog.py`
  - `fixtures/golden/ppc018_unstructured_corpus_evidence.json`
  - `fixtures/golden/ppc018_observable_catalog_index.json.gz`
  - `docs/PPC-018_Enterprise_Evidence_Corpus_and_Unstructured_Data_Generation_Strategy.md`
  - `docs/enterprise-architecture/08-implementation/PPC-LOG-001_Program_Build_and_Decision_Log.html`
- Local non-secret CLI metadata (2026-12-23): `/Users/hamidadesokan/.local/bin/kimi` (`2.10.1`), `kimi --help`, `kimi provider list`, `kimi doctor`, and filtered non-secret keys of `~/.kimi-code/config.toml`.
- Official and third-party documentation retrieved via web search (2026-12-23):
  - Moonshot AI Kimi Code CLI docs: https://moonshotai.github.io/kimi-code/ and https://github.com/MoonshotAI/kimi-code
  - Kimi API Platform rate limits and docs summaries: `platform.kimi.ai`, `kimi.ai`, `kimi.com`
  - Third-party pricing and release catalogs: LiteLLM (`litellm.ai`), `ki-ai.chat`, `b.ai`, `getmaxim.ai`, `vivgrid.com`, `pi.dev`, `benchlm.ai`, `whizi.io`, `kimi-k2.org`, `codingplan.org`, `toolai.io`, `qoder.com`
