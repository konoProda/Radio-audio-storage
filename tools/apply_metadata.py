"""Write confirmed metadata into each episode .m4a IN PLACE and rename it to the final name.

Default is a DRY RUN (prints the plan only); pass --apply to actually modify files.

Per episode (driven by manifest.csv):
  1. locate the audio file (final filename if already renamed, else legacy name)
  2. copy the untouched file to the backup dir (default: ../_backup_SilenceRadio, outside repo)
  3. write tags with mutagen (title / artist / album artist / album / grouping / track;
     date / description / cover are written only when filled in manifest.csv)
  4. rename to 【Silence! Radio】 #NNN.m4a

Re-running is safe and idempotent: already-renamed files are just re-tagged,
existing backups are never overwritten.

Usage:
    python tools/apply_metadata.py                      # dry run, all episodes
    python tools/apply_metadata.py --only 36,64         # dry run, selected episodes
    python tools/apply_metadata.py --apply              # execute
    python tools/apply_metadata.py --apply --only 36    # execute one episode first
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from mutagen.mp4 import MP4, MP4Cover

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    ROOT, load_manifest, parse_episode_list, resolve_audio,
)

DEFAULT_BACKUP_DIR = ROOT.parent / "_backup_SilenceRadio"
_COVER_FORMATS = {
    ".jpg": MP4Cover.FORMAT_JPEG,
    ".jpeg": MP4Cover.FORMAT_JPEG,
    ".png": MP4Cover.FORMAT_PNG,
}


def read_cover(rel_path: str) -> MP4Cover:
    p = Path(rel_path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        raise FileNotFoundError(f"封面文件不存在: {p}")
    fmt = _COVER_FORMATS.get(p.suffix.lower())
    if fmt is None:
        raise ValueError(f"封面仅支持 jpg/png: {p.name}")
    return MP4Cover(p.read_bytes(), imageformat=fmt)


def build_tag_values(row: dict) -> dict:
    """Return {atom: value} from a manifest row. Empty optional fields are omitted."""
    vals: dict = {
        "\xa9nam": [row["title"]],
        "\xa9ART": [row["artist"]],
        "aART": [row["artist"]],
        "\xa9alb": [row["album"]],
        "trkn": [(int(row["track"]), 0)],
    }
    if row.get("grouping"):
        vals["\xa9grp"] = [row["grouping"]]
    if row.get("date"):
        vals["\xa9day"] = [row["date"]]
    if row.get("description"):
        vals["\xa9cmt"] = [row["description"]]
    if row.get("cover"):
        vals["covr"] = [read_cover(row["cover"])]
    return vals


def write_tags(path: Path, row: dict) -> None:
    vals = build_tag_values(row)
    audio = MP4(str(path))
    # optional atoms that are empty in the manifest must not linger from earlier runs
    for key in ("\xa9grp", "\xa9day", "\xa9cmt", "covr"):
        if key not in vals:
            audio.pop(key, None)
    for key, val in vals.items():
        audio[key] = val
    audio.save()


def read_tags(path: Path) -> dict:
    tags = MP4(str(path)).tags or {}
    trkn = tags.get("trkn")
    return {
        "title": str(tags.get("\xa9nam", [""])[0]),
        "artist": str(tags.get("\xa9ART", [""])[0]),
        "album_artist": str(tags.get("aART", [""])[0]),
        "album": str(tags.get("\xa9alb", [""])[0]),
        "grouping": str(tags.get("\xa9grp", [""])[0]),
        "track": trkn[0][0] if trkn else None,
        "date": str(tags.get("\xa9day", [""])[0]),
        "comment": str(tags.get("\xa9cmt", [""])[0]),
        "cover": "有" if tags.get("covr") else "-",
    }


def fmt_tags(t: dict) -> str:
    parts = [
        f"标题={t['title']}", f"艺术家={t['artist']}", f"专辑艺术家={t['album_artist']}",
        f"专辑={t['album']}", f"期号={t['track']}",
    ]
    if t["grouping"]:
        parts.append(f"特辑分组={t['grouping']}")
    if t["date"]:
        parts.append(f"日期={t['date']}")
    if t["comment"]:
        parts.append(f"简介={t['comment'][:16]}…")
    parts.append(f"封面={t['cover']}")
    return " | ".join(parts)


def main() -> None:
    ap = argparse.ArgumentParser(description="原地写入 m4a 元数据并改名为最终文件名（默认 dry-run）")
    ap.add_argument("--apply", action="store_true", help="真正执行（不加则只预览计划）")
    ap.add_argument("--only", help="只处理指定期号，如 36,64 或 #036")
    ap.add_argument("--no-rename", action="store_true", help="只写标签，不改文件名")
    ap.add_argument("--no-backup", action="store_true", help="不备份原文件（不推荐）")
    ap.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR), help=f"备份目录，默认 {DEFAULT_BACKUP_DIR}")
    ap.add_argument("--verify", action="store_true", help="写完后重新读取并打印标签")
    args = ap.parse_args()

    rows = load_manifest()
    if not rows:
        sys.exit("manifest.csv 不存在或为空，请先运行 python tools/build_manifest.py")
    only = parse_episode_list(args.only)
    rows = [r for r in rows if only is None or int(r["episode"]) in only]
    backup_dir = Path(args.backup_dir)
    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"=== apply_metadata [{mode}] 共 {len(rows)} 期 ===\n")

    errors: list[str] = []
    for r in rows:
        ep = int(r["episode"])
        cur = resolve_audio(r)
        if cur is None:
            msg = f"#{ep:03d} 找不到音频文件（{r['orig_filename']} / {r['filename']}）"
            print("跳过:", msg)
            errors.append(msg)
            continue
        target = ROOT / r["filename"]
        if args.no_rename:
            target = cur
        if target != cur and target.exists():
            msg = f"#{ep:03d} 目标文件已存在，拒绝覆盖: {target.name}"
            print("错误:", msg)
            errors.append(msg)
            continue
        try:
            vals = build_tag_values(r)
        except Exception as e:  # missing cover etc.
            msg = f"#{ep:03d} {e}"
            print("错误:", msg)
            errors.append(msg)
            continue

        op = []
        op.append("写标签[" + ",".join(k.encode("unicode_escape").decode() if k.startswith("\xa9") else k for k in vals) + "]")
        if target != cur:
            op.append(f"改名 {cur.name} -> {target.name}")
        # one backup per episode: any existing #NNN__* file counts (the file may have been renamed since)
        existing_bak = sorted(backup_dir.glob(f"#{ep:03d}__*")) if backup_dir.exists() else []
        bak = existing_bak[0] if existing_bak else backup_dir / f"#{ep:03d}__{cur.name}"
        if not args.no_backup:
            op.append(f"备份->{backup_dir.name}/{'已有' if existing_bak else bak.name}")
        print(f"#{ep:03d} {r['title']}")
        print(f"   当前: {cur.name}")
        print(f"    计划: {'; '.join(op)}")
        if not args.apply:
            continue

        if not args.no_backup and not existing_bak:
            backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cur, bak)
        write_tags(cur, r)
        if target != cur:
            cur.rename(target)
        cur = target
        if args.verify:
            print("   验证:", fmt_tags(read_tags(cur)))

    print()
    if not args.apply:
        print("以上为预览，未修改任何文件。确认无误后加 --apply 执行。")
    elif errors:
        print(f"完成，但有 {len(errors)} 个问题：")
        for e in errors:
            print("  -", e)
        sys.exit(1)
    else:
        print("全部完成。可用 tools/check_env.py 或 Mp3tag 抽查。")


if __name__ == "__main__":
    main()
