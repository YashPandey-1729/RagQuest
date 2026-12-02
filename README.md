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
