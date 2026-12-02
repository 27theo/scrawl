"""Normalisation rules for deciding whether two artist/title pairs are the same track."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Letters that Unicode decomposition leaves alone but people type without the accent.
_FOLD = str.maketrans({
    "ł": "l", "Ł": "l", "ø": "o", "Ø": "o", "æ": "ae", "Æ": "ae", "œ": "oe", "Œ": "oe",
    "ß": "ss", "đ": "d", "Đ": "d", "ð": "d", "Ð": "d", "þ": "th", "Þ": "th", "ı": "i",
})

_FEAT = re.compile(r"\s*[(\[]?\s*\b(?:feat|ft|featuring)\b\.?\s+[^)\]]*[)\]]?", re.I)
_BRACKETS = re.compile(r"\s*[(\[][^)\]]*[)\]]")
_DASH_SUFFIX = re.compile(
    r"\s+[-–—]\s+[^-–—]*\b(?:remaster(?:ed)?|version|edit|mix|mono|stereo|live|radio|single|demo|bonus)\b.*$", re.I)
_ARTIST_SPLIT = re.compile(
    r"\s*(?:,|;|/|&|\+|\bx\b|\band\b|\bwith\b|\bvs\.?|\bfeat\.?|\bft\.?|\bfeaturing\b)\s*", re.I)
_TRACK_NO = re.compile(r"^\s*(?:\d{1,2}[-.])?\d{1,3}(?:\s*[-._)]\s*|\s+)")
_TRACKING_PARAMS = {"si", "feature", "from", "pp", "ref", "fbclid", "gclid", "search_item_id",
                    "search_page_id", "search_rank", "search_match_part", "search_sig", "label", "tab"}


def norm(text: str | None) -> str:
    """Lowercase, accent-free, punctuation-free, single-spaced."""
    if not text:
        return ""
    s = str(text).translate(_FOLD)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    s = s.replace("&", " and ")
    s = re.sub(r"[\W_]+", " ", s).strip()
    if s.startswith("the "):
        s = s[4:]
    return s


def strict_title(title: str | None) -> str:
    return norm(_FEAT.sub("", title or ""))


def loose_title(title: str | None) -> str:
    """Also drops bracketed and dashed add-ons like '(Remastered 2011)' or ' - Radio Edit'."""
    t = _FEAT.sub("", title or "")
    t = _DASH_SUFFIX.sub("", t)
    t = _BRACKETS.sub("", t)
    return norm(t) or strict_title(title)


def artist_keys(*artists: str | None) -> set[str]:
    """Whole names plus each individual artist in 'A & B feat. C'."""
    keys = set()
    for artist in artists:
        if not artist:
            continue
        whole = norm(artist)
        if whole:
            keys.add(whole)
        for part in _ARTIST_SPLIT.split(str(artist)):
            n = norm(part)
            if n:
                keys.add(n)
    return keys


def guess_from_path(path: str, roots: list[str]) -> dict:
    """Artist/title/album for untagged files, from 'Artist - Title.ext', 'NN Title.ext',
    'Artist - Album/NN Title.ext' or 'Artist/Album/NN Title.ext'."""
    import os
    parent = os.path.dirname(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = _TRACK_NO.sub("", stem).strip() or stem
    guess: dict = {}
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        guess.update(artist=artist.strip(), title=title.strip())
    else:
        guess["title"] = stem

    root_set = {os.path.normcase(os.path.abspath(r)) for r in roots}
    parent_is_root = os.path.normcase(os.path.abspath(parent)) in root_set
    if not parent_is_root:
        folder = os.path.basename(parent)
        if " - " in folder:
            folder_artist, album = folder.split(" - ", 1)
            guess.setdefault("artist", folder_artist.strip())
            guess["album"] = album.strip()
        else:
            guess["album"] = folder
            grand = os.path.dirname(parent)
            if os.path.normcase(os.path.abspath(grand)) not in root_set and "artist" not in guess:
                guess["artist"] = os.path.basename(grand)
    return guess


def norm_url(url: str | None) -> str:
    if not url:
        return ""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname:
        return ""
    host = p.hostname.lower()
    if host.startswith("www.") or host.startswith("m."):
        host = host.split(".", 1)[1]
    query = urlencode(sorted((k, v) for k, v in parse_qsl(p.query)
                             if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")))
    return urlunsplit(("https", host, p.path.rstrip("/"), query, ""))
