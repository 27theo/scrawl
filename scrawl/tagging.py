"""Cover art processing (square crop, fixed size) and ID3 tag fixes via mutagen."""

from __future__ import annotations

import io
import logging
import re
import urllib.request

from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TPE2, TRCK, TXXX, ID3NoHeaderError
from PIL import Image, ImageOps

log = logging.getLogger("scrawl")

URL_TAG = "scrawl_url"  # also read by library.py

MAX_ART_BYTES = 25 * 1024 * 1024

# hint key -> ID3 frame
FRAMES = {
    "title": TIT2,
    "artist": TPE1,
    "album": TALB,
    "albumArtist": TPE2,
    "trackNumber": TRCK,
    "year": TDRC,
}


def fetch_art(url: str) -> bytes | None:
    if not url.lower().startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 scrawl"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read(MAX_ART_BYTES + 1)
        if len(data) > MAX_ART_BYTES:
            log.warning("Art at %s too large, ignoring", url)
            return None
        return data
    except Exception as e:
        log.warning("Could not fetch art %s: %s", url, e)
        return None


def square_jpeg(data: bytes, size: int, quality: int) -> bytes:
    """Centre-crop to square, resize to size x size, encode as baseline JPEG."""
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        im = ImageOps.fit(im, (size, size), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality, optimize=True)
        return out.getvalue()


def apply(path: str, hints: dict, override: bool, art_jpeg: bytes | None, source_url: str | None = None) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()

    for key, frame in FRAMES.items():
        value = hints.get(key)
        if value is None or str(value).strip() == "":
            continue
        fid = frame.__name__
        if override or not str(tags.get(fid, "")).strip():
            tags.setall(fid, [frame(encoding=3, text=str(value).strip())])

    # yt-dlp writes dates as YYYYMMDD, which most players misread; ID3 wants YYYY-MM-DD.
    date = str(tags.get("TDRC", "")).strip()
    if re.fullmatch(r"\d{8}", date):
        tags.setall("TDRC", [TDRC(encoding=3, text=f"{date[:4]}-{date[4:6]}-{date[6:]}")])

    if source_url:
        # Lets the library recognise this file by the page it came from, whatever its tags say later.
        tags.delall("TXXX:" + URL_TAG)
        tags.add(TXXX(encoding=3, desc=URL_TAG, text=source_url))

    if art_jpeg:
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=art_jpeg))

    # ID3v2.3 is what Windows Explorer and most car/phone players read reliably.
    tags.save(path, v2_version=3)
