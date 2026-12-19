# RAGnarök LaneSure Claims Assistant

An evidence based assistant for LaneSure's claims desk. It reads policy and claims material, queries the SQLite claims database in read-only mode, calculates payable amounts in code, cites its sources, and applies role and privacy checks.

| | |
|---|---|
| API | `POST /ask` at `https://16-4-139-84.sslip.io/ask` |
| Interactive API docs | `https://16-4-139-84.sslip.io/docs` |
| Voice demo | `https://16-4-139-84.sslip.io/voice` |
| Scenario score | 106 of 110 checked points; E5 needs a configured transcription engine, D9 voice UI is implemented |
| Video / deployment | Not published yet |

## How it works

```mermaid
flowchart LR
    Q[POST /ask] --> S[Role, ownership and refusal checks]
    S -->|Claim or count| DB[(SQLite, read-only)]
    S -->|Policy or rule| R[BM25 retrieval with metadata filters]
    DB --> C[Claim calculation in code]
    R --> A[Grounded answer and clause citations]
    C --> A
    A --> O[Answer, value, sources, refused]
```

The ingestion command extracts selectable PDF text, runs local Tesseract OCR for scans when available, reads DOCX tracked changes, captures hidden workbook sheets and formulas, and indexes timestamped audio transcript segments. Whisper uses Groq when `GROQ_API_KEY` is configured and can fall back to local faster-whisper. Protected SIU material is indexed only for Claims Managers. Dense retrieval is optional (`ENABLE_DENSE=1`); BM25 with query expansion and fuzzy token recovery is the default.

## Run locally

```bash
python -m pip install -r app/requirements.txt
cp app/.env.example app/.env
python -m pip install -r requirements-audio.txt  # optional local Whisper fallback
python app/app.py
```

The API can run without a model key. Add `GROQ_API_KEY` to `app/.env` for Whisper and vision OCR; alternatively install `requirements-audio.txt` for local Whisper. The `/voice` recorder auto-detects Hindi, English, and mixed Hindi-English speech; its language selector can force Hindi or English. Browser dictation fallback uses the selected single language. The page shows the editable transcript, sends the question to `/ask`, displays its citations, and speaks the answer using browser speech synthesis. Keys are ignored by Git.

The index is built from `DATA_DIR` before the first request is served. Readings of scans, images and audio are cached in `ingest_cache/`, keyed by file hash, so only changed files are read again. Run `python app/ingest.py` to rebuild the index and refresh missing cache entries.

## Verify

```bash
python tools/runner.py --url http://127.0.0.1:8000/ask --questions scenarios/questions.jsonl --out answers.jsonl
python tools/score.py --answers answers.jsonl --scorecard SCORECARD.md
python tools/eval_retrieval.py
```

See [PRD.md](PRD.md), [DECISIONS.md](DECISIONS.md), and [EVALUATION.md](EVALUATION.md) for the current scope and measurements. All LaneSure data is synthetic.
