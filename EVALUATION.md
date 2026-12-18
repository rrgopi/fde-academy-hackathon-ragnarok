# Evaluation

## Scenario score

The supplied scorer handled **106 of 110 checked points** (7/7 Level 1, 28/28 Level 2, 51/51 Level 3, 20/24 Level 4; 43/44 scenarios). E5 is the sole miss: the audio is not transcribed until a Whisper engine is configured, so the assistant returns `not_found` instead of guessing. Voice scenario D9 is not part of the checked endpoint set; `/voice` provides spoken input, spoken answers, and visible citations. Answers were run in-process through FastAPI's test client because this workspace does not permit binding a local server port.

## Retrieval

The retrieval set is [eval/retrieval.jsonl](eval/retrieval.jsonl): ten questions with one expected source each, covering text PDFs, a weekly bulletin, a scanned circular, a handwritten image, audio, a spreadsheet, and Word. The metric counts a hit when the expected source (and locator where provided) appears in the result citation. Audio becomes searchable only after Whisper has produced transcript chunks; without an engine, the correct behavior is to report that the recording cannot be read.

| Source kind | Top 1 | Recall at 5 |
|---|---:|---:|
| Audio | 0/1 | 0/1 |
| Bulletin | 1/1 | 1/1 |
| Image | 0/1 | 1/1 |
| Scanned PDF | 0/1 | 1/1 |
| Spreadsheet | 1/1 | 1/1 |
| Text PDF | 1/4 | 4/4 |
| Word | 0/1 | 1/1 |
| **Overall** | **3/10** | **9/10** |

Adding a document-level lead-in to each clause chunk and expanding "newest wording" queries to the latest version moved the same evaluation set from **7/10 to 9/10 recall at 5**. Recall at 1 stayed at 3/10. Audio retrieval and E5 remain unverified until a transcription engine is configured; local Tesseract covers image OCR, while audio transcription uses Groq or optional local faster-whisper.

Run retrieval measurements with:

```bash
python tools/eval_retrieval.py
```

Use `python tools/eval_retrieval.py --reingest` after configuring Groq or installing the local audio extra to refresh the timestamped audio chunks before measuring again.

## Scenario verification

```bash
python tools/runner.py --url http://127.0.0.1:8000/ask --questions scenarios/questions.jsonl --out answers.jsonl
python tools/score.py --answers answers.jsonl --scorecard SCORECARD.md
```

The scenario set is synthetic and limited; it does not establish production accuracy or authorization safety. More independently written questions should be added before relying on the assistant outside the hackathon kit.
