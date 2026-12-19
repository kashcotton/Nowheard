from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Iterable, Optional

ACCEPT = 0.80
FALLBACK = 0.66

VERSION_PATTERNS: dict[str, str] = {
    "live": r"\blive\b|\bin concert\b|\bunplugged\b|\blive at\b|\bsession\b",
    "remix": r"\bremix(?:ed)?\b|\brework\b|\bvip\b|\bbootleg\b|\bflip\b|\bdub\b|\bclub mix\b",
    "acoustic": r"\bacoustic\b|\bstripped\b",
    "instrumental": r"\binstrumental\b|\boff vocal\b|\binst\b",
    "karaoke": r"\bkaraoke\b|\boriginally performed\b|\bin the style of\b|\bbacking track\b|\bmade famous\b",
    "cover": r"\bcover\b|\btribute\b",
    "demo": r"\bdemo\b",
    "altered": r"\bsped up\b|\bspeed up\b|\bnightcore\b|\bslowed\b|\breverb\b|\bchopped\b|\b8d\b",
    "extended": r"\bextended\b",
    "orchestral": r"\borchestral\b|\bsymphonic\b|\borchestra version\b",
    "rerecorded": r"\bre-?record(?:ed|ing)\b",
    "edit": r"\bradio edit\b|\bsingle edit\b|\bshort version\b",
}
VERSION_RE = {k: re.compile(v, re.IGNORECASE) for k, v in VERSION_PATTERNS.items()}
HARD_TAGS = {"karaoke", "cover", "altered", "instrumental"}
SOFT_TAGS = {"edit", "extended", "rerecorded"}

NEUTRAL_SEGMENT = re.compile(
    r"remaster|deluxe|bonus|explicit|clean|album version|single version|original mix|original version|"
    r"mono|stereo|anniversary|expanded|edition|from |soundtrack|\bost\b|feat|\bft\b|featuring|with |prod",
    re.IGNORECASE,
)
FEAT_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)
BRACKET_RE = re.compile(r"\s*[\(\[\{]([^\)\]\}]*)[\)\]\}]")
DASH_SUFFIX_RE = re.compile(r"\s+[-–—]\s+(.+)$")
JUNK_ARTIST_RE = re.compile(
    r"karaoke|tribute|lullaby|8[\s-]?bit|string quartet|piano tribute|cover band|sound[- ]?alike|"
    r"originally performed|the hit crew|vitamin string|rockabye|kidz bop|twinkle twinkle|party hits",
    re.IGNORECASE,
)
ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|&|;|/|\+|\bx\b|\band\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b|\bvs\.?)\s*", re.IGNORECASE)


def fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = unicodedata.normalize("NFKC", text).casefold()
    text = text.replace("&", " and ").replace("’", "'").replace("'", "")
    text = re.sub(r"[^\w\s]", " ", text)
    text = text.replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def version_tags(title: str) -> set[str]:
    raw = title or ""
    return {name for name, rx in VERSION_RE.items() if rx.search(raw)}


def core_title(title: str) -> str:
    raw = (title or "").strip()
    raw = FEAT_RE.sub("", raw)
    for _ in range(3):
        stripped = BRACKET_RE.sub("", raw).strip()
        if not stripped:
            break
        raw = stripped
    m = DASH_SUFFIX_RE.search(raw)
    if m and (NEUTRAL_SEGMENT.search(m.group(1)) or version_tags(m.group(1)) or re.search(r"\b(19|20)\d\d\b", m.group(1))):
        raw = raw[: m.start()]
    raw = FEAT_RE.sub("", raw)
    folded = fold(raw)
    return folded or fold(title)


def split_artists(artist: str) -> list[str]:
    raw = (artist or "").strip()
    if not raw:
        return []
    out: list[str] = []
    full = _artist_key(raw)
    if full:
        out.append(full)
    for part in ARTIST_SPLIT_RE.split(raw):
        key = _artist_key(part)
        if key and key not in out:
            out.append(key)
    return out


def _artist_key(name: str) -> str:
    key = fold(name)
    if key.startswith("the "):
        key = key[4:]
    return key


def primary_artist(artist: str) -> str:
    parts = [p for p in ARTIST_SPLIT_RE.split(artist or "") if p.strip()]
    return (parts[0] if parts else (artist or "")).replace('"', "").strip()


def _similar(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ratio = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    jac = len(ta & tb) / len(ta | tb) if ta and tb else 0.0
    contain = 0.0
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if short and re.search(r"(?:^|\s)" + re.escape(short) + r"(?:\s|$)", long_):
        contain = 0.5 + 0.45 * (len(short) / max(1, len(long_)))
    return max(ratio, jac, contain)


def title_similarity(target: str, candidate: str) -> float:
    return _similar(core_title(target), core_title(candidate))


def artist_similarity(target: str, candidates: Iterable[str]) -> float:
    targets = split_artists(target)
    cands: list[str] = []
    for c in candidates:
        for key in split_artists(c):
            if key not in cands:
                cands.append(key)
    if not targets or not cands:
        return 0.0
    best = 0.0
    primary = targets[1] if len(targets) > 1 else targets[0]
    for t in targets:
        for c in cands:
            s = _similar(t, c)
            if t in (targets[0], primary) and s >= 0.92:
                return 1.0
            best = max(best, s * (1.0 if t in (targets[0], primary) else 0.9))
    return best


def candidate_artists(candidate: dict[str, Any]) -> list[str]:
    out = []
    for a in candidate.get("artists") or []:
        name = a.get("name", "") if isinstance(a, dict) else str(a)
        if name:
            out.append(name)
    return out


def candidate_duration(candidate: dict[str, Any]) -> int:
    if candidate.get("duration_ms"):
        return int(candidate["duration_ms"]) // 1000
    return int(candidate.get("duration") or 0)


def candidate_album(candidate: dict[str, Any]) -> str:
    album = candidate.get("album")
    if isinstance(album, dict):
        return album.get("name", "") or ""
    return album or ""


def candidate_isrc(candidate: dict[str, Any]) -> str:
    ext = candidate.get("external_ids") or {}
    return str(ext.get("isrc") or candidate.get("isrc") or "").strip().upper()


def score(
    title: str,
    artist: str,
    candidate: dict[str, Any],
    duration: int = 0,
    album: str = "",
    isrc: str = "",
    clamp: bool = True,
) -> float:
    cand_title = candidate.get("name") or candidate.get("title") or ""
    cand_artists = candidate_artists(candidate)
    if not cand_title:
        return 0.0
    want_isrc = (isrc or "").strip().upper()
    isrc_hit = bool(want_isrc and candidate_isrc(candidate) == want_isrc)

    t_sim = title_similarity(title, cand_title)
    a_sim = artist_similarity(artist, cand_artists) if cand_artists else 0.55
    total = t_sim * 0.56 + a_sim * 0.44

    cand_dur = candidate_duration(candidate)
    if duration and cand_dur:
        diff = abs(int(duration) - cand_dur)
        if diff <= 2:
            total += 0.08
        elif diff <= 6:
            total += 0.05
        elif diff <= 12:
            total += 0.0
        elif diff <= 30:
            total -= 0.08
        else:
            total -= 0.22

    cand_album = candidate_album(candidate)
    if album and cand_album and core_title(album) == core_title(cand_album):
        total += 0.04
    album_obj = candidate.get("album")
    if isinstance(album_obj, dict) and album_obj.get("album_type") == "compilation":
        total -= 0.02

    want_tags = version_tags(title)
    have_tags = version_tags(cand_title) | (version_tags(cand_album) & {"live", "karaoke", "cover"})
    for tag in have_tags - want_tags:
        total -= 0.5 if tag in HARD_TAGS else 0.12 if tag in SOFT_TAGS else 0.4
    for tag in want_tags - have_tags:
        total -= 0.1 if tag in SOFT_TAGS else 0.25

    if any(JUNK_ARTIST_RE.search(a) for a in cand_artists) and not JUNK_ARTIST_RE.search(artist or ""):
        total -= 0.45

    if t_sim < 0.75 or (cand_artists and a_sim < 0.6):
        if not (duration and cand_dur and abs(int(duration) - cand_dur) <= 2 and t_sim >= 0.9):
            total = min(total, FALLBACK - 0.01)

    if isrc_hit:
        total = max(total, 1.0) + 0.3
    if not clamp:
        return max(0.0, total)
    return max(0.0, min(1.0, total))


def best_candidate(
    title: str,
    artist: str,
    candidates: Iterable[dict[str, Any]],
    duration: int = 0,
    album: str = "",
    isrc: str = "",
) -> tuple[Optional[dict[str, Any]], float]:
    best: Optional[dict[str, Any]] = None
    best_score = 0.0
    for cand in candidates:
        if not cand or not cand.get("id"):
            continue
        s = score(title, artist, cand, duration=duration, album=album, isrc=isrc, clamp=False)
        s += float(cand.get("_trust", 0.0))
        if s > best_score:
            best, best_score = cand, s
    return best, min(1.0, best_score)


def search_queries(title: str, artist: str) -> list[str]:
    core = _query_title(title, keep_versions=False)
    with_version = _query_title(title, keep_versions=True)
    primary = primary_artist(artist)
    queries = [f'track:"{core}" artist:"{primary}"', f"{core} {primary}"]
    if with_version != core:
        queries.insert(1, f"{with_version} {primary}")
    ascii_core = unicodedata.normalize("NFKD", core).encode("ascii", "ignore").decode("ascii").strip()
    if ascii_core and ascii_core != core:
        queries.append(f"{ascii_core} {primary}")
    seen: list[str] = []
    for q in queries:
        q = q.strip()
        if q and q not in seen:
            seen.append(q)
    return seen[:4]


def _query_title(title: str, keep_versions: bool) -> str:
    raw = FEAT_RE.sub("", (title or "").strip())
    tags: list[str] = []

    def keep(m: re.Match) -> str:
        inner = m.group(1)
        if keep_versions and version_tags(inner) and not NEUTRAL_SEGMENT.search(inner):
            tags.append(inner.strip())
        return ""

    raw = BRACKET_RE.sub(keep, raw).strip() or raw
    m = DASH_SUFFIX_RE.search(raw)
    if m and (NEUTRAL_SEGMENT.search(m.group(1)) or version_tags(m.group(1)) or re.search(r"\b(19|20)\d\d\b", m.group(1))):
        if keep_versions and version_tags(m.group(1)) and not NEUTRAL_SEGMENT.search(m.group(1)):
            tags.append(m.group(1).strip())
        raw = raw[: m.start()]
    raw = FEAT_RE.sub("", raw).replace('"', "").strip()
    return (raw + (" " + " ".join(tags) if tags else "")).strip() or (title or "").strip()
