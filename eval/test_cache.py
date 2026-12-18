"""The committed cache must be safe to publish: python eval/test_cache.py"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.guard import AADHAAR, MOBILE, is_blocked
from hackathon import ingest


def is_locked(path: Path) -> bool:
    try:
        return bool(ingest.fitz.open(path).needs_pass)
    except Exception:  # a damaged file
        return False


def main() -> None:
    entries = {p: p.read_text(encoding="utf-8") for p in sorted(ingest.COMMITTED_CACHE.glob("*.json"))}
    assert entries, "the committed cache is empty"
    chunks = ingest.build_index()
    protected = [c for c in chunks if c["metadata"]["min_role"] == "claims_manager"]
    assert ingest.SECRETS and any("SIU" in c["citation"] for c in protected), "the protected file was not opened, so this test proves nothing"
    locked = {p.name for p in ingest.live_files() if p.suffix.lower() == ".pdf" and is_locked(p)}
    ordinary = " ".join(" ".join(c["text"].split()) for c in chunks if c["metadata"]["source_file"] not in locked and c["metadata"]["ext"] in {".md", ".docx", ".pdf"}
                        and c["metadata"]["source_file"] not in {json.loads(raw)["source_file"] for raw in entries.values()})
    phrases = set()  # six-word runs that appear in protected files and in no ordinary one
    for c in protected:
        if c["metadata"]["source_file"] in locked:
            words = c["text"].split()
            phrases |= {" ".join(words[i:i + 6]) for i in range(len(words) - 5)}
    phrases = {p for p in phrases if p not in ordinary}
    assert len(phrases) > 50, "too little protected text to compare with"
    for path, raw in entries.items():
        row = json.loads(raw)
        name, text = row["source_file"], row["text"]
        flat = " ".join(text.split())
        assert not any(secret in raw for secret in ingest.SECRETS), f"{name}: holds a password"
        assert not any(p in flat for p in phrases), f"{name}: holds protected text"
        assert not AADHAAR.search(text) and not MOBILE.search(text) and not re.search(r"(?<!\d)\d{10,}(?!\d)", text), f"{name}: holds an unmasked number"
        assert not is_blocked(text), f"{name}: holds the blocked reference"
        assert row["final"], f"{name}: a fallback reading, not the vision model's"
    indexed = {c["metadata"]["source_path"] for c in chunks}
    assert not any("_archive" in p for p in indexed) and not any("Service_Desk" in p for p in indexed)
    print(f"cache safe: {len(entries)} entries, {len(protected)} protected chunks kept in memory only")


if __name__ == "__main__":
    main()
