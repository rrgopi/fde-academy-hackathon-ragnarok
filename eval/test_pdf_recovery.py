"""Verify PDF recovery: python -m eval.test_pdf_recovery"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.ingest import parse_pdf


def main() -> None:
    path = ROOT / "data/documents/22_Garage_Audit_G-114_Nov2026.pdf"
    text, _, _, _ = parse_pdf(path)
    assert text.count("## Page ") == 2
    assert len(text) > 500
    print("truncated garage-audit PDF recovered")


if __name__ == "__main__":
    main()
