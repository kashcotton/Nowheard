from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

KEY_VERSION = 2

_FEAT = r"(?:feat\.?|ft\.?|featuring)"
_NEUTRAL = (
    r"(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?"
    r"|(?:super\s+)?deluxe(?:\s+(?:edition|version))?"
    r"|bonus\s+track(?:\s+version)?"
    r"|(?:original\s+)?album\s+version"
    r"|explicit(?:\s+version)?"
)
_RE_FEAT_GROUP = re.compile(rf"\s*[\(\[]\s*{_FEAT}\s[^\)\]]*[\)\]]", re.IGNORECASE)
_RE_FEAT_TAIL = re.compile(rf"\s{_FEAT}\s.*$", re.IGNORECASE)
_RE_NEUTRAL_GROUP = re.compile(rf"\s*[\(\[]\s*(?:{_NEUTRAL})\s*[\)\]]", re.IGNORECASE)
_RE_NEUTRAL_DASH = re.compile(rf"\s+[-–—]\s+(?:{_NEUTRAL})\s*$", re.IGNORECASE)
_RE_SPACES = re.compile(r"\s+")
_APOSTROPHES = {ord(c): None for c in "'’‘ʼ`´"}
_ACCENT_SCRIPTS = ("LATIN", "GREEK")


def _fold(value: str) -> str:
    text = (value or "").translate(_APOSTROPHES)
    if not text.isascii():
        out: list[str] = []
        strip_marks = False
        for ch in unicodedata.normalize("NFKD", text):
            if unicodedata.category(ch) == "Mn":
                if not strip_marks:
                    out.append(ch)
                continue
            strip_marks = unicodedata.name(ch, "").startswith(_ACCENT_SCRIPTS)
            out.append(ch)
        text = unicodedata.normalize("NFKC", "".join(out))
    text = text.casefold().translate(_APOSTROPHES).replace("&", " and ")
    kept = "".join(ch if ch.isalnum() or unicodedata.category(ch)[0] == "M" else " " for ch in text)
    return _RE_SPACES.sub(" ", kept).strip()


def _symbols(value: str) -> str:
    text = _RE_SPACES.sub(" ", unicodedata.normalize("NFKC", value or "")).strip()
    return "~" + "-".join(f"{ord(ch):x}" for ch in text[:120]) if text else ""


def _clean(value: str) -> str:
    raw = value or ""
    text = _RE_FEAT_GROUP.sub("", raw)
    text = _RE_NEUTRAL_GROUP.sub("", text)
    text = _RE_FEAT_TAIL.sub("", text)
    text = _RE_NEUTRAL_DASH.sub("", text)
    return _fold(text) or _fold(raw) or _symbols(raw)


@lru_cache(maxsize=4096)
def song_key(artist: str, track: str) -> str:
    return f"{_clean(artist)}::{_clean(track)}"
