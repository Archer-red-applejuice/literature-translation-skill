#!/usr/bin/env python3
"""Deterministic scaffolding for evidence-linked scientific translation.

The model translates; this program extracts, anchors, chunks, merges, verifies,
and renders. Only Python stdlib is required. PDF extraction uses pdftotext when
available and falls back to pypdf.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = "1.0"
TERMINAL_RE = re.compile(r"[.!?;:。！？；：]\s*(?:[\"'”’)\]]*)\s*$")
HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*[.)]?\s+\S.{0,120}|"
    r"(?:abstract|summary|introduction|background|related work|methods?|methodology|"
    r"materials and methods|experiments?|results?|discussion|conclusions?|"
    r"acknowledg(?:e)?ments?|references|bibliography|appendix(?:\s+[A-Z])?)\s*[.:]?\s*)$",
    re.I,
)
CAPTION_RE = re.compile(r"^(?:fig(?:ure)?\.?|table|scheme|chart)\s+[A-Z]?\d+", re.I)
REFERENCE_HEADING_RE = re.compile(r"^(?:references|bibliography)\s*[.:]?$", re.I)

# Marker checks are warnings, not proof of a mistranslation.
MARKER_GROUPS = {
    "negation": (
        re.compile(r"\b(?:not|no|never|none|neither|nor|without|cannot|can't|won't|isn't|aren't|doesn't|don't|didn't)\b", re.I),
        ("不", "无", "未", "没", "并非", "不能", "不可", "缺少", "缺乏", "非", "否定"),
    ),
    "condition": (
        re.compile(r"\b(?:if|unless|provided\s+that|only\s+if|when|whenever)\b", re.I),
        ("如果", "若", "除非", "当", "只有", "前提", "条件下", "每当"),
    ),
    "contrast": (
        re.compile(r"\b(?:however|but|although|though|whereas|despite|nevertheless|nonetheless|yet|while)\b", re.I),
        ("然而", "但是", "但", "尽管", "虽然", "而", "不过", "却", "反之", "相比之下"),
    ),
    "causality": (
        re.compile(r"\b(?:because|therefore|thus|hence|consequently|due\s+to|results?\s+in|leads?\s+to|causes?)\b", re.I),
        ("因为", "因此", "由于", "所以", "从而", "致使", "导致", "使得", "故"),
    ),
    "hedging": (
        re.compile(r"\b(?:may|might|could|approximately|about|around|likely|suggests?|suggested|appears?)\b", re.I),
        ("可能", "约", "大概", "或许", "有望", "表明", "提示", "似乎", "倾向", "推测", "近似"),
    ),
}

ALIASES = {
    "paper_card": "metadata",
    "document_info": "metadata", "source_info": "metadata",
    "paper_info": "metadata", "metadata": "metadata",
    "glossary": "glossary", "terms": "glossary", "terminology": "glossary",
    "term_table": "glossary", "terminology_table": "glossary",
    "translation": "translations", "translations": "translations",
    "paragraphs": "translations", "segments": "translations",
    "translated_paragraphs": "translations", "bilingual": "translations",
    "bilingual_paragraphs": "translations", "bilingual_sections": "translations",
    "bilingual_text": "translations", "translation_units": "translations",
    "translation_result": "translations", "translation_results": "translations",
    "answers": "answers", "qa": "answers", "question_answers": "answers",
    "verification": "verification", "quality_report": "verification",
    "quality_checks": "verification", "validation": "verification",
    "uncertainty": "uncertainty", "uncertainties": "uncertainty",
    "limitations": "limitations", "source": "sources", "sources": "sources",
    "changes": "change_log", "changes_log": "change_log", "change_log": "change_log",
    "artifacts": "artifacts", "contract_check": "contract_check",
    "case_id": "case_id", "status": "status", "summary": "summary",
}


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def norm_edge(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().lower()


def normalize_quote(text: str) -> str:
    """Conservative Unicode/layout normalization; never changes wording."""
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    text = re.sub(r"(?m)^\s*(?:page\s+)?\d+\s*$", "", text, flags=re.I)
    text = re.sub(r"([A-Za-z])-[ \t\r\n]+(?=[a-z])", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def locate_quote(source: str, quote: str) -> dict[str, Any]:
    """Verify an evidence quote against its cited source after normalization."""
    normalized_source = normalize_quote(source)
    normalized_quote = normalize_quote(quote)
    if not normalized_quote:
        return {"found": False, "start": None, "end": None, "strategy": "empty_quote"}
    index = normalized_source.find(normalized_quote)
    if index >= 0:
        return {"found": True, "start": index, "end": index + len(normalized_quote),
                "strategy": "nfkc_whitespace_dehyphenation"}
    compact_source = re.sub(r"\s+", "", normalized_source)
    compact_quote = re.sub(r"\s+", "", normalized_quote)
    index = compact_source.find(compact_quote)
    if index >= 0:
        return {"found": True, "start": index, "end": index + len(compact_quote),
                "strategy": "compact_layout_fallback"}
    return {"found": False, "start": None, "end": None, "strategy": "not_found"}


def normalize_question(text: str) -> str:
    text = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s*", "", text.strip())
    text = re.sub(r"^问题\s*[：:]\s*", "", text)
    return re.sub(r"\s+", "", text)


def extract_task_questions(task_md: str) -> list[str]:
    questions: list[str] = []
    for raw in task_md.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        plain = re.sub(r"^问题\s*[：:]\s*\*{0,2}", "", line).replace("**", "")
        candidate = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s*", "", plain).strip()
        if "?" in candidate or "？" in candidate or re.match(r"^问题\s*[：:]", line):
            normalized = normalize_question(candidate)
            if normalized:
                questions.append(normalized)
    return list(dict.fromkeys(questions))


INSTRUCTION_VERB_RE = re.compile(
    r"^(?:请(?:\s|务必)?)?(?:翻译|说明|解释|列出|罗列|比较|总结|概括|提取|标注|指出|"
    r"回答|定位|输出|生成|确保|提供|完成|分析|评估|给出|保留|锁定|统一|检查|核验|"
    r"生成|交付|覆盖|包含|对应|写入|维护|不要|不得|需|需要|要求)",
    re.I,
)


def extract_task_instructions(task_md: str) -> list[dict[str, Any]]:
    """Extract non-question task instructions so every requirement gets a disposition.

    Questions are handled separately by ``extract_task_questions``; explicit list
    items and action-verb lines become instruction entries the Agent must close
    out in ``extra.json.requirements`` before the result may be marked complete.
    """
    question_set = set(extract_task_questions(task_md))
    instructions: list[dict[str, Any]] = []
    in_code_fence = False
    for raw in task_md.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_code_fence = not in_code_fence
            continue
        if in_code_fence or not line or line.startswith("#"):
            continue
        is_list_item = bool(re.match(r"^\s*(?:[-*+]|\d+[.)])\s*", line))
        plain = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s*", "", line).replace("**", "").strip()
        normalized = normalize_question(plain)
        if normalized in question_set:
            continue
        if not plain:
            continue
        if is_list_item or INSTRUCTION_VERB_RE.search(plain):
            instructions.append({
                "id": f"R{len(instructions) + 1:03d}",
                "kind": "instruction",
                "text": plain,
                "normalized": normalized,
            })
    return instructions


def extract_contract_fields(contract: Any) -> list[str]:
    """Extract top-level original field names without inventing contract fields."""
    reserved = {"description", "title", "type", "additionalProperties", "$schema", "version"}
    if contract is None:
        return []
    if isinstance(contract, list):
        fields: list[str] = []
        for item in contract:
            if isinstance(item, str):
                fields.append(item)
            elif isinstance(item, dict):
                value = item.get("name", item.get("field", item.get("key")))
                if isinstance(value, str):
                    fields.append(value)
        return list(dict.fromkeys(fields))
    if not isinstance(contract, dict):
        return []
    fields: list[str] = []
    if isinstance(contract.get("properties"), dict):
        fields.extend(contract["properties"].keys())
    for key in ("required", "fields"):
        value = contract.get(key)
        if isinstance(value, list):
            fields.extend(extract_contract_fields(value))
        elif isinstance(value, dict):
            fields.extend(value.keys())
    if fields:
        return list(dict.fromkeys(fields))
    return [key for key in contract if key not in reserved and key not in ("required", "fields")]


def contract_field_types(contract: Any) -> dict[str, Any]:
    if not isinstance(contract, dict):
        return {}
    types: dict[str, Any] = {}
    specs = []
    if isinstance(contract.get("properties"), dict):
        specs.extend(contract["properties"].items())
    if isinstance(contract.get("fields"), dict):
        specs.extend(contract["fields"].items())
    for name, spec in specs:
        if isinstance(spec, dict) and (
            isinstance(spec.get("type"), str)
            or (isinstance(spec.get("type"), list) and all(isinstance(item, str) for item in spec["type"]))
        ):
            types[name] = spec["type"]
    return types


def find_task(case_path: Path, case: dict[str, Any]) -> str:
    candidates = [case_path.parent / "task.md", Path("/input/task.md")]
    for candidate in candidates:
        if candidate.exists():
            return candidate.read_text(encoding="utf-8")
    for key in ("task_md", "task", "instructions", "prompt"):
        if isinstance(case.get(key), str):
            return case[key]
    return ""


def normalize_glossary_items(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict) and isinstance(value.get("terms"), list):
        value = value["terms"]
    if isinstance(value, dict):
        return [{"source": str(source), "target": str(target)} for source, target in value.items()]
    if not isinstance(value, list):
        return []
    items = []
    for item in value:
        if isinstance(item, dict) and item.get("source"):
            items.append({"source": str(item["source"]), "target": str(item.get("target", "")),
                          "note": str(item.get("note", ""))})
    return items


def discover_input_glossary(case_path: Path, case: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("glossary", "terminology", "terms"):
        items = normalize_glossary_items(case.get(key))
        if items:
            return items
    roots = [case_path.parent]
    if Path("/input").exists() and Path("/input").resolve() != case_path.parent.resolve():
        roots.append(Path("/input"))
    for root in roots:
        for path in sorted(root.glob("*")):
            if not path.is_file() or not any(word in path.stem.lower() for word in ("glossary", "terminology")):
                continue
            try:
                if path.suffix.lower() == ".json":
                    items = normalize_glossary_items(read_json(path))
                elif path.suffix.lower() == ".csv":
                    with path.open(encoding="utf-8-sig", newline="") as handle:
                        items = normalize_glossary_items(list(csv.DictReader(handle)))
                else:
                    continue
                if items:
                    return items
            except (OSError, ValueError, csv.Error):
                continue
    return []


def discover_pdf(case_path: Path, case: dict[str, Any], explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"PDF not found: {path}")
        return path
    for key in ("pdf", "pdf_path", "paper_pdf"):
        if isinstance(case.get(key), str):
            candidate = Path(case[key])
            if not candidate.is_absolute():
                candidate = case_path.parent / candidate
            if candidate.is_file():
                return candidate.resolve()
    for root in (case_path.parent, Path("/input")):
        if root.exists():
            pdfs = sorted(p for p in root.rglob("*.pdf") if p.is_file())
            if pdfs:
                return pdfs[0].resolve()
    return None


def extract_pdf_pages(pdf: Path) -> tuple[list[str], str, list[str]]:
    """Four-level extraction with no mandatory third-party dependency."""
    warnings: list[str] = []
    try:
        import fitz  # type: ignore
        with fitz.open(str(pdf)) as document:
            pages = [page.get_text("text", sort=True) for page in document]
        if any(page.strip() for page in pages):
            return pages, "fitz", warnings
        warnings.append("fitz returned no usable text; trying pypdf.")
    except Exception as exc:
        warnings.append(f"fitz unavailable/failed: {type(exc).__name__}: {exc}")
    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(str(pdf))
        pages = [(page.extract_text() or "") for page in reader.pages]
        if any(page.strip() for page in pages):
            return pages, "pypdf", warnings
        warnings.append("pypdf returned no usable text; trying pdftotext.")
    except Exception as exc:
        warnings.append(f"pypdf unavailable/failed: {type(exc).__name__}: {exc}")
    executable = shutil.which("pdftotext")
    if executable:
        proc = subprocess.run(
            [executable, "-enc", "UTF-8", str(pdf), "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if proc.returncode == 0:
            text = proc.stdout.decode("utf-8", errors="replace")
            pages = text.split("\f")
            if pages and not pages[-1].strip():
                pages.pop()
            if any(page.strip() for page in pages):
                return pages, "pdftotext", warnings
        warnings.append("pdftotext failed/empty: " + proc.stderr.decode("utf-8", errors="replace")[:300])
    else:
        warnings.append("pdftotext unavailable; trying stdlib extraction.")
    # Last-resort extraction covers uncompressed literal PDF text operators only.
    # Compressed streams and scanned pages still require OCR and are not guessed.
    try:
        data = pdf.read_bytes().decode("latin-1", errors="ignore")
        literals = re.findall(r"\((?:\\.|[^\\)])*\)\s*(?:Tj|['\"])", data)
        values = [item[:item.rfind(")") + 1][1:-1] for item in literals]
        values = [re.sub(r"\\([()\\])", r"\1", value) for value in values]
        text = " ".join(values)
        if text.strip():
            return [text], "stdlib-literal", warnings + ["Stdlib extraction is limited to uncompressed literal text operators."]
        warnings.append("Stdlib extraction found no text layer; OCR is required.")
    except Exception as exc:
        warnings.append(f"Stdlib extraction failed: {type(exc).__name__}: {exc}")
    return [], "none", warnings


def read_text_pages(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def remove_running_edges(pages: list[str]) -> tuple[list[list[str]], list[str]]:
    raw = [[line.strip() for line in page.splitlines()] for page in pages]
    warnings: list[str] = []
    if len(raw) < 3:
        return raw, warnings
    candidates: Counter[str] = Counter()
    for lines in raw:
        nonempty = [line for line in lines if line]
        if not nonempty:
            continue
        for line in {nonempty[0], nonempty[-1]}:
            if len(line) <= 150 and not CAPTION_RE.match(line):
                candidates[norm_edge(line)] += 1
    threshold = max(3, int(len(raw) * 0.6))
    repeated = {key for key, count in candidates.items() if count >= threshold and key}
    cleaned: list[list[str]] = []
    for lines in raw:
        indexes = [i for i, line in enumerate(lines) if line]
        edge_indexes = {indexes[0], indexes[-1]} if indexes else set()
        kept = []
        for i, line in enumerate(lines):
            if i in edge_indexes and norm_edge(line) in repeated:
                continue
            # Standalone page numbers at a page edge are navigation noise.
            if i in edge_indexes and re.fullmatch(r"(?:page\s+)?\d+(?:\s+of\s+\d+)?", line, re.I):
                continue
            kept.append(line)
        cleaned.append(kept)
    if repeated:
        warnings.append(f"Removed {len(repeated)} repeated running header/footer pattern(s).")
    return cleaned, warnings


def join_lines(lines: Iterable[str]) -> str:
    output = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if not output:
            output = line
        elif re.search(r"[A-Za-z]-$", output) and re.match(r"^[a-z]", line):
            output = output[:-1] + line
        else:
            output += " " + line
    return re.sub(r"\s+", " ", output).strip()


def join_lines_layout(lines: Iterable[str]) -> str:
    return "\n".join(line.strip() for line in lines if line.strip())


def looks_like_table(layout_text: str) -> bool:
    """Detect pipe/tab tables or multi-line fixed-width column blocks."""
    if " | " in layout_text or "\t" in layout_text:
        return True
    lines = [line for line in layout_text.splitlines() if line.strip()]
    if len(lines) < 2:
        return False
    matching = 0
    for line in lines:
        cells = [cell for cell in re.split(r"\s{3,}", line.strip()) if cell]
        if len(cells) >= 3:
            matching += 1
    return matching >= 2


def page_blocks(lines: list[str]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    buf: list[str] = []
    start = 0

    def flush(end: int) -> None:
        nonlocal buf, start
        text = join_lines(buf)
        if text:
            blocks.append({"text": text, "layout_text": join_lines_layout(buf),
                           "start_line": start, "end_line": end})
        buf = []

    for i, line in enumerate(lines, 1):
        if not line.strip():
            flush(i - 1)
            continue
        stripped = line.strip()
        # A multi-column row must not be mistaken for a numbered section heading.
        heading_like = bool(HEADING_RE.match(stripped)) and not (
            len([cell for cell in re.split(r"\s{3,}", stripped) if cell]) >= 3
        )
        is_edge_block = bool(heading_like or CAPTION_RE.match(stripped))
        if is_edge_block:
            flush(i - 1)
            blocks.append({"text": stripped, "layout_text": stripped,
                           "start_line": i, "end_line": i})
            continue
        if not buf:
            start = i
        buf.append(line)
    flush(len(lines))
    return blocks


NUMBER_TOKEN = r"[+\-−]?(?:(?:\d+(?:,\d{3})*(?:\.\d+)?)|(?:\.\d+))(?:[eE][+\-−]?\d+)?%?"
NUMERIC_FULL_RE = re.compile(r"^(?:" + NUMBER_TOKEN + r")$")
NUMERIC_RANGE_RE = re.compile(r"^" + NUMBER_TOKEN + r"\s*[-–—]\s*" + NUMBER_TOKEN + r"$")
UNITS_PATTERN = r"(?:°C|℃|K|eV|keV|MeV|GeV|Hz|kHz|MHz|GHz|Pa|kPa|MPa|GPa|bar|atm|J|kJ|MJ|cal|kcal|mol|mmol|µmol|μmol|nmol|mM|uM|µM|μM|nM|M|mL|µL|μL|nL|L|mg|µg|μg|ng|kg|g|nm|µm|μm|mm|cm|km|ms|µs|μs|ns|min|s|h|V|mV|A|mA|W|kW)"
UNIT_FULL_RE = re.compile(r"^(?:" + UNITS_PATTERN + r")$", re.I)


def protected_tokens(text: str) -> list[str]:
    patterns = [
        r"\$[^$\n]+\$", r"\\\([^\n]+?\\\)", r"\\\[[^\n]+?\\\]",
        r"https?://[^\s]+", r"\b(?:doi\s*:\s*)?10\.\d{4,9}/[^\s]+",
        r"\[[0-9][0-9,;\-–—\s]*\]", r"\(\d+(?:\s*[,;]\s*\d+)*\)",
        r"\b(?:Fig(?:ure)?s?\.?|Tables?|Eq(?:uation)?s?\.?|Sections?)\s*[SIVX]*\d+(?:\.\d+)*(?:\s*[-–—]\s*[SIVX]*\d+(?:\.\d+)*)?",
        NUMBER_TOKEN + r"\s*[-–—]\s*" + NUMBER_TOKEN,
        r"(?<![\w.])" + NUMBER_TOKEN,
        r"[<>≤≥=≠]",
        r"\b[a-zA-Z][a-zA-Z0-9]*_[a-zA-Z0-9_]+\b",
    ]
    found: list[tuple[int, str]] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            found.append((match.start(), match.group(0)))
    # Unit matching is case-sensitive; k and K are not interchangeable.
    unit_pattern = r"(?<![\w.])" + NUMBER_TOKEN + r"\s*(" + UNITS_PATTERN + r")(?![A-Za-z0-9_])"
    for match in re.finditer(unit_pattern, text, re.I):
        found.append((match.start(1), match.group(1)))
    for match in re.finditer(r"[α-ωΑ-Ω]+", text):
        found.append((match.start(), match.group(0)))
    found.sort(key=lambda item: item[0])
    return list(dict.fromkeys(token for _, token in found))


def token_occurrences(text: str, token: str) -> int:
    if NUMERIC_FULL_RE.match(token) or NUMERIC_RANGE_RE.match(token):
        pattern = r"(?<![\w.,+\-−])" + re.escape(token) + r"(?![\w.,+\-−])"
        return len(re.findall(pattern, text))
    if UNIT_FULL_RE.match(token):
        return len(re.findall(r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])", text))
    return text.count(token)


CANDIDATE_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "these", "those", "which",
    "where", "when", "into", "their", "were", "have", "been", "will", "would",
    "could", "should", "than", "then", "there", "here", "also", "using", "used",
    "based", "between", "during", "after", "before", "other", "each", "more",
    "such", "table", "figure", "section", "page", "results", "methods",
    "introduction", "conclusion", "abstract", "references", "journal", "doi",
    "https", "http", "www", "number", "value",
}
ACRONYM_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,9}\b")
ROMAN_NUMERAL = {"I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"}
HYPHEN_TERM_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+){1,3}\b")


def extract_candidate_terms(paragraphs: list[dict[str, Any]], max_terms: int = 48) -> list[dict[str, Any]]:
    """Deterministic candidate terminology so an empty glossary cannot look perfect.

    Acronyms, hyphenated compounds and repeated content words occurring at least
    twice are surfaced for the Agent to adopt into the glossary or explicitly
    ignore in ``extra.json.term_dispositions``. This is a review prompt, not a
    semantic claim.
    """
    counts: Counter[tuple[str, str]] = Counter()
    for para in paragraphs:
        text = para.get("source", "")
        for match in ACRONYM_RE.finditer(text):
            token = match.group(0)
            if token not in ROMAN_NUMERAL:
                counts[("acronym", token)] += 1
        for match in HYPHEN_TERM_RE.finditer(text):
            counts[("hyphen", match.group(0))] += 1
        for match in re.finditer(r"\b[a-z][a-z0-9]{4,}\b", text.lower()):
            token = match.group(0)
            if token not in CANDIDATE_STOPWORDS:
                counts[("token", token)] += 1
    candidates = [
        {"term": token, "kind": kind, "occurrences": count}
        for (kind, token), count in counts.items() if count >= 2
    ]
    candidates.sort(key=lambda item: (-item["occurrences"], item["kind"], item["term"]))
    return candidates[:max_terms]


def build_paragraphs(pages: list[str], max_pages: int) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    omitted = max(0, len(pages) - max_pages)
    if omitted:
        warnings.append(f"Only the first {max_pages} pages were parsed; {omitted} page(s) remain unprocessed.")
        pages = pages[:max_pages]
    cleaned, edge_warnings = remove_running_edges(pages)
    warnings.extend(edge_warnings)
    paragraphs: list[dict[str, Any]] = []
    section_id = "S00"
    section_title = "Front matter"
    in_references = False

    for page_num, lines in enumerate(cleaned, 1):
        character_count = len("".join(lines))
        if character_count == 0:
            warnings.append(f"Page {page_num} has no text; OCR or visual inspection is required.")
        elif character_count < 40:
            warnings.append(f"Page {page_num} has sparse extracted text; verify against the PDF if this is unexpected.")
        for block in page_blocks(lines):
            text = block["text"]
            layout_text = block.get("layout_text", text)
            is_heading = bool(HEADING_RE.match(text))
            if is_heading:
                section_id = f"S{len({p['sid'] for p in paragraphs}) + 1:02d}"
                section_title = text.rstrip(":")
                in_references = bool(REFERENCE_HEADING_RE.match(text))
            kind = "paragraph"
            if is_heading:
                kind = "heading"
            elif CAPTION_RE.match(text):
                kind = "caption"
            elif in_references:
                kind = "reference"
            elif looks_like_table(layout_text):
                kind = "table"
            elif any(token in text for token in ("\\frac", "\\sum", "\\int", "$")):
                kind = "formula"

            # Merge cross-page continuations conservatively. A heading or caption
            # starts a new unit; an unfinished prior paragraph may continue.
            if paragraphs and not is_heading and not CAPTION_RE.match(text):
                previous = paragraphs[-1]
                continuation_cue = bool(
                    previous["source"].endswith("-")
                    or re.match(r"^[a-z,;:.)\]]", text)
                )
                list_start = bool(re.match(r"^(?:[(\[]?\d+[).\]]|[•*]|[-–—]\s)", text))
                continued = (
                    previous["end_page"] == page_num - 1
                    and not TERMINAL_RE.search(previous["source"])
                    and continuation_cue and not list_start
                )
                if previous["end_page"] == page_num - 1 and not TERMINAL_RE.search(previous["source"]) and not continued:
                    warnings.append(f"Page {page_num} begins with an ambiguous paragraph boundary; preserved as separate units.")
                if continued and previous["kind"] not in ("heading", "caption", "reference"):
                    if re.search(r"[A-Za-z]-$", previous["source"]) and re.match(r"^[a-z]", text):
                        previous["source"] = previous["source"][:-1] + text
                    else:
                        joiner = "" if previous["source"].endswith("-") else " "
                        previous["source"] = previous["source"] + joiner + text
                    previous["layout_source"] = previous.get("layout_source", previous["source"]) + "\n" + layout_text
                    previous["end_page"] = page_num
                    previous["pages"] = list(range(previous["start_page"], page_num + 1))
                    previous["end_line"] = block["end_line"]
                    previous["source_sha256"] = sha256_text(previous["source"])
                    previous["protected_tokens"] = protected_tokens(previous["source"])
                    continue

            pid = f"P{len(paragraphs) + 1:06d}"
            paragraphs.append({
                "pid": pid, "sid": section_id, "section": section_title,
                "kind": kind, "source": text, "layout_source": layout_text,
                "source_sha256": sha256_text(text),
                "start_page": page_num, "end_page": page_num, "pages": [page_num],
                "start_line": block["start_line"], "end_line": block["end_line"],
                "protected_tokens": protected_tokens(text),
            })
    return paragraphs, warnings


def split_oversized_paragraphs(paragraphs: list[dict[str, Any]], limit: int) -> tuple[list[dict[str, Any]], list[str]]:
    """Split only sentence-boundary-safe oversized units before any drafting."""
    output: list[dict[str, Any]] = []
    warnings: list[str] = []
    split_count = 0
    for para in paragraphs:
        if len(para["source"]) <= limit:
            output.append(para)
            continue
        sentences = re.split(r"(?<=[.!?;])\s+(?=[A-Z0-9(])", para["source"])
        if len(sentences) < 2 or any(len(sentence) > limit for sentence in sentences):
            warnings.append(f"{para['pid']} exceeds chunk_chars and has no safe sentence split; translate it atomically or trim scope only with task authorization.")
            output.append(para)
            continue
        pieces: list[str] = []
        current = ""
        for sentence in sentences:
            candidate = (current + " " + sentence).strip()
            if current and len(candidate) > limit:
                pieces.append(current)
                current = sentence
            else:
                current = candidate
        if current:
            pieces.append(current)
        if len(pieces) < 2:
            output.append(para)
            continue
        split_count += 1
        for index, piece in enumerate(pieces, 1):
            child = dict(para)
            child.update({"source": piece, "source_sha256": sha256_text(piece),
                          "protected_tokens": protected_tokens(piece),
                          "split_group": para["source_sha256"][:16], "split_index": index,
                          "split_total": len(pieces), "parent_source_sha256": para["source_sha256"]})
            output.append(child)
        warnings.append(f"{para['pid']} was split into {len(pieces)} sentence-aligned subunits for response-budget safety.")
    for index, para in enumerate(output, 1):
        para["pid"] = f"P{index:06d}"
    if split_count:
        warnings.append(f"Split {split_count} oversized paragraph(s); parent hashes and split indices are preserved.")
    return output, warnings


def make_chunks(paragraphs: list[dict[str, Any]], max_chars: int) -> list[dict[str, Any]]:
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for para in paragraphs:
        length = len(para["source"])
        if current and size + length > max_chars:
            groups.append(current)
            current, size = [], 0
        current.append(para)
        size += length
    if current:
        groups.append(current)
    chunks = []
    for index, group in enumerate(groups, 1):
        first, last = group[0], group[-1]
        chunks.append({
            "chunk_id": f"C{index:03d}", "file": f"chunks/chunk_{index:03d}.json",
            "translation_file": f"translations/chunk_{index:03d}.json",
            "pids": [p["pid"] for p in group], "source_chars": sum(len(p["source"]) for p in group),
            "pages": sorted({page for p in group for page in p["pages"]}),
            "context_before": paragraphs[max(0, paragraphs.index(first) - 1)]["source"][:500] if paragraphs.index(first) else "",
            "context_after": paragraphs[min(len(paragraphs) - 1, paragraphs.index(last) + 1)]["source"][-500:] if paragraphs.index(last) + 1 < len(paragraphs) else "",
        })
    return chunks


def run_prepare(args: argparse.Namespace) -> dict[str, Any]:
    case_path = Path(args.case).resolve()
    case = read_json(case_path)
    if not isinstance(case, dict):
        raise ValueError("case.json must contain an object")
    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    (work / "chunks").mkdir(exist_ok=True)
    (work / "translations").mkdir(exist_ok=True)
    task_md = find_task(case_path, case)
    (work / "task.md").write_text(task_md, encoding="utf-8")
    sources: list[str] = []
    warnings: list[str] = []
    extractor = "text"
    extraction_notes: list[str] = []
    if args.text_file:
        text_path = Path(args.text_file).resolve()
        pages = read_text_pages(text_path)
        sources.append(text_path.name)
        pdf = discover_pdf(case_path, case, args.pdf) if args.pdf else None
    else:
        pdf = discover_pdf(case_path, case, args.pdf)
        if pdf is None:
            raise FileNotFoundError("No PDF found; provide --pdf or an OCR/text extraction via --text-file")
        pages, extractor, extraction_notes = extract_pdf_pages(pdf)
        if extractor in ("none", "stdlib-literal"):
            warnings.extend(extraction_notes)
        sources.append(pdf.name)
    case_id = str(case.get("case_id", case.get("id", case_path.stem)))
    paragraphs, parse_warnings = build_paragraphs(pages, args.max_pages)
    warnings.extend(parse_warnings)
    paragraphs, split_warnings = split_oversized_paragraphs(paragraphs, args.chunk_chars)
    warnings.extend(split_warnings)
    chunks = make_chunks(paragraphs, args.chunk_chars)
    manifest = {
        "schema_version": SCHEMA_VERSION, "case_id": case_id,
        "paragraphs": paragraphs, "chunks": [{k: v for k, v in c.items() if k not in ("context_before", "context_after")} for c in chunks],
        "sources": sources, "extractor": extractor,
    }
    write_json(work / "manifest.json", manifest)
    for chunk in chunks:
        group = [p for p in paragraphs if p["pid"] in set(chunk["pids"])]
        payload = {**chunk, "case_id": case_id, "paragraphs": group,
                   "output_instruction": "Write only the declared translation_file with chunk_id and translations[{pid,translation,translation_notes}]."}
        write_json(work / chunk["file"], payload)
    ids = [p["pid"] for p in paragraphs]
    scope = {"required_ids": ids, "excluded_ids": [],
             "scope_reason": "Default: all extracted units. Edit only to implement an explicit range/exclusion in task.md."}
    write_json(work / "scope.json", scope)
    initial_terms = discover_input_glossary(case_path, case)
    candidate_terms = extract_candidate_terms(paragraphs)
    write_json(work / "candidate_terms.json", {"candidates": candidate_terms})
    write_json(work / "glossary.json", {"terms": initial_terms, "candidate_terms": candidate_terms,
               "policy": "One canonical target per source term. Adopt supplied targets and candidate terms, "
                         "or record an explicit ignore in extra.json.term_dispositions before translating chunks."})
    task_requirements = extract_task_instructions(task_md)
    write_json(work / "requirements.json", {"requirements": task_requirements})
    contract = case.get("output_contract")
    contract_fields = extract_contract_fields(contract)
    status = "blocked" if not paragraphs else ("partial" if warnings else "complete")
    prepare = {
        "schema_version": SCHEMA_VERSION, "case_id": case_id, "status": status,
        "source_language": "auto", "target_language": "zh-CN (override in extra.json if task.md differs)",
        "extractor": extractor, "extraction_notes": extraction_notes,
        "pages_seen": len(pages), "paragraph_count": len(paragraphs),
        "chunk_count": len(chunks), "chunk_chars": args.chunk_chars,
        "sources": sources, "contract_fields": contract_fields,
        "contract_types": contract_field_types(contract),
        "task_md": task_md, "task_requirements": task_requirements,
        "candidate_term_count": len(candidate_terms),
        "warnings": list(dict.fromkeys(warnings)),
        "next": ["Read task.md, requirements.json and all assigned chunk files",
                 "Pin scope.json and glossary.json (adopt or explicitly ignore candidate terms)",
                 "Translate each chunk into translations/", "Write extra.json including every output_contract field",
                 "Close every requirement in extra.json.requirements", "Run finalize and inspect verification.json"],
    }
    write_json(work / "prepare.json", prepare)
    return prepare


def infer_alias(field: str) -> str | None:
    """Map only explicit, semantics-safe aliases; special fields require extra.json."""
    normalized = field.strip().lower().replace("-", "_").replace(" ", "_")
    return ALIASES.get(normalized)


def derived_contract_value(field: str, rows: list[dict[str, Any]]) -> tuple[bool, Any]:
    name = field.strip().lower().replace("-", "_").replace(" ", "_")
    if name == "captions":
        return True, [row for row in rows if row["kind"] == "caption"]
    if name in ("figure_captions", "figures", "figure_legends"):
        return True, [row for row in rows if row["kind"] == "caption" and not row["source"].lower().startswith("table ")]
    if name in ("table_captions", "tables", "table_contents"):
        return True, [row for row in rows if row["kind"] == "table" or row["source"].lower().startswith("table ")]
    if name in ("equations", "formulas", "equation_list"):
        return True, [row for row in rows if row["kind"] == "formula"]
    if name in ("references", "bibliography", "reference_entries"):
        return True, [row for row in rows if row["kind"] == "reference"]
    if name in ("source_text", "full_source", "original_text"):
        return True, "\n\n".join(row["source"] for row in rows)
    if name in ("target_text", "translated_text", "full_translation", "translation_text"):
        return True, "\n\n".join(row["translation"] for row in rows)
    return False, None


def json_type_matches(value: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return any(json_type_matches(value, option) for option in expected)
    if expected == "null":
        return value is None
    if value is None:
        return False
    checks = {
        "object": lambda item: isinstance(item, dict),
        "array": lambda item: isinstance(item, list),
        "string": lambda item: isinstance(item, str),
        "boolean": lambda item: isinstance(item, bool),
        "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
        "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
        "null": lambda item: item is None,
    }
    return checks.get(expected, lambda item: True)(value)


def contains_source_term(source: str, term: str) -> bool:
    if re.search(r"[A-Za-z0-9]", term):
        return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", source, re.I))
    return term in source


def top_level_extra(work: Path, draft: str | None) -> dict[str, Any]:
    extra = read_json(work / "extra.json", {}) or {}
    if not isinstance(extra, dict):
        raise ValueError("extra.json must contain an object")
    if draft:
        other = read_json(Path(draft).resolve())
        if not isinstance(other, dict):
            raise ValueError("draft must contain an object")
        extra = {**other, **extra}
    return extra


def collect_glossary(work: Path, chunk_drafts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    canonical = read_json(work / "glossary.json", {"terms": []})
    raw_terms = canonical.get("terms", []) if isinstance(canonical, dict) else canonical
    terms: list[dict[str, Any]] = list(raw_terms) if isinstance(raw_terms, list) else []
    for draft in chunk_drafts:
        additions = draft.get("glossary", [])
        if isinstance(additions, list):
            terms.extend(additions)
    merged: dict[str, dict[str, Any]] = {}
    conflicts: list[str] = []
    for item in terms:
        if not isinstance(item, dict) or not item.get("source"):
            continue
        source = str(item["source"]).strip()
        target = str(item.get("target", "")).strip()
        key = source.casefold()
        if key in merged and target and merged[key]["target"] and target != merged[key]["target"]:
            conflicts.append(f"{source}: {merged[key]['target']!r} vs {target!r}")
            continue
        if key not in merged:
            merged[key] = {"source": source, "target": target,
                           "note": str(item.get("note", "")), "pids": []}
        elif not merged[key]["note"] and item.get("note"):
            merged[key]["note"] = str(item["note"])
    return list(merged.values()), sorted(set(conflicts))


def run_finalize(args: argparse.Namespace) -> dict[str, Any]:
    work = Path(args.work).resolve()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest = read_json(work / "manifest.json")
    prepare = read_json(work / "prepare.json", {})
    paragraphs = manifest["paragraphs"]
    para_by_id = {p["pid"]: p for p in paragraphs}
    order = {p["pid"]: i for i, p in enumerate(paragraphs)}
    scope = read_json(work / "scope.json", {})
    required = set(scope.get("required_ids") or para_by_id.keys())
    excluded = set(scope.get("excluded_ids") or [])
    invalid_scope = sorted((required | excluded) - set(para_by_id))
    required &= set(para_by_id)
    excluded &= set(para_by_id)
    extra = top_level_extra(work, args.draft)

    files = sorted((work / "translations").glob("chunk_*.json"))
    if args.draft:
        draft_path = Path(args.draft).resolve()
        if draft_path.parent != (work / "translations"):
            files.append(draft_path)
    chunk_drafts: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    draft_read_errors: list[str] = []
    for file in files:
        try:
            draft = read_json(file)
            if not isinstance(draft, dict):
                raise ValueError("chunk draft must be an object")
            chunk_drafts.append(draft)
            translations = draft.get("translations", [])
            if not isinstance(translations, list):
                raise ValueError("translations must be an array")
            entries.extend(item for item in translations if isinstance(item, dict))
        except Exception as exc:
            draft_read_errors.append(f"{file.name}: {exc}")

    seen: Counter[str] = Counter(str(item.get("pid", "")) for item in entries)
    duplicates = sorted(pid for pid, count in seen.items() if pid and count > 1)
    unknown = sorted(set(seen) - set(para_by_id) - {""})
    latest = {str(item.get("pid", "")): item for item in entries if item.get("pid") in para_by_id}
    translated_ids = set(latest)
    missing = sorted(required - translated_ids, key=order.get)
    out_of_scope = sorted(translated_ids - required - excluded, key=order.get)
    glossary, glossary_conflicts = collect_glossary(work, chunk_drafts)

    candidate_terms = read_json(work / "candidate_terms.json", {}).get("candidates", [])
    if not isinstance(candidate_terms, list):
        candidate_terms = []
    covered_sources = {str(term.get("source", "")).casefold() for term in glossary if term.get("source")}
    dispositions = extra.get("term_dispositions", [])
    disposed_terms: set[str] = set()
    if isinstance(dispositions, list):
        for item in dispositions:
            if isinstance(item, dict) and item.get("term"):
                disposed_terms.add(str(item["term"]).casefold())
    unresolved_candidates = [
        {"term": c["term"], "kind": c.get("kind"), "occurrences": c.get("occurrences")}
        for c in candidate_terms
        if str(c.get("term", "")).casefold() not in covered_sources
        and str(c.get("term", "")).casefold() not in disposed_terms
    ]

    quality: dict[str, Any] = {}
    protected_checked = protected_passed = glossary_checked = glossary_passed = 0
    relation_checked = relation_warned = 0
    for pid in sorted(translated_ids, key=order.get):
        para = para_by_id[pid]
        item = latest[pid]
        raw_target = item.get("translation", "")
        raw_notes = item.get("translation_notes", item.get("rationale", ""))
        target = raw_target.strip() if isinstance(raw_target, str) else ""
        translation_notes = raw_notes.strip() if isinstance(raw_notes, str) else ""
        errors: list[str] = []
        warnings: list[str] = []
        if not isinstance(raw_target, str):
            errors.append("invalid_translation_type")
        if not isinstance(raw_notes, str):
            errors.append("invalid_translation_notes_type")
        if not target:
            errors.append("empty_translation")
        if re.match(r"^\s*[\[【]?(?:未译|无法辨读|无法翻译|待翻译|NOT_TRANSLATED|UNTRANSLATED|TRANSLATION_FAILED)\b", target, re.I):
            errors.append("untranslated_or_failed_placeholder")
        target_language = str(extra.get("target_language", "zh-CN")).lower()
        source_normalized = "".join(character for character in unicodedata.normalize("NFKC", para["source"]).casefold() if character.isalnum())
        target_normalized = "".join(character for character in unicodedata.normalize("NFKC", target).casefold() if character.isalnum())
        has_translatable_lowercase = bool(re.search(r"[a-z]{2,}", para["source"]))
        if (target_language.startswith("zh") and source_normalized == target_normalized
                and para["kind"] not in ("reference", "formula", "table") and has_translatable_lowercase):
            errors.append("source_copied_without_translation")
        missing_tokens: list[str] = []
        for token in para.get("protected_tokens", []):
            if not token:
                continue
            protected_checked += 1
            if token_occurrences(target, token) >= token_occurrences(para["source"], token):
                protected_passed += 1
            else:
                missing_tokens.append(token)
        if missing_tokens:
            errors.append("missing_or_changed_protected_tokens")
        glossary_missing: list[str] = []
        applied_glossary: list[str] = []
        for term in glossary:
            source_term, target_term = term["source"], term["target"]
            if source_term and target_term and contains_source_term(para["source"], source_term):
                glossary_checked += 1
                if target_term in target:
                    glossary_passed += 1
                    applied_glossary.append(f"{source_term}→{target_term}")
                else:
                    glossary_missing.append(f"{source_term}→{target_term}")
        if glossary_missing:
            errors.append("canonical_glossary_not_applied")
        marker_missing: dict[str, list[str]] = {}
        for name, (source_re, targets) in MARKER_GROUPS.items():
            if source_re.search(para["source"]):
                relation_checked += 1
                if not any(target_marker in target for target_marker in targets):
                    marker_missing[name] = list(targets)
                    relation_warned += 1
        if marker_missing:
            warnings.append("semantic_marker_requires_review")
        if not translation_notes:
            parts: list[str] = []
            protected = [token for token in para.get("protected_tokens", []) if token]
            if protected:
                parts.append(f"保留 {len(protected)} 处科学记号")
            if applied_glossary:
                parts.append("术语 " + ", ".join(applied_glossary[:6]))
            if marker_missing:
                parts.append("待复核语义关系：" + "、".join(marker_missing))
            translation_notes = ("；".join(parts) + "。") if parts else "直译；无可复核特殊记号。"
        if pid in out_of_scope:
            warnings.append("outside_required_scope")
        quality[pid] = {
            "status": "fail" if errors else ("review" if warnings else "pass"),
            "errors": errors, "warnings": warnings,
            "translation_notes": translation_notes,
            "missing_protected_tokens": missing_tokens,
            "missing_glossary_terms": glossary_missing,
            "semantic_markers_to_review": marker_missing,
        }

    rows = []
    for pid in sorted(translated_ids, key=order.get):
        para, item = para_by_id[pid], latest[pid]
        raw_target = item.get("translation")
        row = {
            "pid": pid, "sid": para["sid"], "section": para["section"], "kind": para["kind"],
            "pages": para["pages"], "source": para["source"],
            "layout_source": para.get("layout_source", para["source"]),
            "translation": raw_target.strip() if isinstance(raw_target, str) else "",
            "translation_notes": quality[pid].get("translation_notes", ""),
            "evidence": {"pid": pid, "pages": para["pages"], "quote": para["source"],
                         "source_sha256": para["source_sha256"]},
            "quality": quality[pid],
        }
        for key in ("split_group", "split_index", "split_total", "parent_source_sha256"):
            if key in para:
                row[key] = para[key]
        rows.append(row)
    for term in glossary:
        term["pids"] = [p["pid"] for p in paragraphs if contains_source_term(p["source"], term["source"])]

    all_errors = {pid: q for pid, q in quality.items() if q["status"] == "fail" and pid in required}
    verification = {
        "schema_version": SCHEMA_VERSION,
        "required_units": len(required), "translated_required_units": len(required & translated_ids),
        "coverage": (len(required & translated_ids) / len(required)) if required else 0.0,
        "duplicate_pids": duplicates, "unknown_pids": unknown,
        "missing_pids": missing, "out_of_scope_pids": out_of_scope,
        "invalid_scope_pids": invalid_scope, "draft_read_errors": draft_read_errors,
        "protected_tokens_checked": protected_checked,
        "protected_tokens_preserved": protected_passed,
        "protected_token_rate": protected_passed / protected_checked if protected_checked else 1.0,
        "glossary_occurrences_checked": glossary_checked,
        "glossary_occurrences_preserved": glossary_passed,
        "glossary_consistency_rate": glossary_passed / glossary_checked if glossary_checked else 1.0,
        "glossary_conflicts": glossary_conflicts,
        "candidate_terms_total": len(candidate_terms),
        "candidate_terms_unresolved": unresolved_candidates,
        "candidate_term_rate": (1.0 - len(unresolved_candidates) / len(candidate_terms))
                               if candidate_terms else 1.0,
        "semantic_marker_checks": relation_checked,
        "semantic_marker_warnings": relation_warned,
        "failed_pids": sorted(all_errors, key=order.get), "quality": quality,
        "note": "Semantic-marker checks are heuristic review prompts, not semantic proof; "
                "unresolved candidate terms are prompts to adopt or explicitly ignore terminology.",
    }
    incomplete_patterns = ("remain unprocessed", "has no text", "OCR is required", "text extraction failed")
    input_incomplete_warnings = [warning for warning in prepare.get("warnings", [])
                                 if any(pattern in warning for pattern in incomplete_patterns)]
    verification["input_incomplete_warnings"] = input_incomplete_warnings
    answer_problems: list[str] = []
    answers = extra.get("answers", [])
    if not isinstance(answers, list):
        answers, answer_problems = [], ["extra.answers was not an array and was reset"]
    question_problems: list[str] = []
    expected_questions = extract_task_questions(str(prepare.get("task_md", "")))
    provided_questions = {normalize_question(str(item.get("question", ""))) for item in answers if isinstance(item, dict)}
    for question in expected_questions:
        if question not in provided_questions:
            question_problems.append(f"unanswered task question: {question}")
    quote_checks: list[dict[str, Any]] = []
    for answer_index, answer in enumerate(answers):
        if not isinstance(answer, dict):
            answer_problems.append("non-object answer")
            continue
        if not str(answer.get("question", "")).strip():
            answer_problems.append(f"answer {answer_index}: missing question")
        if not str(answer.get("answer", "")).strip():
            answer_problems.append(f"answer {answer_index}: missing direct answer")
        evidence_pids = answer.get("evidence_pids", [])
        evidence_items = answer.get("evidence", [])
        if not isinstance(evidence_items, list):
            answer_problems.append(f"answer {answer_index}: evidence must be an array")
            evidence_items = []
        if not isinstance(evidence_pids, list):
            answer_problems.append(f"answer {answer_index}: evidence_pids must be an array")
            evidence_pids = []
        for pid in evidence_pids:
            if pid not in para_by_id:
                answer_problems.append(f"unknown evidence pid: {pid}")
        if not evidence_pids and not evidence_items:
            answer_problems.append(f"answer {answer_index}: no source evidence supplied")
        if isinstance(evidence_items, list):
            for item in evidence_items:
                if not isinstance(item, dict):
                    answer_problems.append(f"answer {answer_index}: non-object evidence")
                    continue
                pid = str(item.get("pid", ""))
                quote = str(item.get("quote", ""))
                if pid not in para_by_id:
                    answer_problems.append(f"unknown evidence pid: {pid}")
                    continue
                located = locate_quote(para_by_id[pid]["source"], quote)
                quote_checks.append({"answer": answer_index, "pid": pid, "quote": quote, **located})
                if not located["found"]:
                    answer_problems.append(f"answer {answer_index}: quote not found in {pid}")
    verification["expected_task_questions"] = expected_questions
    verification["question_coverage_problems"] = question_problems
    answer_problems.extend(question_problems)
    verification["answer_problems"] = answer_problems
    verification["answer_quote_checks"] = quote_checks
    verification["answer_quote_rate"] = (
        sum(check["found"] for check in quote_checks) / len(quote_checks) if quote_checks else 1.0
    )

    expected_requirements = prepare.get("task_requirements", [])
    if not isinstance(expected_requirements, list):
        expected_requirements = []
    provided_requirements = extra.get("requirements", extra.get("instructions", []))
    covered_requirement_ids: set[str] = set()
    if isinstance(provided_requirements, list):
        for item in provided_requirements:
            if isinstance(item, dict):
                rid = str(item.get("id") or item.get("requirement_id")
                          or item.get("requirement") or item.get("text") or "")
                if rid:
                    covered_requirement_ids.add(rid)
    requirement_problems: list[str] = []
    for requirement in expected_requirements:
        if str(requirement.get("id", "")) not in covered_requirement_ids:
            requirement_problems.append(
                f"unaddressed requirement {requirement.get('id')}: {requirement.get('text')}"
            )
    verification["expected_requirements"] = expected_requirements
    verification["requirement_problems"] = requirement_problems
    verification["requirement_coverage"] = (
        (len(expected_requirements) - len(requirement_problems)) / len(expected_requirements)
        if expected_requirements else 1.0
    )

    case_id = manifest["case_id"]
    metadata = extra.get("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {"value": metadata}
    metadata = {**metadata, "case_id": case_id, "sources": manifest.get("sources", []),
                "extractor": manifest.get("extractor"),
                "source_language": extra.get("source_language", "auto"),
                "target_language": extra.get("target_language", "zh-CN")}
    summary = extra.get("summary") or (
        f"Processed {len(required & translated_ids)}/{len(required)} required translation units; "
        f"protected-token preservation {verification['protected_token_rate']:.1%}; "
        f"glossary consistency {verification['glossary_consistency_rate']:.1%}."
    )
    uncertainty = list(extra.get("uncertainty", []) or [])
    for warning in prepare.get("warnings", []):
        if warning not in uncertainty:
            uncertainty.append(warning)
    if glossary_conflicts:
        uncertainty.append("Unresolved glossary conflicts: " + "; ".join(glossary_conflicts))
    if duplicate_or_unknown := (duplicates or unknown):
        uncertainty.append(f"Duplicate/unknown pids require review: duplicates={duplicates}, unknown={unknown}")
    limitations = extra.get("limitations") or [
        "Mechanical checks establish alignment and token preservation, not full semantic equivalence.",
        "PDF extraction can misorder complex columns, equations, or image-only tables; flagged units require visual/OCR review.",
    ]
    canonical = {
        "case_id": case_id, "summary": summary, "metadata": metadata, "glossary": glossary,
        "translations": rows, "answers": answers, "verification": verification,
        "uncertainty": uncertainty, "limitations": limitations,
        "sources": extra.get("sources", manifest.get("sources", [])),
        "change_log": extra.get("change_log", ["prepare → scoped chunk translation → finalize"]),
        "contract_check": {},
        "artifacts": ["result.json", "bilingual.md", "glossary.json", "verification.json"],
    }
    result: dict[str, Any] = {"case_id": case_id, "status": "partial", **canonical}
    # The same-name extra field takes precedence for task-specific contracts.
    for key, value in extra.items():
        if key not in {"translations", "answers", "glossary", "metadata", "sources"}:
            result[key] = value
    for key, value in canonical.items():
        result[key] = value

    contract_fields = prepare.get("contract_fields", [])
    contract_types = prepare.get("contract_types", {})
    field_checks: dict[str, Any] = {}
    for field in contract_fields:
        source = "extra"
        if field not in extra:
            derived, derived_value = derived_contract_value(field, rows)
            canonical_name = infer_alias(field)
            if derived:
                result[field] = derived_value
                source = "derived:translations"
            elif canonical_name and canonical_name in canonical:
                result[field] = canonical[canonical_name]
                source = f"alias:{canonical_name}"
            elif field in result:
                source = "canonical"
            else:
                result[field] = None
                source = "missing"
        expected_type = contract_types.get(field)
        type_valid = json_type_matches(result.get(field), expected_type) if expected_type else True
        field_checks[field] = {"present": result.get(field) is not None, "source": source,
                               "expected_type": expected_type, "type_valid": type_valid}
    present_count = sum(item["present"] for item in field_checks.values())
    contract_check = {
        "required_fields": contract_fields, "fields": field_checks,
        "present": present_count, "total": len(contract_fields),
        "coverage": present_count / len(contract_fields) if contract_fields else 1.0,
        "missing": [name for name, check in field_checks.items() if not check["present"]],
        "invalid_types": [name for name, check in field_checks.items() if not check["type_valid"]],
    }
    result["contract_check"] = contract_check
    for field in contract_fields:
        if infer_alias(field) == "contract_check":
            result[field] = contract_check

    blocking_issues = bool(
        missing or duplicates or unknown or invalid_scope or draft_read_errors or all_errors
        or glossary_conflicts or answer_problems or requirement_problems
        or contract_check["missing"] or contract_check["invalid_types"]
        or input_incomplete_warnings or not rows
    )
    requested_status = str(extra.get("status", "complete"))
    if prepare.get("status") == "blocked" and not rows:
        status = "blocked"
    elif blocking_issues or requested_status in ("partial", "blocked"):
        status = "blocked" if requested_status == "blocked" and not rows else "partial"
    else:
        status = "complete"
    result["status"] = status
    verification["blocking_issues"] = blocking_issues
    verification["contract_coverage"] = contract_check["coverage"]

    notes = [f"# Bilingual scientific translation — {case_id}", "",
             "This file is generated from actual case input by the translation workflow.", "",
             f"- Status: **{status}**", f"- Required units: {len(required)}",
             f"- Translated required units: {len(required & translated_ids)}",
             f"- Scope: {scope.get('scope_reason', '')}", ""]
    for row in rows:
        pages = ",".join(str(page) for page in row["pages"])
        source_display = row.get("layout_source") if row["kind"] in ("table", "formula") else row["source"]
        notes.extend([f"## {row['pid']} · {row['sid']} · p.{pages} · {row['kind']}", "",
                      "**Source**", "", source_display, "", "**Translation / 译文**", "",
                      row["translation"] or "[未译 / NOT_TRANSLATED]", ""])
        if row["translation_notes"]:
            notes.extend(["**Translation basis / 译法依据**", "", row["translation_notes"], ""])
        if row["quality"]["errors"] or row["quality"]["warnings"]:
            notes.extend(["**Verification / 核验**", "", json.dumps(row["quality"], ensure_ascii=False), ""])
    write_json(output / "result.json", result)
    write_json(output / "glossary.json", {"terms": glossary})
    write_json(output / "verification.json", verification)
    (output / "bilingual.md").write_text("\n".join(notes), encoding="utf-8")
    print(json.dumps({"status": status, "coverage": verification["coverage"],
                      "protected": verification["protected_token_rate"],
                      "glossary": verification["glossary_consistency_rate"],
                      "contract": contract_check["coverage"]}, ensure_ascii=False))
    return result


def run_verify(args: argparse.Namespace) -> dict[str, Any]:
    path = Path(args.result).resolve()
    result = read_json(path)
    errors: list[str] = []
    for field in ("case_id", "status", "translations", "verification", "contract_check", "uncertainty"):
        if field not in result:
            errors.append(f"missing result field: {field}")
    pids = [row.get("pid") for row in result.get("translations", [])]
    if len(pids) != len(set(pids)):
        errors.append("duplicate translation pids")
    verification_path = path.parent / "verification.json"
    if not verification_path.exists():
        errors.append("missing verification.json")
    verification = result.get("verification", {})
    contract = result.get("contract_check", {})
    if result.get("status") != "complete":
        errors.append(f"status is {result.get('status')}, not complete")
    for key in ("missing_pids", "duplicate_pids", "unknown_pids", "failed_pids",
                "answer_problems", "requirement_problems", "input_incomplete_warnings",
                "glossary_conflicts"):
        if verification.get(key):
            errors.append(f"unresolved verification.{key}")
    for key in ("coverage", "protected_token_rate", "glossary_consistency_rate", "answer_quote_rate"):
        if key in verification and verification.get(key) != 1.0:
            errors.append(f"verification.{key} is not 1.0")
    if contract.get("coverage") != 1.0 or contract.get("invalid_types"):
        errors.append("contract coverage/type check failed")
    report = {
        "ok": not errors,
        "case_id": result.get("case_id"), "status": result.get("status"),
        "translations": len(pids), "errors": errors,
        "coverage": result.get("verification", {}).get("coverage"),
        "contract": result.get("contract_check", {}).get("coverage"),
        "protected": result.get("verification", {}).get("protected_token_rate"),
        "glossary": result.get("verification", {}).get("glossary_consistency_rate"),
    }
    print(json.dumps(report, ensure_ascii=False))
    return report


def run_selftest(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.tmp).resolve()
    root.mkdir(parents=True, exist_ok=True)
    text = root / "synthetic.txt"
    text.write_text(
        "1. Introduction\n\nCatalyst X did not improve yield when the temperature was 300 K [1].\n\n"
        "However, Figure 2 shows approximately 15% conversion under the stated conditions.\n",
        encoding="utf-8",
    )
    case = root / "case.json"
    write_json(case, {"case_id": "SYNTHETIC-ONLY", "output_contract": {"required": ["glossary", "bilingual_paragraphs", "quality_report"]}})
    work, output = root / "work", root / "output"
    prepare_args = argparse.Namespace(case=str(case), work=str(work), pdf=None, text_file=str(text), max_pages=200, chunk_chars=12000)
    run_prepare(prepare_args)
    manifest = read_json(work / "manifest.json")
    write_json(work / "glossary.json", {"terms": [{"source": "Catalyst X", "target": "催化剂 X"}]})
    for chunk in manifest["chunks"]:
        translations = []
        for para in manifest["paragraphs"]:
            if para["pid"] not in chunk["pids"]:
                continue
            target = para["source"]
            if "Introduction" in target:
                target = "1. 引言"
            elif "did not improve" in target:
                target = "在 300 K 时，催化剂 X 并未提高产率 [1]。"
            elif "However" in target:
                target = "然而，Figure 2 表明，在规定条件下转化率约为 15%。"
            translations.append({"pid": para["pid"], "translation": target, "translation_notes": "synthetic selftest"})
        write_json(work / chunk["translation_file"], {"chunk_id": chunk["chunk_id"], "translations": translations})
    write_json(work / "extra.json", {"status": "complete", "target_language": "zh-CN"})
    result = run_finalize(argparse.Namespace(work=str(work), output=str(output), draft=None))
    checks = {
        "complete_valid_translation": result["status"] == "complete",
        "contract_aliases": result["contract_check"]["coverage"] == 1.0,
        "two_body_units_plus_heading": len(result["translations"]) == 3,
    }
    # Independent negative control: removing an evidence token must be detected.
    bad = read_json(work / "translations" / "chunk_001.json")
    for item in bad["translations"]:
        if "300 K" in item["translation"]:
            item["translation"] = item["translation"].replace("300 K", "高温")
    write_json(work / "translations" / "chunk_001.json", bad)
    failed = run_finalize(argparse.Namespace(work=str(work), output=str(root / "negative"), draft=None))
    checks["missing_number_detected"] = failed["status"] == "partial"
    report = {"ok": all(checks.values()), "checks": checks}
    print(json.dumps(report, ensure_ascii=False))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--case", default="/input/case.json")
    prepare.add_argument("--work", default="/app/work")
    prepare.add_argument("--pdf")
    prepare.add_argument("--text-file", help="UTF-8 extracted/OCR text; form feed separates pages")
    prepare.add_argument("--max-pages", type=int, default=200)
    prepare.add_argument("--chunk-chars", type=int, default=12000)
    finalize = sub.add_parser("finalize")
    finalize.add_argument("--work", default="/app/work")
    finalize.add_argument("--output", default="/app/output")
    finalize.add_argument("--draft", help="Optional monolithic draft; chunk files are preferred")
    verify = sub.add_parser("verify")
    verify.add_argument("--result", default="/app/output/result.json")
    selftest = sub.add_parser("selftest")
    selftest.add_argument("--tmp", required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            report = run_prepare(args)
            print(json.dumps({"status": report["status"], "paragraphs": report["paragraph_count"],
                              "chunks": report["chunk_count"], "warnings": report["warnings"]}, ensure_ascii=False))
        elif args.command == "finalize":
            run_finalize(args)
        elif args.command == "verify":
            if not run_verify(args)["ok"]:
                return 1
        else:
            if not run_selftest(args)["ok"]:
                return 1
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
