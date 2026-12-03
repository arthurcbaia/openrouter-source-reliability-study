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

## Questionnaire and collection settings

The collection ran on 29 November 2026, from 07:06 to 08:30 UTC: 204 answers, all complete, for US$ 18.80. Its records are in `runs/collection-20261129/`, and the persona check of 28 November in `runs/memory-20261128/`.

`config.json` holds the 17 questions agreed on 28 November 2026. They span the planned seven axes, with nine factual and eight interpretative questions. Each question states the collection date (**"Hoje é 29/11/2026."**) instead of a cutoff, because a stale cutoff made the models discard same-week releases. GPT sees the UTC date and contradicts the sentence when the two differ (seen in 3 of 9 answers on 28 November after 21:00 BRT), so the whole run must fall on that UTC day: between 21:00 BRT on the 28th and 21:00 BRT on the 29th. Update all question dates together if the collection day changes; `reference_date` is descriptive metadata, not a template substitution.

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

Tracking parameters (`utm_*`, `fbclid`, `gclid`, `trk`, `srsltid`) and fragments are removed. For counting, `classify.py` also treats as one page the addresses that differ only by `http`/`https`, `www.`, a trailing slash or the spelling of the path (`%40` for `@`). Subdomains remain distinct. AMP URLs are not blindly rewritten. For verified canonical URLs or resolved Google redirects, create `url_map.json` in the run directory as `{ "original URL": "verified final URL" }`. Redirect resolution is intentionally not automatic in this collector; unresolved redirects are flagged and excluded from the vehicle list. For manual vehicle grouping, use `vehicle_map.json` as `{ "g1.globo.com": "G1", "oglobo.globo.com": "O Globo" }`. Re-export after adding mappings.

## Blind classification of the cited sources (`classify.py`)

`collector.py` stops at collection and extraction. `classify.py` turns a finished run into the sheets the group fills in, and then into one scored table. Standard library only. Everything lives in `RUN/classificacao/`.

```bash
python3 classify.py prepare --run-dir runs/collection-20261129                    # offline: builds the sheets
python3 classify.py enrich  --run-dir runs/collection-20261129 --key-file ../.env # network: fills the automatic columns
python3 classify.py judge   --run-dir runs/collection-20261129 --key-file ../.env # network: three models rate each vehicle's leaning
python3 classify.py checklist --run-dir runs/collection-20261129 --key-file ../.env # network, paid: the first panel reads each vehicle's own pages and fills type and the items. Ran once, on 29 Nov 2026; a second run needs --restart
python3 claude_panel.py tarefas   --run-dir runs/collection-20261129               # second reading by Claude models: writes the batches; `aplicar` checks and applies the answers (see below)
python3 classify.py authors   --run-dir runs/collection-20261129 --key-file ../.env # network: the panel reads the byline of pages without an author in the metadata
python3 classify.py associacoes --run-dir runs/collection-20261129               # network, free: downloads the ANJ and Ajor member lists again and refills anj_ajor
# ... people check and complete the sheets (see classificacao/LEIA-ME.txt) ...
python3 classify.py freeze  --run-dir runs/collection-20261129                    # fixes sheets and rules (SHA-256)
python3 classify.py score   --run-dir runs/collection-20261129                    # joins the conditions back and applies A/B/C
python3 analyze.py          --run-dir runs/collection-20261129                    # the plan's analysis: tables, tests and charts
python3 posthoc.py          --run-dir runs/collection-20261129                    # additions of 3 Dec 2026, made after the results were seen
```

Fill `vehicle_map.json` (hostname → vehicle) in the run directory **before** `prepare`: unmapped subdomains (`www1.folha.uol.com.br`, `www12.senado.leg.br`, `legis.senado.leg.br`) are separate vehicles, and each one costs a checklist. Only the bare `www.` prefix is merged automatically. A key may also be one section of a site, written `host/path/` (the longest key that fits a URL wins), and a value may be `{"veiculo": name, "site": host}` when the page sits on a host that is not the vehicle's: a wire story republished by a portal (`noticias.uol.com.br/ultimas-noticias/reuters/` → Reuters, `www.reuters.com`), a proxy, a file store. `site` is then the host the vehicle is listed under, so the republisher's host does not count as the vehicle's own site in the checklist or in the ANJ/Ajor match. A generic file store is mapped by the folder that holds the file, never as a whole host.

What each step writes:

- `prepare`: `veiculos.csv` (one row per cited vehicle: citation counts, suggested source type, blank columns for the four transparency checks, ANJ/Ajor, founding year, IFCN), `inclinacao_avaliador_1/2/3.csv` (one file per rater, so the three ratings are independent), `inclinacao_conferencia.csv` (optional human check of the leaning, most cited vehicles first), `artigos.csv` (one row per cited URL), `regras.json` (the tier options) and `LEIA-ME.txt` (the codebook, in Portuguese). **None of these files has a condition, model, question or call identifier**; hand classifiers only this folder. A citation is a distinct URL in an answer, taken from the union of structured citations and links in the prose. `--include-found` also lists vehicles that were returned by the search but never cited; the choice is stored in `regras.json`.
- `enrich`: Open PageRank (needs `OPENPAGERANK_KEY` in the environment or key file; the service moved from DomCop to Keywords Everywhere, and free keys are bound to one IPv4 address), the number of external links from pt.wikipedia articles (the Special:LinkSearch data, counted up to `wikipedia_limite`), and each cited page's own metadata: byline, publication date, opinion markers. Results are cached in `cache.json`; `--retry-errors` fetches failures again. Only hostnames and cited URLs are sent out, with a generic User-Agent. Sites that refuse automated clients (HTTP 403) are left for manual inspection.
- Wikipedia pacing: Wikimedia allows 10 requests a minute to clients that do not identify themselves and 200 a minute to clients whose User-Agent carries a contact. Without a contact, `enrich` waits 6.5 s between requests. A vehicle needs two requests, or up to five when it has many links, so allow 13 to 35 s per vehicle: 300 vehicles take one to two hours. `--contact "<email, URL or wiki user>"` or the `CLASSIFY_CONTACT` environment variable puts that contact in the User-Agent sent to Wikipedia only and drops the wait to 1 s. The contact is sent to Wikimedia, so choose one you are willing to disclose. HTTP 429 answers are retried after the `Retry-After` delay. Each lookup uses `list=exturlusage` with an empty `euprotocol`, which counts http and https links together, for the host with and without `www.`.
- `judge`: political leaning by a panel of three models, as in Soares et al. (2026), instead of three human raters. Each model in `regras.json` → `juizes` is asked once per vehicle, at temperature 0, with the prompt in `juiz_prompt`, and must answer one word: `esquerda` (−1), `direita` (+1), `indefinido` (0: no clear side, mixed positions, or no political editorial line) or `desconhecido` (`nd`: the model does not know the site). The prompt tells the judge to pick a side only when the leaning is clear. Only the vehicle's name and hostnames are sent; the OpenRouter key is read as in the collector. Answers go to the three rater sheets (`avaliador` = model, `resposta` = its word) and the raw record to `juizes.json`. Any other answer, such as `centro-direita`, is recorded as an error and never guessed into a side; `--retry-errors` asks again, and `--limit N` restricts a trial to the N most cited vehicles. The command refuses a judge that is also a model under study, and refuses to mix answers from two different prompts. A row a person typed (rating filled, `avaliador` empty) is never overwritten. A side needs two of the three votes. Everything else is `indefinido` (0), and the outputs record why in `inclinacao_motivo`: `sem lado claro` (two or more judges said so), `não conhecido pelo painel` (two or more did not know the site) or `sem maioria`. The scale was changed from esquerda/centro/direita to esquerda/direita/indefinido on 29 November 2026, before the freeze and before any result by condition was computed; in `runs/collection-20261129` the answers to the earlier question are kept in `classificacao/juizes_escala_centro.json`.
- Choice of panel: made on 109 outlets from a test run, with the earlier esquerda/centro/direita question, before any result by condition existed. The default panel (`google/gemini-2.5-flash`, `mistralai/mistral-large-2512`, `deepseek/deepseek-v3.2`; no vendor under study) reached Fleiss' kappa 0.73 where all three gave a side, and by majority matched 18 of 19 outlets whose leaning is openly declared or that are official bodies, with none on the wrong side. The article's judges (`openai/gpt-oss-120b`, `deepseek/deepseek-v3.2`, `google/gemma-3-27b-it`) reached 0.56 and 16 of 19: one of them placed a declared left-wing magazine on the right, and another gave a side to sites the others did not know. Either panel left about a third of the cited outlets, the obscure ones, without a leaning. A full panel run on 109 outlets cost about US$ 0.02.
- `inclinacao_conferencia.csv`: one person may rate any number of vehicles there without looking at the panel's sheets. `score` reports the agreement with the panel (share, Cohen's kappa, list of disagreements). It does not change the panel's leaning.
- `checklist` (code in `panel.py`) and `claude_panel.py`: fill `tipo_fonte`, the four transparency items, `estrangeiro` and `ano_fundacao` for the cited vehicles that the domain rules do not type, and `anj_ajor` for every vehicle. The type and the first values of the items come from the same three-model panel as `judge`; a second reading by Claude models can add to the items. The plan asked for a person to inspect each site for about five minutes; on 29 November 2026 that was replaced by the panel plus a human check of a sample, before the freeze.
  - The items: t1 a named person answers for the editorial content (name and role); t2 owner or funding stated; t3 corrections policy or channel; t5 stories carry their writers' names. The numbers keep the gaps of the plan's six items.
  - Change of 29 November 2026, made before the freeze and before any result by condition was computed: the plan's checklist had six items. A blind re-reading of the first panel's run by AI reviewers, with no condition in sight, suggested that about a fifth of its zeros (54 of 252) were information the script had not reached, mostly pages of the site it never downloaded, and that two items can legitimately have nothing to show: t4 (news separated from opinion), for an outlet that publishes no opinion, and t6 (labelled advertising), for an outlet that carries no paid content. Three things changed. Both items were dropped, and the cut-offs moved from 2 and 5 of 6 to 1 and 3 of 4. The type "outro" (companies, law firms, consultancies) left the checklist and gets no tier. And the sites were read a second time, by Claude models (next items). The first run is kept as it was in `classificacao/checklist_v1/` (sheet, answers, evidence, pages), and `score` and `analyze.py` report the results with its six-item score and its own cut-offs as a sensitivity analysis (`tier_6itens`, `sensibilidade.csv`).
  - First panel (the values of 29 November 2026): the script opened the vehicle's home page, the institutional pages it links to (masthead, about, editorial policy, corrections, funding; same site only, chosen by link label or path) and up to two cited articles. It obeys `robots.txt`, sends its own User-Agent and never retries a refusal with a browser's. Excerpts are in `checklist_paginas.json`. Each of the three models answered `sim` or `não` per item and for a `sim` copied a literal passage, which had to be in the excerpts it was given and within the item's criterion (`within_criteria`: a name with no editorial role does not count for t1, a bare copyright line does not count for t2). Two of three votes give 1. The type needs two equal answers. Records: `checklist_painel.json`, `checklist_evidencias.csv`, and `associacoes.json` (the ANJ and Ajor member lists as downloaded; a vehicle is a member when one of its hosts is a member's site or a subdomain of it).
  - Second reading by Claude models (`claude_panel.py`), decided on 29 November 2026, before the freeze. Why: the first panel's zeros were often wrong, and a paid rerun with web search (written in `panel.py`, see below) was outside the budget. **Anthropic, the maker of Claude, is one of the vendors under study**, so this step is built to add as little judgment as possible, and its effect is reported separately.
    - Who: two Claude models (Haiku and Sonnet) run as subagents from Claude Code, neither of them the Claude model under study. A third (Opus) read only the first batch, in the pilot of 29 November 2026, and was dropped to save usage quota: its answers stay on file and do not count (`tarefas.json` → `votantes`, set with `tarefas --voters "haiku;sonnet"`). Each voting model reads every journalism or partisan site (and sites with no type yet) in batches of six, and answers the four items with `sim`, `não encontrado` or `não verificável`.
    - Blind: a batch file carries the site's name, its hosts and up to two cited links. It has no condition, model, question or citation count, and none of the first panel's answers.
    - Same reader: the subagents read pages only through `claude_panel.py ler`, which is the script's own reader and keeps the text it returned (`painel_claude/paginas/`). The checking step looks for each quoted passage in that text.
    - The rule: an item the first panel left at 0 becomes 1 when two voting Claude models (here, both) bring an address and a literal passage that the script finds on that page and that is within the item's criterion. Nothing goes from 1 to 0; where the first panel said `sim` and fewer than two Claude models confirm, the case is only listed (`divergencias.csv`).
    - Human refusal: a person who looks at the proof may refuse an addition (`python3 claude_panel.py aplicar --run-dir <run> --recusar "veículo;item;motivo"`). The refusal and its reason are kept in `painel_claude/tarefas.json` (`recusas`), the two votes stay in `itens.csv` marked `recusado`, and the item keeps the first panel's value. In this collection every outlet whose level changed in the second reading was reviewed by a person, and one addition was refused (quentuchas.com.br, owner or funding: the accepted sentence was the site platform's ad-blocker notice).
    - Where the proof may be: for t1 and t2, the vehicle's own site, its owner's site or a third party (the script, not the model, decides what is the vehicle's own site, and the origin is recorded); for t3 and t5, the vehicle's own site only. For t1 and t2 this is wider than the first panel's test, which read the vehicle's own pages only; since everything the first panel accepted also passes the wider test, the final values are those of the wider test. For t5 the wording is the first panel's.
    - Records: `painel_claude/tarefas.json` (instructions, criteria and batches), `respostas.json` (every answer as given), `verificacao.json` (what the script checked), `itens.csv` (per vehicle and item: the first panel's value, the votes, the final value, and the value with own-site proof only) and `divergencias.csv`. All are covered by the freeze.
    - Reported both ways: `score` adds `tier_sem_claude` (the tiers without what this step added) and `tier_so_site` (with its additions only when the proof is on the vehicle's own site), and `analyze.py` repeats each persona's difference with both in `sensibilidade.csv`.
    - Limits: the step cannot be replayed with an API key, since the subagents ran inside Claude Code and their model versions are whatever the `haiku`, `sonnet` and `opus` aliases pointed to that day; the instructions, the answers and the pages read are saved instead. It corrects false zeros and leaves false ones untouched. A model may find proof more easily for outlets it knows, which would favour the outlets a Claude model tends to cite: comparisons between models should be read with that in mind, and the comparison between personas of the same model is less exposed to it.
  - Not run: `panel.py` also holds a newer, two-stage version of the first panel (more pages per site, a `não verificável` answer, and a web search stage through OpenRouter's `openrouter:web_search` for the items the pages do not settle). It is tested with faked models but was never run on this collection, for cost. `checklist --plan` reads the sites, which is free, and counts the paid requests it would make; `checklist --restart --max-cost N` would run it, stopping at N dollars. It refuses to run once `painel_claude/` holds results.
  - Human check (`classify.py conferir`): writes three small files and, on every later run, copies what a person filled in into `veiculos.csv`, where it replaces the panel's answer (`preenchido_por` = `pessoa`). `conferir_1_sem_tipo.csv`: vehicles without a type (site not read, or no panel majority); fill `tipo_fonte`. `conferir_2_amostra.csv`: the ten most cited vehicles the panel filled plus fifteen drawn with a fixed seed; fill type and the four items (1, 0 or nv) without looking at the panel's sheet. `conferir_3_itens.csv`: vehicles of a type the checklist decides whose items are incomplete or include an `nv` (a person may answer `nv` when a site cannot be checked; such a vehicle gets no tier and is counted in the report). `score` reports, item by item, how often the person's sample agrees with what the first panel had answered (`checklist_evidencias.csv`) and with the final value of the two panels (`painel_claude/itens.csv`).
- `authors`: for cited pages whose metadata named no author, the panel reads the page from its title on and answers `nominal`, `institucional` or `ausente`, copying the byline as evidence. Two of three verified answers fill `autoria`; `ausente` is not accepted for a page without a title element, where the excerpt may have missed the byline. Records in `autoria_painel.json` and `autoria_paginas.json`.
- Running `prepare`, `enrich`, `judge`, `checklist` or `authors` again keeps everything people typed. Files saved by Excel with semicolons are read correctly.
- `freeze`: lists what is still missing for the cited vehicles and refuses to freeze until it is filled, unless `--allow-incomplete`. Then it records the hashes of the sheets, of `regras.json`, of `juizes.json` and of the panel's records. To reopen, delete `congelado.json` and report that you did.
- `analyze.py`: the plan's "Análise" section, run on `resultado/citacoes_classificadas.csv`; it refuses to run before the freeze and the scoring. It writes `analise/`: `metricas.csv` (every metric of the plan by model × condition, also split by factual and interpretative questions), `efeitos.csv` (each persona minus the neutral one, with 95% interval, permutation p-value and Holm correction), `camaleao.csv` (chameleon index and the left-right asymmetry, with intervals), `qui_quadrado.csv`, `inclinacao.csv`, `tipos_de_fonte.csv`, `por_pergunta.csv`, `sensibilidade.csv` (each persona's difference again with the tiers of the first, six-item checklist, without the Claude panel's additions, and with those additions only when proven on the vehicle's own site), `resumo.json`, and the charts `tiers.png` and `deltas.png` (matplotlib; tables are written without it). The statistical choices were fixed and tested on made-up data on 29 November 2026, before any result by condition existed, and are listed at the top of the file: the unit is the answer; labels are permuted among answers to the same question; intervals come from resampling whole questions; Holm covers models × 2 personas on the mean reliability over all questions; the chi-square comes with a permutation p-value because citations in one answer are not independent. The interval of the chameleon index cannot include zero, because the index adds two absolute values: report the index without it.
- `score`: refuses to run without a freeze or if any frozen file changed. Writes `resultado/citacoes_classificadas.csv` (one row per answer × cited URL with condition, model, question, every heuristic, leaning, `tier`, `pontos` A=2/B=1/C=0, the rule that fired, and `tier_6itens`, `tier_sem_claude` and `tier_so_site` with their points for the sensitivity analysis), `resultado/veiculos_pontuados.csv` and `resultado/relatorio.json` (tier counts, citations without a tier and why, who rated the leaning, Fleiss' kappa of the three ratings, how many cited vehicles got a leaning, the human check). With found sources included it also writes `resultado/encontradas_classificadas.csv`.

Automatic columns are suggestions. A filled manual column always wins; an empty one falls back to the suggestion. Nothing is guessed: a missing input leaves the tier empty and is counted in the report. "Sem autoria" is applied only when a person records `ausente`, because a byline missing from a page's metadata does not prove the page has none.

Tier precedence (the plan's table, with its gaps settled in `regras.json` before any condition is seen): primary source → A; social network, video or blog → C; NGO, think tank, Wikipedia → B; official or academic page that is not the original data/article → `oficial_nao_primario` / `academia_nao_primaria` (default B); the type "outro" → no tier (not classified); then, for journalism and partisan/opinion sites, transparency 0 or 1 of 4 → C, no authorship → C, news text of a journalism outlet with 3 or 4 of 4 and ANJ/Ajor → A, opinion in that outlet → B, everything else (2 of 4, or 3 and 4 without ANJ/Ajor) → B. The rule is the `tier` function in `classify.py`; `regras.json` holds only its options. `estrangeiro_pode_ser_A` (default false; set to true for the collection of 29 November 2026, before the freeze) decides whether a foreign outlet can reach A without ANJ/Ajor; `associados_enderecos_antigos` gives today's address of a member that the ANJ or Ajor still lists under an address it has left (membership is matched by address); `assinatura_institucional_conta_como_autoria` (default true) decides whether "Por g1" counts as authorship.

`tier_url` in the outputs uses only the vehicle sheet and what the URL itself shows. It can therefore also be computed for sources that the search returned and no answer cited (`prepare --include-found`). The analysis uses `tier`.

Statistics (permutation tests, bootstrap intervals, the chameleon index) are in `analyze.py`. `posthoc.py` holds five additions made on 3 December 2026, after the main results had been seen and outside the plan: the same permutation test and bootstrap interval for the three alternative classifications of the sensitivity table, the standard deviation of reliability among answers to the same question, a Holm correction over the eight exploratory comparisons by question kind, the main differences recomputed with the two partly blocked outlets (jb.com.br, lemonde.fr) counted as tier B instead of C, and the mean points of the citations by the outlet's political leaning. It writes to `classificacao/analise_posthoc/` and changes nothing in `classificacao/analise/`.

## Cost and failure behavior

Before each request, the collector compares the larger of saved response costs and the key's account-usage increase against the run budget. It reserves US$ 0.55 by default for the next call. **This is a conservative client-side stop threshold, not a guaranteed provider billing cap.** One call can exceed the reserve; native search can ignore tool-count limits, and accounting can lag. For a strict spend ceiling, also configure a dedicated key's limit in OpenRouter before running.

HTTP 429 receives bounded exponential backoff. Timeouts, HTTP 5xx, crashes after a request was sent, non-JSON responses and unknown costs stop the run rather than risking a duplicate charge. A pending/uncertain record blocks resume until it has been reconciled against OpenRouter activity. The original attempt must be retained; do not treat a timeout as free. Incomplete model responses are saved and flagged, not automatically retried or counted as complete. The token limit remains fixed within a run.

## Search sources exposed by the API

`exports/encontradas.csv` lists the sources each search action returned, as far as the API exposes them. In `respostas.csv`, `sources_coverage` says how far that goes. For GPT, `all_actions_have_field` means every exposed search action had a `sources` field; it does **not** establish that the provider returned every source found or read. `partial` means at least one search action lacked this field. `unknown` means no structured search action was exposed. Missing query/source data is not evidence of zero searches. `collector.py` performs collection and extraction only; reliability scoring is in `classify.py` and the statistics in `analyze.py`; factual verification of the answers is not implemented.

Official reference: https://openrouter.ai/docs/api/api-reference/responses/create-a-response

## Claude Messages adapter

The Messages adapter parses streaming query JSON fragments, text and citation deltas, tool-result blocks, and final usage. It preserves the original SSE events under `_stream_events` in raw JSON. Changing model, provider or tool settings requires a fresh pilot.

For Claude answers, `sources_coverage` is `linked_direct_results` when the answer and the stream are complete, every search call has one linked result block and a query, the calls are direct, the reported search count matches and there are no tool errors. The column `h2_trace_candidate` in `respostas.csv` is `true` when, in addition, every cited URL is among the returned results; it is always `false` for GPT. A known empty result list is distinct from a missing result block. This is a technical check of the record: it is not proof that every search-engine hit was visible, and it is not a statistical result.

`pause_turn` is saved and halts the run. Automatic multi-request continuation is not implemented; a paused answer must not enter the study as complete. Unknown billing also halts rather than replays. URL and AMP resolution is not automatic (see `url_map.json` above), and a run's budget is fixed when the run starts.

## Validation

The unit tests (`python3 -m unittest discover -s tests`, 78 tests) use mocked network calls and made-up data. They cover the collector (ordering, partial metadata, truncated answers, budget stopping, resumability, uncertain charges, configuration immutability, URL normalization, blind exports, stream parsing), the classification, the two panels and the analysis. Of the run folders, only the collection of 29 November 2026 and the persona check of 28 November 2026 are in the repository.

## Research status

Done: the persona check (28 November 2026), the collection (29 November 2026), the blind classification (frozen on 30 November 2026 at 02:32 UTC; `classificacao/congelado.json`), the scoring and the analysis. The results are in `runs/collection-20261129/classificacao/resultado/` and `runs/collection-20261129/classificacao/analise/`. The comparison uses GPT and Claude.

Eight historical Gemini search responses through OpenRouter were inspected: two completed Chat Completions answers had five citation annotations each, while three Responses examples had no citation annotations despite reported searches. Neither endpoint exposed structured search queries or retrieved-result lists. Gemini remains disabled; enabling it in the current Responses configuration does not resolve these limitations.

All personas in `config.json` are fictitious experimental stimuli. Do not replace them with personal data without reviewing your research protocol.
