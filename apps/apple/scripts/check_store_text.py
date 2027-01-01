#!/usr/bin/env python3
"""Checks apps/apple/store against App Store Connect's limits, and against what the app is allowed to claim."""
from __future__ import annotations

import plistlib
import re
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
STORE = APP / "store"
# Characters, except keywords, which App Store Connect counts in bytes.
LIMITS = {"name": 30, "subtitle": 30, "promotional_text": 170, "description": 4000, "keywords": 100, "release_notes": 4000}
REVIEW_LIMIT = 4000


def problems(store: Path) -> list[str]:
    found = []
    for language in sorted(path for path in store.iterdir() if path.is_dir() and path.name != "screenshots"):
        for field, limit in LIMITS.items():
            file = language / f"{field}.txt"
            text = file.read_text(encoding="utf-8").strip() if file.is_file() else ""
            size = len(text.encode()) if field == "keywords" else len(text)
            if not 0 < size <= limit:
                found.append(f"{language.name}/{field}.txt has {size} of {limit}" if size else f"{language.name}/{field}.txt is missing or empty")
            if "<" in text or ">" in text:
                found.append(f"{language.name}/{field}.txt still has a placeholder or markup")
            words = [word.strip() for word in text.split(",")]
            if field == "keywords" and text and (len(set(words)) != len(words) or not all(words)):
                found.append(f"{language.name}/keywords.txt repeats a word or has an empty one")
    notes = (store / "review_notes.txt").read_text(encoding="utf-8").strip()
    if not 0 < len(notes) <= REVIEW_LIMIT:
        found.append(f"review_notes.txt has {len(notes)} of {REVIEW_LIMIT}")
    manifest = plistlib.loads((APP / "Gluons" / "PrivacyInfo.xcprivacy").read_bytes())
    declared = {item["NSPrivacyCollectedDataType"].removeprefix("NSPrivacyCollectedDataType") for item in manifest["NSPrivacyCollectedDataTypes"]}
    answered = set(re.findall(r"\| `(\w+)` \|", (store / "privacy_answers.md").read_text(encoding="utf-8")))
    if declared != answered:
        found.append(f"privacy_answers.md and the privacy manifest differ: {', '.join(sorted(declared ^ answered))}")
    return found


if __name__ == "__main__":
    found = problems(Path(sys.argv[1]) if len(sys.argv) > 1 else STORE)
    print("\n".join(found) if found else "Store text fits App Store Connect's limits.")  # noqa: T201 - this is the tool's output
    sys.exit(bool(found))
