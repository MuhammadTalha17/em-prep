"""
PDF Question Bank Extractor (tolerant edition)

Extracts questions, options, images, and explanations from admin-created PDFs
that follow the expected pattern (question page -> image page(s) -> answer page
-> explanation page(s)) but may contain mistakes.

Design: best-effort extraction + per-question flags + extraction report.
Nothing fails silently: any deviation is flagged for admin review.

Usage:
    python pdf_to_excel.py <pdf_path> [output_json_path] [output_dir]

Output:
    <output_json_path>       questions JSON (with per-question "flags")
    <output_dir>/extraction_report.json   parse report (page types, skipped pages, counts)
    <output_dir>/extracted_images/        extracted images (real format preserved)
"""

import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pdfplumber
import pymupdf

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

OPTION_RE = re.compile(r"^([A-Ea-e])[\.\)]\s*(.*)$")
ANSWER_LETTER_RE = re.compile(r"^([A-Ea-e])[\.\)]\s*")
CATEGORY_KEY_RE = re.compile(r"^(?:[A-Z][a-z]|[A-Z]{2})$")

CATEGORY_MAP = {
    "ca": "Cardiology",
    "ma": "MajorTrauma",
    "mi": "MinorTrauma",
    "pe": "Pediatrics",
    "to": "Toxicology",
    "re": "Resuscitation",
    "ey": "Eye",
    "et": "ENT",
    "og": "ObstetricAndGynaecology",
    "ps": "PainAndSedation",
    "ne": "Nephrology",
    "nu": "Neurology",
    "ga": "Gastroenterology",
    "ee": "EnvironmentalEmergencies",
    "el": "ElderlyCare",
    "de": "Dermatology",
    "al": "Allergy",
    "on": "OncologicalEmergencies",
    "mu": "Musculoskeletal",
    "rr": "Respiratory",
    "su": "SurgicalEmergencies",
    "ur": "Urology",
    "va": "Vascular",
    "en": "Endocrinology",
    "ha": "Haematology",
    "in": "InfectiousDiseases",
    "pr": "ProceduralSkills",
    "cc": "ComplexOrChallengingSituations",
}

# Similarity threshold for fuzzy matching (0..1)
FUZZY_THRESHOLD = 0.7
CATEGORY_FUZZY_THRESHOLD = 0.8


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def normalize(text: str) -> str:
    """Lowercase and collapse whitespace for fuzzy comparison."""
    return re.sub(r"\s+", " ", text.strip().lower())


def fuzzy_ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize(a), normalize(b)).ratio()


# ---------------------------------------------------------------------------
# Page-level extraction
# ---------------------------------------------------------------------------

def extract_pages(pdf_path: str) -> List[pdfplumber.page.Page]:
    """Extract all pages from pdf."""
    try:
        pdf = pdfplumber.open(pdf_path)
        pages = pdf.pages
        print(f"Loaded PDF: {len(pages)} pages found")
        return pages
    except Exception as e:
        print(f"Error loading PDF: {e}")
        return []


def extract_question(page_text: str) -> str:
    """
    Extract question text: lines before the first option.
    Continuation lines of the question (including wrapped text) are joined.
    """
    lines = page_text.strip().split("\n")
    question_lines = []

    for line in lines:
        line = line.strip()
        if OPTION_RE.match(line):
            break
        if line and len(line) > 3:
            question_lines.append(line)

    return " ".join(question_lines).strip()


def extract_options(page_text: str) -> Dict[str, str]:
    """
    Extract multiple choice options from page.
    Handles formats: A., a., A), a)

    Continuation-line merging: lines following an option that are not
    themselves options are appended to the current option (wrapped text).
    """
    options: Dict[str, str] = {}
    current_letter: Optional[str] = None

    for raw_line in page_text.strip().split("\n"):
        line = raw_line.strip()
        match = OPTION_RE.match(line)
        if match:
            letter = match.group(1).upper()
            text = match.group(2).strip()
            # Repeated option blocks (question page shows options twice):
            # first occurrence wins if already populated with content.
            if letter in options and options[letter]:
                continue
            options[letter] = text
            current_letter = letter
        elif current_letter and line:
            # Continuation of the previous option (skip category-key-like
            # lines and page furniture such as bare page numbers).
            if CATEGORY_KEY_RE.match(line) or line.isdigit():
                continue
            options[current_letter] = f"{options[current_letter]} {line}".strip()

    return {k: v for k, v in options.items() if v}


def extract_category_key(page_text: str) -> str:
    """
    Extract 2-letter category key from the bottom of a page.
    Returns key like "Ca", "Ma", "RE", etc., or "".
    """
    lines = page_text.strip().split("\n")
    for line in reversed(lines):
        line = line.strip()
        if CATEGORY_KEY_RE.match(line):
            return line
    return ""


def map_category(key: str) -> Tuple[str, Optional[str]]:
    """
    Map category key to full category name.
    Exact match first, then fuzzy match against known keys.
    Returns (category_name, flag) — flag is set when mapping failed.
    """
    if not key:
        return "", "missing_category_key"

    lowered = key.lower()
    if lowered in CATEGORY_MAP:
        return CATEGORY_MAP[lowered], None

    # Fuzzy match against known keys (handles typos like "Cardo", "CA ")
    best_key, best_ratio = None, 0.0
    for known in CATEGORY_MAP:
        ratio = SequenceMatcher(None, lowered, known).ratio()
        if ratio > best_ratio:
            best_key, best_ratio = known, ratio

    if best_ratio >= CATEGORY_FUZZY_THRESHOLD:
        return CATEGORY_MAP[best_key], None

    # Try fuzzy match against full category names too (e.g. "Cardioology")
    best_name_ratio = 0.0
    for known_key, name in CATEGORY_MAP.items():
        ratio = fuzzy_ratio(key, name)
        if ratio > best_name_ratio:
            best_name_ratio = ratio
            best_fallback = name
    if best_name_ratio >= CATEGORY_FUZZY_THRESHOLD:
        return best_fallback, None

    return "", f"unmapped_category:{key}"


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def extract_and_save_images(
    pdf_path: str, page_num: int, output_dir: Path
) -> List[str]:
    """
    Extract ALL images from a PDF page using PyMuPDF, preserving real format.
    Returns list of relative paths (relative to output_dir's parent so the
    backend can resolve them), or [] when none extracted.
    """
    images_dir = output_dir / "extracted_images"
    images_dir.mkdir(parents=True, exist_ok=True)

    saved: List[str] = []
    doc = None
    try:
        doc = pymupdf.open(pdf_path)
        page = doc[page_num]
        for index, image_info in enumerate(page.get_images()):
            xref = image_info[0]
            base_image = doc.extract_image(xref)
            ext = base_image.get("ext", "png")
            img_path = images_dir / f"page_{page_num}_img_{index}.{ext}"
            img_path.write_bytes(base_image["image"])
            saved.append(f"extracted_images/{img_path.name}")
    except Exception as e:
        print(f"Warning: Could not extract images from page {page_num}: {e}")
    finally:
        if doc is not None:
            doc.close()

    return saved


# ---------------------------------------------------------------------------
# Page classification and grouping
# ---------------------------------------------------------------------------

def detect_page_type(page) -> str:
    """
    Detect page type: 'question' | 'image' | 'answer' | 'explanation' | 'unknown'
    """
    text = page.extract_text() or ""
    text_length = len(text.strip())
    lines = text.strip().split("\n")
    first_line = lines[0].strip() if lines else ""

    option_matches = re.findall(r"^[A-Ea-e][\.\)]", text, re.MULTILINE)
    option_count = len(option_matches)

    is_single_answer = ANSWER_LETTER_RE.match(first_line) and option_count == 1

    has_category_key = any(
        CATEGORY_KEY_RE.match(l.strip()) for l in lines[-3:]
    )

    has_images = len(page.images) > 0

    if is_single_answer:
        return "answer"
    elif option_count >= 4 and (has_category_key or text_length > 100):
        return "question"
    elif has_images and text_length < 50:
        return "image"
    elif text_length > 50:
        return "explanation"
    else:
        return "unknown"


def group_question_pages(pages) -> Tuple[List[Dict], List[Dict]]:
    """
    Group pages into complete questions, tolerating deviations:
      question_page -> *image_pages -> ?continuation_pages -> ?answer_page -> *explanation_pages
    A missing answer or explanation page still forms a valid group.

    Returns (groups, page_types) where page_types is a classification log.
    """
    groups: List[Dict] = []
    page_types: List[Dict] = []
    logged: set = set()

    def log_page(index: int, page_type: str, question: Optional[int] = None) -> None:
        if index in logged:
            return
        logged.add(index)
        entry = {"page": index, "type": page_type}
        if question is not None:
            entry["question"] = question
        page_types.append(entry)

    i = 0

    while i < len(pages):
        page_type = detect_page_type(pages[i])
        log_page(i, page_type)

        # Skip intro/cover pages (mostly-image pages near the start)
        if page_type == "image" and i < 3:
            i += 1
            continue

        if page_type != "question":
            i += 1
            continue

        group: Dict = {
            "question_page": i,
            "continuation_pages": [],
            "image_pages": [],
            "answer_page": None,
            "explanation_pages": [],
        }
        i += 1

        while i < len(pages):
            next_type = detect_page_type(pages[i])
            log_page(i, next_type, len(groups))

            if next_type == "image" and group["answer_page"] is None:
                group["image_pages"].append(i)
                i += 1
            elif next_type == "question":
                # A second question page before an answer: admin forgot the
                # answer page; this is the next question instead.
                break
            elif next_type == "explanation" and group["answer_page"] is None:
                # Text without options before the answer page: continuation
                # of the question text (e.g. missed page break).
                group["continuation_pages"].append(i)
                i += 1
            elif next_type == "answer" and group["answer_page"] is None:
                group["answer_page"] = i
                i += 1
            elif next_type in ("explanation", "image") and group["answer_page"] is not None:
                group["explanation_pages"].append(i)
                i += 1
            else:
                break

        groups.append(group)

    return groups, page_types


# ---------------------------------------------------------------------------
# Complete question extraction
# ---------------------------------------------------------------------------

def extract_answer_letter(
    answer_page_text: str, options: Dict[str, str]
) -> Tuple[str, List[str]]:
    """
    Extract the correct answer LETTER from an answer page.

    Chain:
      1. Leading letter (e.g. "C. Emergency thoracotomy")
      2. Fuzzy match of the answer text against option texts
      3. Empty + flagged

    Returns (letter, flags).
    """
    flags: List[str] = []
    lines = answer_page_text.strip().split("\n")
    first_line = lines[0].strip() if lines else ""

    match = ANSWER_LETTER_RE.match(first_line)
    if match:
        return match.group(1).upper(), flags

    # Collect answer text (stop at a category key line)
    answer_text = []
    for line in lines:
        line = line.strip()
        if CATEGORY_KEY_RE.match(line):
            break
        if line and len(line) > 2:
            answer_text.append(line)
    answer = " ".join(answer_text).strip()

    if not answer:
        flags.append("missing_answer")
        return "", flags

    # Fuzzy match against option texts (both directions, best wins)
    best_letter, best_ratio = "", 0.0
    for letter, option_text in options.items():
        ratio = max(
            fuzzy_ratio(option_text, answer), 1.0 if normalize(option_text) in normalize(answer) else 0.0
        )
        if ratio > best_ratio:
            best_letter, best_ratio = letter, ratio

    if best_ratio >= FUZZY_THRESHOLD:
        return best_letter, flags

    flags.append("low_confidence_answer")
    return "", flags


def extract_complete_question(
    pdf_path: str, pages, group: Dict, output_dir: Path
) -> Dict:
    """Extract all data for one question group, with flags."""
    flags: List[str] = []

    question_data: Dict = {
        "question_text": "",
        "choices": {},
        "correct_answer": "",
        "category": "",
        "explanation": "",
        "image_url": None,
        "explanation_image_url": None,
        "flags": flags,
    }

    # --- Question text (question page + continuation pages) ---
    page_text = pages[group["question_page"]].extract_text() or ""
    question_text = extract_question(page_text)
    for cont_page in group["continuation_pages"]:
        cont_text = pages[cont_page].extract_text() or ""
        question_text = f"{question_text} {cont_text.strip()}".strip()
    question_data["question_text"] = question_text
    if not question_text:
        flags.append("missing_text")

    # --- Options ---
    options = extract_options(page_text)
    question_data["choices"] = options
    if not options:
        flags.append("no_options_found")

    # --- Category (from question page bottom key) ---
    category_key = extract_category_key(page_text)
    category_name, category_flag = map_category(category_key)
    question_data["category"] = category_name
    if category_flag:
        flags.append(category_flag)

    # --- Correct answer ---
    if group["answer_page"] is not None:
        answer_text = pages[group["answer_page"]].extract_text() or ""
        letter, answer_flags = extract_answer_letter(answer_text, options)
        question_data["correct_answer"] = letter
        flags.extend(answer_flags)
    else:
        flags.append("missing_answer_page")

    # --- Explanation (raw text of explanation pages) ---
    explanation_parts = []
    for exp_page in group["explanation_pages"]:
        exp_text = (pages[exp_page].extract_text() or "").strip()
        if exp_text:
            explanation_parts.append(exp_text)
    question_data["explanation"] = " ".join(explanation_parts).strip()

    # --- Images ---
    if group["image_pages"]:
        image_paths: List[str] = []
        for img_page in group["image_pages"]:
            image_paths.extend(extract_and_save_images(pdf_path, img_page, output_dir))
        if image_paths:
            question_data["image_url"] = image_paths[0]
            if len(image_paths) > 1:
                # Preserve additional images for the backend to upload
                question_data["extra_image_urls"] = image_paths[1:]
        else:
            flags.append("question_image_failed")

    if group["explanation_pages"]:
        exp_images: List[str] = []
        for exp_page in group["explanation_pages"]:
            if len(pages[exp_page].images) > 0:
                exp_images.extend(
                    extract_and_save_images(pdf_path, exp_page, output_dir)
                )
        if exp_images:
            question_data["explanation_image_url"] = exp_images[0]

    return question_data


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def generate_json(questions_data: List[Dict], output_file: str) -> None:
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(questions_data, f, indent=2, ensure_ascii=False)
    print(f"JSON file saved: {output_file}")
    print(f"Total questions: {len(questions_data)}")


def generate_report(
    page_types: List[Dict],
    questions_data: List[Dict],
    total_pages: int,
    output_file: str,
) -> None:
    """Write extraction_report.json for the backend / admin review UI."""
    flagged = [i for i, q in enumerate(questions_data) if q.get("flags")]
    all_flags = sorted({f.split(":")[0] for q in questions_data for f in q.get("flags", [])})
    classified = {pt["type"] for pt in page_types}

    report = {
        "total_pages": total_pages,
        "pages_classified": len(page_types),
        "page_types": page_types,
        "unknown_pages": [pt["page"] for pt in page_types if pt["type"] == "unknown"],
        "questions_extracted": len(questions_data),
        "questions_flagged": len(flagged),
        "flagged_indices": flagged,
        "flag_types_present": all_flags,
        "seen_types": sorted(classified),
    }
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f"Report saved: {output_file}")
    if flagged:
        print(f"Flagged questions: {flagged} ({all_flags})")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: pdf_to_excel.py <pdf_path> [output_json_path] [output_dir]")
        sys.exit(1)

    pdf_path = sys.argv[1]
    output_path = sys.argv[2] if len(sys.argv) > 2 else "questions_output.json"
    # Per-upload working dir: images + report live here (default: next to output json)
    output_dir = Path(sys.argv[3]) if len(sys.argv) > 3 else Path(output_path).parent
    output_dir.mkdir(parents=True, exist_ok=True)

    sys.stdout.reconfigure(encoding="utf-8")

    pages = extract_pages(pdf_path)
    if not pages:
        print("Error: no pages extracted from PDF")
        sys.exit(1)

    groups, page_types = group_question_pages(pages)

    all_questions = []
    for group in groups:
        q = extract_complete_question(pdf_path, pages, group, output_dir)
        all_questions.append(q)

    print(f"Extracted {len(all_questions)} questions")

    generate_json(all_questions, output_path)
    generate_report(page_types, all_questions, len(pages), str(output_dir / "extraction_report.json"))


if __name__ == "__main__":
    main()
