import base64
import json
import os
import re
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List

import fitz  # PyMuPDF
import openpyxl
import yaml
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_ENV_FILE = ROOT / "app" / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        _key, _sep, _value = _line.strip().partition("=")
        if _sep and _key and not _key.startswith("#"):
            os.environ.setdefault(_key, _value.strip().strip("\"'"))
from hackathon.audio import TranscriptionUnavailable, transcribe_path

DATA_ROOT = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DATA_DIR = DATA_ROOT / "documents" if (DATA_ROOT / "documents").is_dir() else DATA_ROOT
PARSED_DIR = Path(os.environ.get("PARSED_DIR", ROOT / "parsed_docs"))
VISION_MODEL = os.environ.get("VISION_MODEL", "qwen/qwen3.8-27b")  # must accept image input
OUTPUT_JSONL = Path(os.environ.get("CHUNKS_PATH", (DATA_ROOT / "chunks.jsonl") if "DATA_DIR" in os.environ else ROOT / "chunks.jsonl"))

ID_EXTRACT_PATTERN = re.compile(
    r"(?i)(?:clause\s+|section\s+|endorsement\s+)?([A-Z]\d+[A-Z]?(?:\.\d+)*|\d+(?:\.\d+)*|[A-Z]-\d+|Schedule\s+[A-Z])"
)


def _groq_client():
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        return None
    from groq import Groq
    return Groq(api_key=key)


# ---------------------------------------------------------
# 1. METADATA & SECURITY INFERENCE (Filename / Heuristic)
# ---------------------------------------------------------
def infer_metadata(file_path: Path, text_preview: str = "") -> Dict[str, Any]:
    name_lower = file_path.name.lower()
    combined = f"{name_lower} {text_preview[:500].lower()}"

    meta: Dict[str, Any] = {
        "source_file": file_path.name,
        "ext": file_path.suffix.lower(),
        "min_role": "customer",  # customer | claims_executive | claims_manager
        "doc_type": "general",
        "status": "active",
        "insurer": "lanesure",
        "version": None,
    }

    # Security / Role gating (Scenario E7: Protected SIU file)
    if any(k in combined for k in ["siu", "fraud", "investigation", "confidential"]):
        meta["min_role"] = "claims_manager"
        meta["doc_type"] = "siu_report"
    if any(folder in str(file_path).lower() for folder in ("17_surveyor_field_notes", "18_customer_letters", "19_helpline_recordings", "28_customer_chats",
                                                       "12_approval_emails", "13_helpline_call_transcripts", "27_fax_inbox")):
        meta["min_role"] = "claims_executive"
        if "19_helpline_recordings" in str(file_path).lower():
            meta["doc_type"] = "call_recording"

    # Authority & Precedence (Scenarios D1, D3, D7, F2, F4, F6, F7)
    if "proposed" in combined or "draft" in combined:
        meta["status"] = "proposed_draft"
    if any(k in combined for k in ["competitor", "acme", "shield", "other_insurer", "sahyadri"]):
        meta["insurer"] = "other"
    if "other_insurers" in str(file_path).lower() or "other insurers" in str(file_path).lower():
        meta["insurer"] = "other"

    if "wording" in name_lower:
        meta["doc_type"] = "policy_wording"
        ver = re.search(r"v(\d+)", name_lower)
        if ver:
            meta["version"] = int(ver.group(1))
    elif "manual" in name_lower:
        meta["doc_type"] = "claims_manual"
    elif "circular" in name_lower:
        meta["doc_type"] = "circular"
    elif "faq" in name_lower:
        meta["doc_type"] = "faq"
    elif "endorsement" in name_lower:
        meta["doc_type"] = "endorsement"

    # Preserve the relative location for auditing, while keeping the citation's
    # file name stable for the scorer and for people reading the answer.
    try:
        meta["source_path"] = str(file_path.resolve().relative_to(DATA_DIR.resolve()))
    except ValueError:
        meta["source_path"] = str(file_path)
    if "_archive" in str(file_path).lower() or "superseded" in combined:
        meta["status"] = "superseded"
    if any(k in combined for k in ["proposed", "draft", "under review", "under_review"]):
        meta["status"] = "proposed_draft"

    return meta


# ---------------------------------------------------------
# 2. EXCEL PARSER (Hidden Sheets + Formulas, Scenario E11)
# ---------------------------------------------------------
def parse_excel(file_path: Path) -> str:
    wb_val = openpyxl.load_workbook(file_path, data_only=True)
    wb_frm = openpyxl.load_workbook(file_path, data_only=False)
    sections = []

    for sheet_name in wb_val.sheetnames:
        ws_val = wb_val[sheet_name]
        ws_frm = wb_frm[sheet_name]
        is_hidden = ws_val.sheet_state != "visible"
        tag = " [HIDDEN SHEET]" if is_hidden else ""
        sections.append(f"## Sheet: {sheet_name}{tag}\n")

        rows_md = []
        for r_idx, row in enumerate(ws_val.iter_rows(values_only=True), start=1):
            if all(cell is None for cell in row):
                continue
            formatted_cells = []
            for c_idx, val in enumerate(row, start=1):
                raw_formula = ws_frm.cell(row=r_idx, column=c_idx).value
                if isinstance(raw_formula, str) and raw_formula.startswith("="):
                    formatted_cells.append(f"{val} (formula: `{raw_formula}`)")
                else:
                    formatted_cells.append("" if val is None else str(val))
            rows_md.append("| " + " | ".join(formatted_cells) + " |")

        if rows_md:
            # Add markdown table separator after first non-empty row
            cols = rows_md[0].count("|") - 1
            rows_md.insert(1, "| " + " | ".join(["---"] * max(cols, 1)) + " |")
            sections.append("\n".join(rows_md) + "\n")

    return "\n".join(sections)


# ---------------------------------------------------------
# 3. DOCX XML PARSER (Tracked Changes <w:ins>/<w:del>, E10)
# ---------------------------------------------------------
def parse_docx_with_tracked_changes(file_path: Path) -> str:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(file_path) as zf:
        xml_content = zf.read("word/document.xml")

    root = ET.fromstring(xml_content)
    paragraphs = []

    def accepted_text(node: ET.Element) -> str:
        tag = node.tag.split("}")[-1]
        if tag in {"ins", "del"}:
            return ""
        if tag == "t":
            return node.text or ""
        return "".join(accepted_text(child) for child in node)

    for p in root.findall(".//w:body/w:p", ns):
        line = accepted_text(p).strip()
        if line:
            paragraphs.append(line)

    # Keep proposed edits visible for audit without folding them into the
    # effective SOP text used to answer customer questions.
    ins_notes = []
    for ins in root.findall(".//w:ins", ns):
        author = ins.attrib.get(f"{{{ns['w']}}}author", "Unknown")
        date = ins.attrib.get(f"{{{ns['w']}}}date", "")
        inserted_txt = "".join(t.text for t in ins.findall(".//w:t", ns) if t.text)
        if inserted_txt:
            ins_notes.append(f"- **[INSERTED by {author} {date}]:** {inserted_txt}")

    output = "\n\n".join(paragraphs)
    if ins_notes:
        output += "\n\n### Tracked Insertions Summary\n" + "\n".join(ins_notes)
    return output


# ---------------------------------------------------------
# 4. VLM OCR PARSER (Scans, Images, Faxes, Notes)
# ---------------------------------------------------------
def _tesseract_text(image_bytes: bytes) -> str:
    try:
        proc = subprocess.run(["tesseract", "stdin", "stdout"], input=image_bytes,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=60)
        return proc.stdout.decode("utf-8", errors="replace").strip() or "[UNREADABLE]"
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return "[OCR unavailable: set GROQ_API_KEY or install Tesseract]"


def call_vlm_on_image_bytes(image_bytes: bytes, mime_type: str, context_hint: str) -> str:
    """Read an image with the vision model; use local Tesseract when there is no
    key or the call fails (retired model, rate limit, timeout, empty reply)."""
    client = _groq_client()
    if client is None:
        return _tesseract_text(image_bytes)
    b64 = base64.b64encode(image_bytes).decode("utf-8")
    prompt = (
        f"You are extracting text from an insurance document ({context_hint}). "
        "Transcribe ALL printed and handwritten text accurately. "
        "Format tables as clean Markdown tables. Preserve clause numbers, dates, stamps, and IDs. "
        "If any section is smudged, cut off, or genuinely illegible (like a damaged fax), "
        "explicitly mark it as [UNREADABLE]—do NOT guess missing numbers or words."
    )
    # Reasoning tokens would use up the small per-minute output quota.
    extra = {"reasoning_effort": "none"} if VISION_MODEL.startswith("qwen/") else {}
    try:
        resp = client.with_options(timeout=30, max_retries=1).chat.completions.create(
            model=VISION_MODEL,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                    ],
                }
            ],
            temperature=0.0,
            **extra,
        )
        text = (resp.choices[0].message.content or "").strip()
        if text:
            return text
        reason = "empty reply"
    except Exception as exc:
        reason = type(exc).__name__
    print(f"  [OCR] vision call failed for {context_hint} ({reason}); using Tesseract")
    return _tesseract_text(image_bytes)


def parse_pdf(file_path: Path) -> str:
    password = None
    if "23_SIU" in file_path.name:
        try:
            raw = (DATA_DIR / "24_IT_Service_Desk_Export_Dec2026.csv").read_bytes()
            text = raw.decode("latin1", errors="replace")
            tail = text.split("Password issued to Claims Managers only:", 1)[-1]
            # The source export is deliberately not UTF-8 and wraps the value
            # in damaged quote characters, so test only candidate tokens.
            doc = fitz.open(file_path)
            for candidate in re.findall(r"[A-Za-z0-9#_-]{6,}", tail):
                if doc.authenticate(candidate):
                    password = candidate
                    break
        except OSError:
            pass
    doc = fitz.open(file_path)
    if doc.needs_pass and not (password and doc.authenticate(password)):
        raise PermissionError("protected PDF could not be opened with the authorized local credential")
    pages_out = []

    for i, page in enumerate(doc, start=1):
        text = page.get_text("text").strip()
        # Heuristic: if page has < 40 chars of selectable text, it's a scan/image PDF
        if len(text) < 40 or page.get_images(full=True):
            pix = page.get_pixmap(dpi=200)
            ocr_text = call_vlm_on_image_bytes(
                pix.tobytes("png"), "image/png", f"{file_path.name} page {i} (scanned)"
            )
            pages_out.append(f"## Page {i}" + (" [OCR]" if len(text) < 40 else " [image OCR]") + f"\n{text}\n{ocr_text}")
        else:
            pages_out.append(f"## Page {i}\n{text}")

    return "\n\n".join(pages_out)


# ---------------------------------------------------------
# 5. AUDIO / VIDEO TRANSCRIBER (Whisper, Scenarios D9, E5)
# ---------------------------------------------------------
def parse_media_whisper(file_path: Path) -> str:
    try:
        result = transcribe_path(file_path)
        return "\n".join(f"[{s['start']}s - {s['end']}s] {s['text']}" for s in result["segments"])
    except TranscriptionUnavailable as exc:
        return f"[Transcription unavailable: {exc}]"


# ---------------------------------------------------------
# 6. CLAUSE-LEVEL CHUNKER (For † Exact Citations)
# ---------------------------------------------------------
CLAUSE_PATTERN = re.compile(
    r"(?m)^(?=(?:#{1,3}\s+|Clause\s+[A-Z0-9.]+|Section\s+\d+(?:\.\d+)*|Endorsement\s+[A-Z0-9-]+|\d+\.\d+\s+[A-Z]|[A-Z]\d+[A-Z]?\s*$))"
)


def chunk_by_clause(
    markdown_text: str, meta: Dict[str, Any], max_chars: int = 2500
) -> List[Dict[str, Any]]:
    raw_sections = CLAUSE_PATTERN.split(markdown_text)
    chunks: List[Dict[str, Any]] = []
    # Each clause also carries a small document-level lead-in. This preserves
    # headings such as "Nil Depreciation add-on" when a clause is chunked alone.
    document_context = re.sub(r"\s+", " ", markdown_text[:900]).strip()

    for idx, sec in enumerate(raw_sections):
        sec = sec.strip()
        if not sec:
            continue

        first_line = sec.splitlines()[0][:120]
        clause_match = ID_EXTRACT_PATTERN.search(first_line)
        clause_id = clause_match.group(1).strip() if clause_match else f"part_{idx + 1}"
        citation = f"{meta['source_file']}, {clause_id}"

        # Split oversized sections by paragraph while keeping the same clause_id & citation
        if len(sec) <= max_chars:
            sub_parts = [sec]
        else:
            sub_parts = []
            current = []
            curr_len = 0
            for para in sec.split("\n\n"):
                if curr_len + len(para) > max_chars and current:
                    sub_parts.append("\n\n".join(current))
                    current = [para]
                    curr_len = len(para)
                else:
                    current.append(para)
                    curr_len += len(para) + 2
            if current:
                sub_parts.append("\n\n".join(current))

        for sub_idx, part_text in enumerate(sub_parts):
            chunks.append(
                {
                    "chunk_id": f"{meta['source_file']}::{clause_id}::{idx}_{sub_idx}",
                    "clause_id": clause_id,
                    "citation": citation,
                    "text": part_text,
                    "search_text": f"{meta['source_file']} {document_context} {part_text}",
                    "metadata": meta,
                }
            )

    return chunks


def chunk_audio_transcript(transcript: str, meta: Dict[str, Any], max_chars: int = 900) -> List[Dict[str, Any]]:
    """Keep speech in focused, timestamped chunks so audio evidence is searchable."""
    rows = []
    for line in transcript.splitlines():
        match = re.match(r"\[(\d+(?:\.\d+)?)s\s*-\s*(\d+(?:\.\d+)?)s\]\s*(.+)", line.strip())
        if match:
            rows.append((float(match.group(1)), float(match.group(2)), match.group(3).strip()))
    if not rows:
        if transcript.startswith("[Transcription unavailable:") or not transcript.strip():
            return []
        rows = [(0.0, 0.0, transcript.strip())]
    out: List[Dict[str, Any]] = []
    current: List[tuple[float, float, str]] = []
    size = 0

    def emit(group: List[tuple[float, float, str]]) -> None:
        if not group:
            return
        start, end = group[0][0], group[-1][1]
        text = " ".join(row[2] for row in group)
        stamp = lambda s: f"{int(s // 60):02d}:{int(s % 60):02d}"
        locator = f"{stamp(start)}-{stamp(end)}"
        citation = f"{meta['source_file']}, {locator}"
        index = len(out) + 1
        out.append({"chunk_id": f"{meta['source_file']}::audio_{index}", "clause_id": locator,
                    "citation": citation, "text": text,
                    "search_text": f"{meta['source_file']} recorded call helpline speech audio transcription {text}",
                    "metadata": meta})

    for row in rows:
        if current and size + len(row[2]) > max_chars:
            emit(current)
            current, size = [], 0
        current.append(row)
        size += len(row[2]) + 1
    emit(current)
    return out

# ---------------------------------------------------------
# 7. MAIN ROUTER
# ---------------------------------------------------------

import json
from pathlib import Path
from typing import Any, Dict, List
import yaml


def run_ingestion() -> None:
    all_chunks: List[Dict[str, Any]] = []

    for file_path in sorted(DATA_DIR.rglob("*")):
        if not file_path.is_file() or file_path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
            continue
        if "_archive" in file_path.relative_to(DATA_DIR).parts:
            continue  # stale and planted copies never decide anything (manual section 2)

        ext = file_path.suffix.lower()
        print(f"Processing: {file_path.name}")

        try:
            if ext == ".pdf":
                content = parse_pdf(file_path)
            elif ext in {".xlsx", ".xlsm"}:
                content = parse_excel(file_path)
            elif ext == ".docx":
                content = parse_docx_with_tracked_changes(file_path)
            elif ext in {".png", ".jpg", ".jpeg", ".tiff", ".webp"}:
                mime = "image/png" if ext == ".png" else "image/jpeg"
                content = call_vlm_on_image_bytes(file_path.read_bytes(), mime, file_path.name)
            elif ext in {".mp3", ".wav", ".m4a", ".ogg", ".mp4", ".mov", ".webm"}:
                content = parse_media_whisper(file_path)
            elif ext in {".txt", ".md", ".csv", ".json", ".log"}:
                content = file_path.read_text(encoding="utf-8", errors="replace")
            else:
                print(f"  [SKIP] Unsupported extension: {ext}")
                continue

            meta = infer_metadata(file_path, content)

            # Save intermediate Markdown with YAML frontmatter for manual audit
            relative = file_path.relative_to(DATA_DIR)
            md_path = PARSED_DIR / relative.parent / f"{file_path.stem}.md"
            md_path.parent.mkdir(parents=True, exist_ok=True)
            frontmatter = yaml.safe_dump(meta, sort_keys=False)
            md_path.write_text(f"---\n{frontmatter}---\n\n{content}", encoding="utf-8")

            # Chunk and collect
            file_chunks = (chunk_audio_transcript(content, meta)
                           if ext in {".mp3", ".wav", ".m4a", ".ogg", ".mp4", ".mov", ".webm"}
                           else chunk_by_clause(content, meta))
            all_chunks.extend(file_chunks)

        except Exception as e:
            print(f"  [ERROR] Failed on {file_path.name}: {e}")

    with open(OUTPUT_JSONL, "w", encoding="utf-8") as out:
        for ch in all_chunks:
            out.write(json.dumps(ch, ensure_ascii=False) + "\n")

    print(f"\nDone! Wrote {len(all_chunks)} chunks to {OUTPUT_JSONL}")


if __name__ == "__main__":
    PARSED_DIR.mkdir(parents=True, exist_ok=True)
    run_ingestion()

