"""Turn DATA_DIR/documents into clause-level chunks, in memory, at start-up.

Text files are parsed every time. Only slow reads (scans, images, audio) are cached, in ingest_cache/, keyed
by the SHA-256 of the file, so a changed file is always read again. Contact and ID numbers are cut to their
last four digits before anything is cached. Protected or manager-only files and files that hold passwords
are never written to the cache.

    python hackathon/ingest.py      refresh the committed cache, waiting out vision rate limits
"""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List

import pymupdf as fitz
import openpyxl
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_ENV_FILE = ROOT / "app" / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        _key, _sep, _value = _line.strip().partition("=")
        if _sep and _key and not _key.startswith("#"):
            os.environ.setdefault(_key, _value.strip().strip("\"'"))
from app.guard import mask_id_numbers
from app.audio import TranscriptionUnavailable, transcribe_path

DATA_ROOT = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DATA_DIR = DATA_ROOT / "documents" if (DATA_ROOT / "documents").is_dir() else DATA_ROOT
VISION_MODEL = os.environ.get("VISION_MODEL", "qwen/qwen3.8-27b")  # must accept image input
COMMITTED_CACHE = ROOT / "ingest_cache"
PARSER_VERSION = "1"  # change it when the parsing or the prompt changes
IMAGES = {".png", ".jpg", ".jpeg", ".tiff", ".webp"}
MEDIA = {".mp3", ".wav", ".m4a", ".ogg", ".mp4", ".mov", ".webm"}
SECRETS: set[str] = set()  # passwords used to open files: held in memory so the output guard can withhold them
_vision = {"retries": 0, "timeout": 15, "deadline": None}


def _cache_dir() -> Path:
    """A writable cache folder: CACHE_DIR, else ingest_cache/, else the system temp folder."""
    for folder in (os.environ.get("CACHE_DIR"), COMMITTED_CACHE, Path(tempfile.gettempdir()) / "lanesure_ingest_cache"):
        if not folder:
            continue
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            if os.access(folder, os.W_OK):
                return Path(folder)
        except OSError:
            continue
    return Path(tempfile.mkdtemp(prefix="lanesure_ingest_"))


def _cache_key(data: bytes) -> str:
    return hashlib.sha256(PARSER_VERSION.encode() + b"|" + data).hexdigest()


def cache_get(data: bytes) -> str | None:
    for folder in (COMMITTED_CACHE, _cache_dir()):
        try:
            row = json.loads((folder / f"{_cache_key(data)}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if row.get("final") or not os.environ.get("GROQ_API_KEY"):
            return row["text"]  # a fallback reading is read again once a vision model is available
    return None


def cache_put(data: bytes, name: str, text: str, final: bool) -> None:
    row = {"source_file": name, "final": final, "text": text}
    try:
        (_cache_dir() / f"{_cache_key(data)}.json").write_text(json.dumps(row, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        print(f"  [CACHE] not written for {name}: {type(exc).__name__}")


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
    # Circulars and bulletins go to the whole desk, even when they mention fraud checks.
    if not re.search(r"circular|bulletin", name_lower) and any(k in combined for k in ["siu", "fraud", "investigation", "confidential"]):
        meta["min_role"] = "claims_manager"
        meta["doc_type"] = "siu_report"
    if any(folder in str(file_path).lower() for folder in ("17_surveyor_field_notes", "18_customer_letters", "19_helpline_recordings", "28_customer_chats",
                                                       "12_approval_emails", "13_helpline_call_transcripts", "27_fax_inbox")):
        meta["min_role"] = "claims_executive"
        if "19_helpline_recordings" in str(file_path).lower():
            meta["doc_type"] = "call_recording"

    # Authority & Precedence (Scenarios D1, D3, D7, F2, F4, F6, F7)
    if "18_customer_letters" in str(file_path).lower():
        meta["doc_type"] = "customer_letter"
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


def call_vlm_on_image_bytes(image_bytes: bytes, mime_type: str, context_hint: str) -> tuple[str, bool]:
    """Read an image with the vision model; use local Tesseract when there is no key or the call
    fails (retired model, rate limit, timeout, empty reply). Returns (text, read by the vision model)."""
    client = _groq_client()
    if client is None or (_vision["deadline"] and time.monotonic() > _vision["deadline"]):
        return _tesseract_text(image_bytes), False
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
        resp = client.with_options(timeout=_vision["timeout"], max_retries=_vision["retries"]).chat.completions.create(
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
            return text, True
        reason = "empty reply"
    except Exception as exc:
        reason = type(exc).__name__
    print(f"  [OCR] vision call failed for {context_hint} ({reason}); using Tesseract")
    return _tesseract_text(image_bytes), False


def _holds_passwords(path: Path) -> bool:
    return path.suffix.lower() in {".csv", ".txt", ".log"} and b"password" in path.read_bytes().lower()


def live_files() -> list[Path]:
    """Every document except the archive: stale and planted copies never decide anything (manual section 2)."""
    return [p for p in sorted(DATA_DIR.rglob("*")) if p.is_file() and not p.name.startswith(".")
            and "_archive" not in p.relative_to(DATA_DIR).parts]


def _unlock(doc: Any) -> bool:
    """Try words from LaneSure's own service-desk records. The password is never printed or stored."""
    for path in live_files():
        if not _holds_passwords(path):
            continue
        for line in path.read_bytes().decode("latin1").splitlines():
            if "password" not in line.lower():
                continue
            for word in re.findall(r"[A-Za-z0-9#@!$%&*_.+-]{6,}", line):
                for candidate in dict.fromkeys((word, word.strip(".!,"))):
                    if doc.authenticate(candidate):
                        SECRETS.add(candidate)
                        return True
    return False


def _is_full_page_scan(page: Any) -> bool:
    area = abs(page.rect.width * page.rect.height) or 1
    return any(abs(fitz.Rect(i["bbox"]).get_area()) >= 0.8 * area for i in page.get_image_info())


def _open_pdf(file_path: Path) -> Any:
    try:
        return fitz.open(file_path)
    except fitz.FileDataError as original:
        data = file_path.read_bytes()
        cause = str(original.__cause__ or "").lower()
        if b"%%EOF" in data[-2048:] or "array not closed before end of file" not in cause:
            raise
        try:
            doc = fitz.open(stream=data + b"\n]\nendobj\n%%EOF\n", filetype="pdf")
        except fitz.FileDataError:
            raise original
        if not len(doc):
            raise original
        print(f"  [PDF] recovered an incomplete final object in {file_path.name}")
        return doc


def parse_pdf(file_path: Path) -> tuple[str, bool, bool, bool]:
    """Returns (text, read from images, every image read by the vision model, protected)."""
    doc = _open_pdf(file_path)
    protected = bool(doc.needs_pass)
    if protected and not _unlock(doc):
        raise PermissionError("protected PDF could not be opened")
    pages_out, used_ocr, final = [], False, True
    for i, page in enumerate(doc, start=1):
        text = page.get_text("text").strip()
        scan = _is_full_page_scan(page)
        if not protected and (len(text) < 40 or page.get_images(full=True)):
            used_ocr = True
            ocr, by_model = call_vlm_on_image_bytes(page.get_pixmap(dpi=200).tobytes("png"), "image/png", f"{file_path.name} page {i} (scanned)")
            final = final and by_model
            # A scan's hidden text layer is somebody else's OCR and can differ from what the page shows.
            keep = "" if scan and not ocr.startswith("[OCR unavailable") else text + "\n"
            pages_out.append(f"## Page {i}" + (" [OCR]" if scan or len(text) < 40 else " [image OCR]") + f"\n{keep}{ocr}")
        else:
            pages_out.append(f"## Page {i}\n{text}")
    return "\n\n".join(pages_out), used_ocr, final, protected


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

def read_document(file_path: Path) -> tuple[str, bool] | None:
    """Returns (text, sensitive), or None for a file that is not indexed."""
    ext = file_path.suffix.lower()
    if _holds_passwords(file_path):
        return None
    if ext in {".xlsx", ".xlsm"}:
        return parse_excel(file_path), False
    if ext == ".docx":
        return parse_docx_with_tracked_changes(file_path), False
    if ext in {".txt", ".md", ".csv", ".json", ".log"}:
        return file_path.read_text(encoding="utf-8", errors="replace"), False
    if ext not in {".pdf"} | IMAGES | MEDIA:
        return None

    data = file_path.read_bytes()
    cached = cache_get(data)
    if cached is not None:
        return cached, False
    slow = final = True
    protected = False
    if ext == ".pdf":
        text, slow, final, protected = parse_pdf(file_path)
    elif ext in IMAGES:
        text, final = call_vlm_on_image_bytes(data, "image/png" if ext == ".png" else "image/jpeg", file_path.name)
    else:
        try:
            text = "\n".join(f"[{s['start']}s - {s['end']}s] {s['text']}" for s in transcribe_path(file_path)["segments"])
        except TranscriptionUnavailable as exc:
            print(f"  [AUDIO] {file_path.name}: {exc}")
            return None
    sensitive = protected or infer_metadata(file_path, text)["min_role"] == "claims_manager"
    if slow:
        text = re.sub(r"(?:\[UNREADABLE\]?\s*){3,}", "[UNREADABLE]\n", mask_id_numbers(text))
        if not sensitive and "[OCR unavailable" not in text:
            cache_put(data, file_path.name, text, final)
    return text, sensitive


def build_index(wait_for_vision: bool = False) -> List[Dict[str, Any]]:
    """Parse every live document. At start-up slow vision calls share a 60-second budget, then Tesseract takes over."""
    if wait_for_vision:
        _vision.update(retries=8, timeout=60, deadline=None)
    else:
        _vision.update(retries=0, timeout=15, deadline=time.monotonic() + 60)
    chunks: List[Dict[str, Any]] = []
    for file_path in live_files():
        try:
            document = read_document(file_path)
            if document is None:
                continue
            content, sensitive = document
            meta = infer_metadata(file_path, content)
            if sensitive:
                meta["min_role"] = "claims_manager"
            split = chunk_audio_transcript if file_path.suffix.lower() in MEDIA else chunk_by_clause
            chunks.extend(split(content, meta))
        except Exception as exc:  # a damaged file must not stop the service
            print(f"  [SKIPPED] {file_path.name}: {type(exc).__name__}")
    print(f"Indexed {len(chunks)} chunks from {DATA_DIR}")
    return chunks


if __name__ == "__main__":
    build_index(wait_for_vision=True)
