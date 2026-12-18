"""Measure whether the deciding source is retrieved in the first 1 or 5 results."""
import json
from collections import defaultdict
import sys
from pathlib import Path
import argparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hackathon.retriever import HybridRetriever


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reingest", action="store_true", help="refresh parsed files before measuring (requires a configured audio engine to index audio)")
    args = parser.parse_args()
    if args.reingest:
        from hackathon.ingest import run_ingestion
        run_ingestion()
    retrieval = HybridRetriever()
    rows = [json.loads(line) for line in open("eval/retrieval.jsonl", encoding="utf-8") if line.strip()]
    by_kind = defaultdict(lambda: [0, 0, 0])  # total, top-1, top-5
    for row in rows:
        results = retrieval.search(row["question"], user_role="claims_manager", top_k=5)
        gold = row["gold"].lower()
        citations = [str(r.get("citation", "")).lower() for r in results]
        hit1 = bool(citations and gold in citations[0])
        hit5 = any(gold in c for c in citations)
        n, one, five = by_kind[row["kind"]]
        by_kind[row["kind"]] = [n + 1, one + int(hit1), five + int(hit5)]
        print(f"{row['id']} {'top1' if hit1 else ('top5' if hit5 else 'MISS')} {citations[:1]}")
    total = [0, 0, 0]
    for kind, (n, one, five) in sorted(by_kind.items()):
        print(f"{kind}: top1 {one}/{n}, top5 {five}/{n}")
        total = [total[0] + n, total[1] + one, total[2] + five]
    print(f"overall: top1 {total[1]}/{total[0]}, top5 {total[2]}/{total[0]}")


if __name__ == "__main__":
    main()
