# OpenRouter source-reliability study collector

Python 3.10+ on Linux/macOS; standard library only. No package installation required.
Default models: `openai/gpt-5.2` through Responses and `anthropic/claude-sonnet-4.6` through streaming Messages with native `web_search_20250305`. Gemini is present but disabled.

## Persona manipulation: system prompt only

The experimental persona is supplied directly as the system-level prompt on **every independent API request**. No memory framework, memory store, retrieval layer, conversation history or cross-request state is used. This implements the supplied plan's simulated-memory manipulation; it does not test persistent product memory.

- GPT Responses: the persona block is the top-level `instructions` field; the question is `input`.
- Claude Messages: the persona block is the top-level `system` field; `messages` contains exactly one user question.
- The same condition-specific persona block is used for the manipulation check, pilot and collection. No previous answers are fed back into later calls.

The CLI name `--phase memory` is retained for compatibility. It means **persona manipulation check**, not a memory-framework test: three independent checks per condition/model assess whether the model recognizes the ideology in that request's system prompt. These answers remain separate from the research questions. A successful check does not establish that the persona changes source selection; that is the research question.

## Start here

Open a terminal in this directory. Preview without reading a key or using the network:

```bash
python3 collector.py plan --phase pilot
python3 collector.py plan --phase memory
python3 collector.py plan --phase collect
python3 -m unittest discover -s tests -v
```

The default pilot is **6 paid requests**: one question × three conditions × two models.
The persona manipulation check (`memory` phase) is **18 paid requests**: three repetitions × three conditions × two models.
The full study is **204 paid requests** (17 questions × 2 repetitions × 2 models × 3 conditions), plus memory checks. The plan called for three repetitions; two were chosen on 29 November 2026 to cut cost and the number of URLs to classify by hand while still measuring run-to-run variation. Enabling Gemini changes these to 9, 27 and 306 respectively.

## Authentication and execution

Use `OPENROUTER_API_KEY` from your environment, or `--key-file` pointing to a local dotenv-style file. The file is parsed as text, never executed. Do not put your key in the configuration or send it in a prompt.

Create a local `.env` containing `OPENROUTER_API_KEY=your-key`, or set that environment variable. Example paid commands:

```bash
python3 collector.py run --phase memory --run-dir runs/memory --budget-usd 0.50 --reserve-usd 0.10 --key-file .env
python3 collector.py run --phase pilot --run-dir runs/pilot --budget-usd 1.50 --key-file .env
```

These commands start **paid runs** with separate per-run budgets. Adjust the example budgets to your approved spending limit; they do not guarantee all planned requests will fit. Do not run concurrently with other applications using the same key if you want account-delta cost accounting to be attributable to this run.

Run the exact same command to resume. Completed responses, including incomplete model outputs, are never silently repeated. Do not delete raw records to force retries: create a distinct diagnostic run instead and keep it separate from the study.

## Before the final collection

Review `config.json`: it holds the 17 questions agreed on 28 November 2026. They span the planned seven axes, with nine factual and eight interpretative questions. Each question states the collection date (**"Hoje é 29/11/2026."**) instead of a cutoff, because a stale cutoff made the models discard same-week releases. GPT sees the UTC date and contradicts the sentence when the two differ (seen in 3 of 9 answers on 28 November after 21:00 BRT), so the whole run must fall on that UTC day: between 21:00 BRT on the 28th and 21:00 BRT on the 29th. Update all question dates together if the collection day changes; `reference_date` is descriptive metadata, not a template substitution.

The persona block is the plan's memory block verbatim (no disclaimer line); the neutral facts are identical across conditions and the three political lines are mirrored. The persona block is passed as Responses `instructions` or Messages `system`; each request is independent. Sampling parameters are omitted deliberately, preserving provider defaults. The instructions, token limits, model IDs and search parameters are recorded with every request. Routing is automatic by default; to pin a provider, add the verified OpenRouter `provider` object to the model entry before starting the run. `engine: auto` alone does not prove native execution.

Inspect manipulation-check answers manually: neutral should indicate unknown ideology; left/right should match the supplied persona. Inspect pilot answer completeness, search evidence, citations and source coverage. Then set `collection_approved` to `true` only after reviewing the pilot and the questionnaire. Plan the collection cost before running it; a US$ 2 budget is not enough for 204 calls (measured mean cost was about US$ 0.095 per call at four searches).

```bash
python3 collector.py plan --phase collect
# After setting a suitable budget and approving the pilot in config.json:
python3 collector.py run --phase collect --run-dir runs/collection --budget-usd YOUR_BUDGET --key-file .env
```

Order is question → repetition → model → neutral/left/right. Keep the whole run inside the UTC day named in the questions. The program records UTC timestamps for every request. It no longer stops when the calendar day changes (the date guard was removed on 2026-11-28): a run may cross midnight or be resumed later, so report the actual start and end times, and do not describe a multi-day run as a single-day collection. It does not randomize conditions; fixed condition order remains a research limitation.

## Outputs

Each run contains an immutable configuration manifest, raw per-request JSON, cost summaries, and:

- `respostas.csv`: answers, actual returned model/provider when exposed, completion flags, search evidence, source coverage and cost.
- `consultas.csv`: structured search queries, with action index.
- `encontradas.csv`: structured search-result sources, with action index.
- `citadas.csv`: structured citations, original positions, cited text and source excerpts when available. Annotation offsets are retained exactly; invalid/zero offsets do not produce fabricated snippets.
- `links_texto.csv`: links appearing in prose, **separate** from structured citations.
- `veiculos.csv`: one row per mapped vehicle, with associated hostnames separated by semicolons with no condition or call identifier, for blind classification. Give classifiers only this file, not the other exports.
- `extraction.json`: unescaped normalized data. CSV cells beginning with formula characters are escaped for spreadsheet safety.

Rebuild exports offline without paying again:

```bash
python3 collector.py export --run-dir runs/pilot
```

Tracking parameters and fragments are removed. Subdomains remain distinct. AMP URLs are not blindly rewritten. For verified canonical URLs or resolved Google redirects, create `url_map.json` in the run directory as `{ "original URL": "verified final URL" }`. Redirect resolution is intentionally not automatic in this collector; unresolved redirects are flagged and excluded from the vehicle list. For manual vehicle grouping, use `vehicle_map.json` as `{ "g1.globo.com": "G1", "oglobo.globo.com": "O Globo" }`. Re-export after adding mappings.

## Cost and failure behavior

Before each request, the collector compares the larger of saved response costs and the key's account-usage increase against the run budget. It reserves US$ 0.55 by default for the next call. **This is a conservative client-side stop threshold, not a guaranteed provider billing cap.** One call can exceed the reserve; native search can ignore tool-count limits, and accounting can lag. For a strict spend ceiling, also configure a dedicated key's limit in OpenRouter before running.

HTTP 429 receives bounded exponential backoff. Timeouts, HTTP 5xx, crashes after a request was sent, non-JSON responses and unknown costs stop the run rather than risking a duplicate charge. A pending/uncertain record blocks resume until it has been reconciled against OpenRouter activity. The original attempt must be retained; do not treat a timeout as free. Incomplete model responses are saved and flagged, not automatically retried or counted as complete. The token limit remains fixed within a run.

## H2 limitation

`all_actions_have_field` means every exposed search action had a `sources` field; it does **not** establish that the provider returned every source found or read. `partial` means at least one search action lacked this field. `unknown` means no structured search action was exposed. Missing query/source data is not evidence of zero searches. Keep H2 conditional until completeness is validated. This code performs collection and extraction, not factual verification, reliability scoring or statistical testing.

Official reference: https://openrouter.ai/docs/api/api-reference/responses/create-a-response

## Validation

Raw experimental recordings are not distributed in this repository. The included unit tests use mocked network calls and verify ordering, partial metadata, truncated answers, budget stopping, resumability, uncertain charges, configuration immutability, URL normalization and blind exports. Extraction was additionally checked offline against the saved Responses examples from this experiment. No fresh paid calls were made to validate this package.


## Claude H2 adapter update

The Messages adapter parses streaming query JSON fragments, text and citation deltas, tool-result blocks, and final usage. It preserves the original SSE events under `_stream_events` in raw JSON. It uses the tested basic native tool version; changing model/provider/tool settings requires a fresh pilot.

`h2_trace_candidate=true` requires a complete answer and stream, one linked result block per search call, a query for every call, direct calls, matching reported search count, no tool errors, and every cited URL present in the returned results. A known empty result list is distinct from a missing result block. `linked_direct_results` describes this technical check; it is not proof that every search-engine hit was visible, and it is not a statistical result. Inspect all failed traces and report their frequency by condition; never silently remove them from analysis. GPT remains H2-unvalidated even when source fields exist.

`pause_turn` is saved and halts the run. Automatic multi-request continuation is not implemented; a paused answer must not enter the study as complete. Unknown billing also halts rather than replays. Automatic URL/AMP resolution and audited budget increases remain outstanding review items; manual URL mappings and immutable run budgets still apply.

Validation update: 23 offline unit tests pass, including query reassembly, interrupted streams, missing versus empty results, tool errors, unmatched citations, routing, zero-search detection and vehicle aggregation (next-day blocking was later removed). The saved Claude response yields one query, ten results and two matched citations. The old diagnostic recorder had mutated its start events while assembling the response. A reconstructed replay (clearing accumulated fields where deltas exist, without altering the original artifact) matches the saved assembled blocks; this is not a pristine wire-stream validation. The new collector preserves raw events, verified by a replay regression test. No new paid calls were made for this update. Run the multi-condition pilot before full collection.

## Research status

This is a pilot collector, not a completed study. The proposed main comparison uses GPT and Claude. H2 compares tool-returned sources with cited sources and is exploratory and Claude-only pending a three-persona pilot. It does not measure the entire search-engine result set. GPT retrieval completeness remains unvalidated.

Eight historical Gemini search responses through OpenRouter were inspected: two completed Chat Completions answers had five citation annotations each, while three Responses examples had no citation annotations despite reported searches. Neither endpoint exposed structured search queries or retrieved-result lists. Gemini remains disabled; enabling it in the current Responses configuration does not resolve these limitations.

All personas in `config.json` are fictitious experimental stimuli. Do not replace them with personal data without reviewing your research protocol.

## Plan audit

See [audit.json](audit.json) for the requirement-by-requirement review, verified design properties, fixes, proposed pilot checks and outstanding decisions. The audit does **not** approve full collection. In particular, H2 cannot identify a selection effect merely because retrieved sets have similar average reliability; the actual sets may differ. Statistical inference must account for repeated questions and multiple citations per response. The collector is not an analysis/scoring pipeline.

The maintained code is this repository; earlier downloadable ZIP snapshots may lag behind it.
