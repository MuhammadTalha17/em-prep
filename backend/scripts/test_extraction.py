"""
Golden-file test for the PDF extraction script.

Runs pdf_to_excel.py against scripts/sample_questions.pdf into a temp dir and
diffs the result against scripts/golden_questions.json.

Usage (from backend/):
    venv\\Scripts\\python.exe scripts\\test_extraction.py
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent
PDF = SCRIPT_DIR / "sample_questions.pdf"
GOLDEN = SCRIPT_DIR / "golden_questions.json"
FIELDS = ["question_text", "choices", "correct_answer", "category", "explanation",
          "image_url", "explanation_image_url", "flags"]


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        out_json = Path(tmp) / "questions.json"
        result = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "pdf_to_excel.py"),
             str(PDF), str(out_json), tmp],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print("FAIL: script exited", result.returncode)
            print(result.stderr)
            return 1

        actual = json.loads(out_json.read_text(encoding="utf-8"))
        report = json.loads((Path(tmp) / "extraction_report.json").read_text(encoding="utf-8"))

    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))

    failures = []

    if len(actual) != len(golden):
        failures.append(f"count: golden={len(golden)} actual={len(actual)}")

    for i, (g, a) in enumerate(zip(golden, actual)):
        for field in FIELDS:
            if g.get(field) != a.get(field):
                failures.append(f"Q{i}.{field}:\n  golden={g.get(field)!r}\n  actual={a.get(field)!r}")

    if report["unknown_pages"]:
        # Page 26 (final blank/back page) is known-unknown in the golden sample
        known_unknown = [26]
        unexpected = [p for p in report["unknown_pages"] if p not in known_unknown]
        if unexpected:
            failures.append(f"unexpected unknown pages: {unexpected}")

    if failures:
        print(f"FAIL ({len(failures)} diffs)")
        for f in failures[:20]:
            print(" -", f)
        return 1

    print(f"OK: {len(actual)} questions match golden, no unexpected unknowns")
    return 0


if __name__ == "__main__":
    sys.exit(main())
