"""Shared helpers for the Silence! Radio metadata / lyric tooling.

Naming rules (confirmed 2026-12-29):
  * Title / filename stem : 【Silence! Radio】 #NNN   (3-digit zero padded episode no.)
  * Audio file            : 【Silence! Radio】 #NNN.m4a
  * LRC sidecar           : 【Silence! Radio】 #NNN.lrc
  * Artist                : MagnivincentW
  * Album                 : Silence! Radio          (regular episodes)
                            Silence! Radio 特辑      (special episodes)
  * Grouping              : special name, e.g. 五一特辑 (special episodes only)
  * Track number          : episode number as integer
  * date / description / cover stay empty until the user fills them in manifest.csv
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "manifest.csv"
MODELS_DIR = ROOT / "models"
WORK_DIR = ROOT / "work"

SHOW = "Silence! Radio"
ARTIST = "MagnivincentW"
ALBUM_MAIN = "Silence! Radio"
ALBUM_SPECIAL = "Silence! Radio 特辑"

MANIFEST_FIELDS = [
    "episode",      # int as text, e.g. 36
    "title",        # 【Silence! Radio】 #036
    "orig_filename",  # legacy download name, kept for traceability / resume
    "filename",     # final name after rename (= title + .m4a)
    "album",
    "grouping",
    "artist",
    "track",
    "date",         # hand-maintained, empty for now
    "description",  # hand-maintained, empty for now
    "cover",        # hand-maintained, relative path to image, empty for now
]
# Columns the user edits by hand; preserved when manifest.csv is rebuilt.
MANUAL_FIELDS = ["date", "description", "cover"]

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}

# Legacy download names
_RE_LEGACY_6861 = re.compile(
    r"^【6861 Radio】金融DJ电台第?(?P<ep>[零〇一二两三四五六七八九十百]+)期"
    r"(?:\s*(?P<special>[^\-]+?特辑))?\s*-\s*audio\.m4a$"
)
_RE_LEGACY_SILENCE = re.compile(
    r"^【Silence! Radio】\s*#(?P<ep>\d+)"
    r"(?:\s*(?P<special>[^\-]+?特辑))?\s*-\s*audio\.m4a$"
)
# Final names
_RE_NEW = re.compile(r"^【Silence! Radio】\s*#(?P<ep>\d{1,3})\.m4a$")


def cn_to_int(text: str) -> int:
    """Convert a Chinese numeral (三十六, 六十八, 一百零二 ...) to int."""
    text = text.strip()
    if text.isdigit():
        return int(text)
    total, current = 0, 0
    for ch in text:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
        else:
            raise ValueError(f"not a Chinese numeral: {text!r}")
    return total + current


def title_for(episode: int) -> str:
    return f"【{SHOW}】 #{episode:03d}"


def filename_for(episode: int) -> str:
    return title_for(episode) + ".m4a"


def lrc_name_for(episode: int) -> str:
    return title_for(episode) + ".lrc"


def parse_audio_filename(name: str) -> dict | None:
    """Return {kind, episode, special} for a recognised audio filename, else None."""
    for kind, pattern in (
        ("legacy_6861", _RE_LEGACY_6861),
        ("legacy_silence", _RE_LEGACY_SILENCE),
        ("new", _RE_NEW),
    ):
        m = pattern.match(name)
        if m:
            raw = m.group("ep")
            episode = int(raw) if raw.isdigit() else cn_to_int(raw)
            special = (m.groupdict().get("special") or "").strip()
            return {"kind": kind, "episode": episode, "special": special}
    return None


def load_manifest(path: Path = MANIFEST_PATH) -> list[dict]:
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = []
        for raw in reader:
            row = {k: (raw.get(k) or "").strip() for k in MANIFEST_FIELDS}
            if row["episode"]:
                rows.append(row)
    rows.sort(key=lambda r: int(r["episode"]))
    return rows


def save_manifest(rows: list[dict], path: Path = MANIFEST_PATH) -> None:
    rows = sorted(rows, key=lambda r: int(r["episode"]))
    # utf-8-sig so the file opens cleanly in Excel on Windows
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def resolve_audio(row: dict) -> Path | None:
    """Find the audio file for a manifest row (final name first, then legacy name)."""
    for key in ("filename", "orig_filename"):
        name = (row.get(key) or "").strip()
        if name:
            p = ROOT / name
            if p.exists():
                return p
    return None


def parse_episode_list(text: str | None) -> set[int] | None:
    """Parse --only '36,64,80' (or '#036') into a set of ints; None means all."""
    if not text:
        return None
    out: set[int] = set()
    for part in text.replace("#", "").split(","):
        part = part.strip()
        if part:
            out.add(int(part))
    return out
