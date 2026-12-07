"""Pronunciation dictionary and splitting long text into chunks for the PC."""

from __future__ import annotations

import re
from typing import Iterable

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\n+")


def apply_dictionary(text: str, entries: Iterable[tuple[str, str]]) -> str:
    """Replace whole words, case-insensitively; longer words first so phrases win over their parts."""
    pairs = sorted(((w.strip(), r) for w, r in entries if w and w.strip()), key=lambda p: len(p[0]), reverse=True)
    if not pairs:
        return text
    table = {w.casefold(): r for w, r in pairs}
    pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(w) for w, _ in pairs) + r")(?!\w)", re.IGNORECASE)
    return pattern.sub(lambda m: table.get(m.group(0).casefold(), m.group(0)), text)


def split_text(text: str, max_chars: int) -> list[str]:
    """Split at sentence ends, then at commas or spaces, so no chunk exceeds max_chars."""
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    sentences = [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]
    pieces: list[str] = []
    for s in sentences:
        while len(s) > max_chars:
            cut = max(s.rfind(", ", 0, max_chars), s.rfind("; ", 0, max_chars))
            if cut < max_chars // 3:
                cut = s.rfind(" ", 0, max_chars)
            if cut <= 0:
                cut = max_chars - 1
            pieces.append(s[: cut + 1].strip())
            s = s[cut + 1 :].strip()
        if s:
            pieces.append(s)
    chunks: list[str] = []
    for p in pieces:
        if chunks and len(chunks[-1]) + 1 + len(p) <= max_chars:
            chunks[-1] = chunks[-1] + " " + p
        else:
            chunks.append(p)
    return chunks


def preview_text(text: str, limit: int = 220) -> str:
    """The first sentence or two, for a quick test listen."""
    text = text.strip()
    if len(text) <= limit:
        return text
    out = ""
    for s in _SENTENCE_END.split(text):
        s = s.strip()
        if not s:
            continue
        if out and len(out) + 1 + len(s) > limit:
            break
        out = (out + " " + s).strip()
        if len(out) >= limit // 2:
            break
    if not out or len(out) > limit:
        cut = text.rfind(" ", 0, limit)
        out = text[: cut if cut > 0 else limit]
    return out
