# Implementation progress

1. Project foundation: Python layout, configuration, reproducible dataset fetch.
2. Evidence ingestion: format-specific parsing, source locators, SQLite search.
3. Chatbot: retrieval, read-only analytics, local Ollama generation, inspectable evidence.
4. Verification: automated checks, evaluation workflow, setup documentation.

Each completed stage is verified and committed separately.

## Completed stages

| Stage | Commit | Verification |
| --- | --- | --- |
| Foundation | `6a6590d` | Dataset fetched at pinned commit; 44 file checksums recorded |
| Ingestion | `0fabeee` | 52,443 evidence records; five integrity tests passed |
| Chatbot | `1779177` | Chat AppTest passed; retrieval and SQL smoke checks; pip check passed |
| Verification | See repository history | Expanded regression suite, 12 retrieval cases, CI and documentation |

## Requires user configuration or further benchmarking

- Start Ollama and select an installed model with `OLLAMA_MODEL` in `.env`.
- Optional embeddings and reranker code is present; downloads and live quality
  evaluation have not been performed in the initial baseline.
- Build a manually checked held-out investigation benchmark before claiming
  competitive answer accuracy.
