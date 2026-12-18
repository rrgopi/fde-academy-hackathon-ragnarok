"""Metadata-filtered lexical retrieval with optional local dense retrieval."""
from __future__ import annotations

import json
import os
import re
from difflib import get_close_matches
from pathlib import Path
from typing import Any

from rank_bm25 import BM25Okapi

ROOT = Path(__file__).resolve().parents[1]
ROLE_HIERARCHY = {"customer": 1, "claims_executive": 2, "claims_manager": 3}
AUTHORITY = {"endorsement": 1.25, "circular": 1.2, "policy_wording": 1.15,
             "claims_manual": 1.08, "faq": 0.82, "general": 1.0}
QUERY_ALIASES = {
    "report": "intimate intimation notify report loss deadline",
    "reported": "intimated intimation notification",
    "complaint": "grievance complaint recorded call resolution date",
    "recording": "audio call transcript helpline voice speech",
    "voice": "audio call transcript helpline speech",
    "tyre": "tire tyres tires tyre tubes battery",
    "wear": "depreciation rate schedule",
    "deduction": "depreciation deductible deduction",
    "cashless": "network garage suspension reinstatement bulletin",
    "update": "customer contact interval open claim 48 hours",
    "rc": "registration certificate digilocker certified copy",
    "katega": "depreciation deducted rate",
    "kitna": "how much rate amount",
    "kab": "when date time",
    "kaise": "how procedure",
}
STOPWORDS = {"a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from", "how", "i", "in", "is", "it", "may", "must", "of", "on", "or", "the", "to", "under", "what", "when", "which", "who", "will", "with"}


def tokenize(text: str) -> list[str]:
    text = re.sub(r"\bCL[\s-]*(\d{2})[\s-]*(\d{7})\b", r"CL-\1-\2", text, flags=re.I)
    text = re.sub(r"\bLS[\s-]*PC[\s-]*(\d{2})[\s-]*(\d{6})\b", r"LS-PC-\1-\2", text, flags=re.I)
    return re.findall(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", text.lower())


class HybridRetriever:
    """BM25 by default; set ENABLE_DENSE=1 to add FastEmbed and RRF."""

    def __init__(self, chunks_path: str | Path | None = None, embed_model: str = "BAAI/bge-small-en-v1.5"):
        self.chunks_path = Path(chunks_path or os.environ.get("CHUNKS_PATH", ROOT / "chunks.jsonl"))
        self.chunks: list[dict[str, Any]] = []
        if self.chunks_path.exists():
            with self.chunks_path.open(encoding="utf-8") as src:
                for line in src:
                    if line.strip():
                        try:
                            row = json.loads(line)
                            if row.get("text") and row.get("citation"):
                                self.chunks.append(row)
                        except (ValueError, TypeError):
                            continue
        self.bm25 = BM25Okapi([tokenize(c.get("search_text") or f"{c['citation']} {c['text']}") or [""] for c in self.chunks]) if self.chunks else None
        self.vocabulary = set(token for c in self.chunks for token in tokenize(c.get("search_text") or c["text"]))
        self.embedder = None
        self.doc_embeddings = None
        if os.environ.get("ENABLE_DENSE", "0").lower() in {"1", "true", "yes"} and self.chunks:
            try:
                import numpy as np
                from fastembed import TextEmbedding
                self.embedder = TextEmbedding(model_name=embed_model)
                self.doc_embeddings = np.asarray(list(self.embedder.embed(
                    [f"{c['citation']}\n{c['text']}" for c in self.chunks])), dtype=np.float32)
                self.doc_embeddings /= np.maximum(np.linalg.norm(self.doc_embeddings, axis=1, keepdims=True), 1e-12)
            except Exception as exc:
                print(f"Dense retrieval unavailable ({type(exc).__name__}); continuing with BM25")
                self.embedder = self.doc_embeddings = None

    @staticmethod
    def _passes(meta: dict[str, Any], role: str, policy_version: int | None,
                include_other: bool, include_drafts: bool) -> bool:
        if ROLE_HIERARCHY.get(role, 0) < ROLE_HIERARCHY.get(meta.get("min_role", "customer"), 1):
            return False
        if role != "claims_manager" and meta.get("min_role") == "claims_manager":
            return False
        if not include_other and meta.get("insurer") == "other":
            return False
        if not include_drafts and meta.get("status") in {"proposed_draft", "draft", "superseded"}:
            return False
        if policy_version is not None and meta.get("version") is not None and meta["version"] != policy_version:
            return False
        return True

    def search(self, query: str, user_role: str = "customer", top_k: int = 6,
               policy_version: int | None = None, include_other_insurers: bool = False,
               include_drafts: bool = False) -> list[dict[str, Any]]:
        if not self.chunks or not self.bm25:
            return []
        q = query.lower()
        expanded_query = query
        if any(w in q for w in ("newest", "latest", "most recent")) and "wording" in q:
            expanded_query += " version 5 v5 effective 15 December 2026"
        elif "current" in q and "wording" in q:
            expanded_query += " latest version 5 v5"
        include_drafts = include_drafts or any(w in q for w in ("proposed", "draft", "upcoming endorsement"))
        include_other_insurers = include_other_insurers or any(w in q for w in ("other insurer", "competitor", "compare insurer"))
        valid = [i for i, c in enumerate(self.chunks) if self._passes(
            c.get("metadata", {}), user_role, policy_version, include_other_insurers, include_drafts)]
        if not valid:
            return []
        original_tokens = tokenize(query)
        query_tokens = list(original_tokens)
        for token in original_tokens:
            query_tokens.extend(tokenize(QUERY_ALIASES.get(token, "")))
            # A close corpus term helps when Whisper or OCR slightly mishears a
            # named clause, part or city. Keep exact tokens in the query too.
            if len(token) >= 6 and token not in self.vocabulary:
                query_tokens.extend(get_close_matches(token, self.vocabulary, n=1, cutoff=0.84))
        if expanded_query != query:
            query_tokens.extend(tokenize(expanded_query))
        base_scores = self.bm25.get_scores(original_tokens)
        expanded_scores = self.bm25.get_scores(query_tokens)
        scores = 0.65 * base_scores + 0.35 * expanded_scores
        lexical = sorted(valid, key=lambda i: scores[i], reverse=True)
        if self.embedder is not None and self.doc_embeddings is not None:
            import numpy as np
            qv = np.asarray(next(self.embedder.embed([query])), dtype=np.float32)
            qv /= max(float(np.linalg.norm(qv)), 1e-12)
            dense = self.doc_embeddings @ qv
            semantic = sorted(valid, key=lambda i: float(dense[i]), reverse=True)
            lr, dr = {i: r for r, i in enumerate(lexical, 1)}, {i: r for r, i in enumerate(semantic, 1)}
            ranked = sorted(valid, key=lambda i: ((1/(60+lr[i]) + 1/(60+dr[i])) * AUTHORITY.get(self.chunks[i].get("metadata", {}).get("doc_type"), 1)), reverse=True)
        else:
            ranked = sorted(valid, key=lambda i: (scores[i] * AUTHORITY.get(self.chunks[i].get("metadata", {}).get("doc_type"), 1)), reverse=True)
        out = [{**self.chunks[i], "score": float(scores[i])} for i in ranked[:top_k]]
        wanted = {m.lower().replace(" ", "") for row in out[:3] for m in re.findall(
            r"\b(?:Clause\s+[A-Z0-9.]+|Section\s+\d+(?:\.\d+)*|Endorsement\s+[A-Z0-9-]+)\b", row["text"], re.I)}
        present = {str(r.get("clause_id", "")).lower().replace(" ", "") for r in out}
        for i in ranked:
            c = self.chunks[i]
            cid = str(c.get("clause_id", "")).lower().replace(" ", "")
            if cid in wanted and cid not in present:
                out.append({**c, "score": 0.0, "via_cross_ref": True})
                present.add(cid)
                if len(out) >= top_k + 2:
                    break
        return out
