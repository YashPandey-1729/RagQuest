# RagQuest

An evidence-first chatbot for the Media Wave Interactive investigation dataset.

## Setup

Python 3.11 or newer is recommended.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
.venv\Scripts\python scripts/fetch_dataset.py
.venv\Scripts\python scripts/ingest.py
.venv\Scripts\python -m streamlit run app.py
```

The dataset fetcher pins the GitHub commit and records SHA-256 hashes. Raw data,
indexes, model caches, and credentials are not committed. See `docs/PROGRESS.md`
for implementation stages.

## Enable generated answers

### Local model with Ollama

Install [Ollama](https://ollama.com/download), start it, and run `ollama pull gemma4:e4b`.
Set the following values in the local `.env` file and restart Streamlit.

```dotenv
LLM_PROVIDER=ollama
LLM_MODEL=gemma4:e4b
LLM_BASE_URL=http://127.0.0.1:11434
LLM_API_KEY=
```

The model runs on your computer without per-request fees or an API key. Allow
time for the model download and the first answer. The app uses Ollama's local
chat endpoint with a 16,384-token context for the question and source excerpts.
If Ollama's GPU runner fails, set `LLM_OLLAMA_CPU_ONLY=1` in `.env` to run on
the CPU. This can increase answer times.

On Windows, you can also try the Vulkan backend without changing the running
Ollama app. Start a separate server in PowerShell:

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11435'
$env:OLLAMA_VULKAN = '1'
$env:CUDA_VISIBLE_DEVICES = '-1'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_NUM_PARALLEL = '1'
ollama serve
```

Leave that server running. Set `LLM_BASE_URL=http://127.0.0.1:11435` and
`LLM_OLLAMA_CPU_ONLY=0` in `.env`, then restart RagQuest.

### Hosted API

Edit the local `.env` file:

```dotenv
LLM_PROVIDER=hosted
LLM_API_KEY=your-provider-key
LLM_MODEL=gpt-4.1-mini
LLM_BASE_URL=https://api.openai.com/v1
```

Use a provider supporting the Chat Completions API and JSON response format.
For OpenAI, create a key at [API Keys](https://platform.openai.com/api-keys).
For a different provider, use its endpoint and an available model ID. Restart Streamlit after
changing configuration. Never commit `.env` or paste credentials into chat.
Dataset excerpts and executed query results are sent to your configured model
service when generation is enabled. Requests can incur provider charges.

Without model configuration, RagQuest runs as an offline evidence search desk
with a SQL workbench. It does not label retrieved snippets as generated answers.

## Architecture

```text
Dataset snapshot -> checksums -> parsers -> evidence + FTS5 + analytical tables
Question -> identity aliases -> keyword search (+ optional semantic fusion)
         -> bounded model search plan and read-only SQL
         -> answer with source citations -> citation identity validation
```

- All 11 original SQLite tables are retained, alongside six normalized `log_*`
  tables. Run calculations over complete tables, not search samples.
- PDF pages, DOCX block numbers, text sections, log physical lines, email IDs,
  and Slack IDs retain their original provenance.
- DOCX `#block-N` is the one-based paragraph/table position in source order;
  text `#section-N` follows heading-separated sections, including the preamble.
  The evidence panel shows the corresponding extracted text.
- Identity aliases join employee names, emails, workstation IPs, Slack identities,
  and database IDs. Exact record lookups outrank incidental mentions.
- Conversation expansion adds related messages. The displayed timeline contains
  retrieved evidence only, not a complete event history.
- SQL uses a read-only connection, table/function allowlists, a three-second
  execution budget, and a visible 200-row display limit.
- A `[CALC: N]` reference points to an executed query and its displayed results.
- The UI provides source/date filters, query inspection, coverage counts, and
  downloadable answers with evidence. Date filters affect retrieved event
  records; analytical queries show their own explicit conditions.

## Optional semantic search and reranking

These are implemented but disabled by default to keep the first installation
small. They require extra packages and model downloads:

```powershell
.venv\Scripts\python -m pip install -r requirements-semantic.txt
```

Set these in `.env`, then build the index:

```dotenv
EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
RERANKER_MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2
```

```powershell
.venv\Scripts\python scripts/build_semantic.py
```

Dense retrieval covers documents, emails, and Slack. SQL rows and logs retain
keyword search and structured analytics. Fusion combines keyword and dense
rankings; the optional reranker scores candidates afterward. Rebuild semantic
indexes after ingestion changes. Source/date-filtered searches use keyword
retrieval. Missing semantic indexes cause a visible fallback to keyword search.

## Verification

```powershell
.venv\Scripts\python -m unittest discover -s tests -v
.venv\Scripts\python scripts/evaluate.py
.venv\Scripts\python scripts/test_challenges.py
.venv\Scripts\python -m pip check
```

Add `--live` to `scripts/test_challenges.py` after configuring your model. The
five questions cover incident timelines, policy enforcement, payment
reconciliation, agency payouts, and eligibility versus recorded status. The
live report contains generated answers and independent references for manual
review. The reference answers and SQL are kept out of model prompts.

The first local verification indexed **44 files / 52,443 evidence records** with
no extraction warnings. All 19 regression tests and the 12 development retrieval
cases passed. This is a
small source-retrieval smoke set, not a measure of answer accuracy or expected
competition performance. Model workflows are tested with mocked responses;
live provider quality and optional model downloads need separate verification.
GitHub Actions runs ingestion, tests, and retrieval evaluation on the pinned
dataset snapshot.

## Important limits and next competition work

Citation checks verify reference identity, not whether evidence entails every
sentence. Independently check important answers. SQL generation can select
incorrect business definitions; inspect filters and event types. Payment logs
contain repeated transaction lifecycle events; summing every row overcounts.
Use rounded integer paise when aggregating money. Current permission and status
snapshots cannot establish a historical state without dated corroboration.

Before the quiz, configure and test a live model, enable and benchmark optional
semantic retrieval, and author a manually verified 60-question benchmark with a
separate held-out set. Include numerical reconciliation, temporal permission
checks, contradictory policies, and genuinely unanswerable questions.

## Dataset attribution

Source: [Application Club MNNIT — MWI dataset](https://github.com/Application-Club-MNNIT/mwi_dataset).
The default downloader resolves `main`; use `--ref <commit>` to reproduce a
specific snapshot. The locally tested snapshot is
`3cfed5eebc228d1e5873160a139c9e3eee271046`.
Raw dataset content is fetched locally and is not redistributed in this repo.
