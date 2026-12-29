"""Scan the repo root for episode audio files and (re)build manifest.csv.

- Understands both legacy download names and the final names:
    【6861 Radio】金融DJ电台第三十六期 - audio.m4a
    【Silence! Radio】#070 - audio.m4a
    【Silence! Radio】 #036.m4a            (final)
- Hand-maintained columns (date / description / cover) are preserved by episode number.
- Never touches audio files. Re-run any time after adding a new episode.

Usage:
    python tools/build_manifest.py            # rebuild manifest.csv
    python tools/build_manifest.py --check    # only report, do not write
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    ALBUM_MAIN, ALBUM_SPECIAL, ARTIST, MANUAL_FIELDS, MANIFEST_PATH, ROOT,
    filename_for, load_manifest, parse_audio_filename, save_manifest, title_for,
)


def build() -> tuple[list[dict], list[str], int]:
    old = {int(r["episode"]): r for r in load_manifest()}
    found: dict[int, tuple[str, dict]] = {}
    unmatched: list[str] = []
    for p in sorted(ROOT.glob("*.m4a")):
        info = parse_audio_filename(p.name)
        if info is None:
            unmatched.append(p.name)
            continue
        ep = info["episode"]
        if ep in found:
            sys.exit(f"ERROR: 期号重复 #{ep:03d}: {found[ep][0]} / {p.name}")
        found[ep] = (p.name, info)

    rows: list[dict] = []
    for ep in sorted(found):
        name, info = found[ep]
        prev = old.get(ep, {})
        # Specials are encoded in legacy names; keep what we knew once renamed.
        special = info["special"] or prev.get("grouping", "")
        if info["kind"] == "new":
            orig = prev.get("orig_filename") or name
        else:
            orig = name
        row = {
            "episode": str(ep),
            "title": title_for(ep),
            "orig_filename": orig,
            "filename": filename_for(ep),
            "album": ALBUM_SPECIAL if special else ALBUM_MAIN,
            "grouping": special,
            "artist": ARTIST,
            "track": str(ep),
        }
        for k in MANUAL_FIELDS:
            row[k] = prev.get(k, "")
        rows.append(row)

    dropped = sorted(set(old) - set(found))
    return rows, unmatched, dropped  # type: ignore[return-value]


def main() -> None:
    ap = argparse.ArgumentParser(description="扫描音频文件并生成/更新 manifest.csv（不改动音频）")
    ap.add_argument("--check", action="store_true", help="只检查并打印，不写入 manifest.csv")
    args = ap.parse_args()

    rows, unmatched, dropped = build()

    print(f"{'期号':<6}{'状态':<10}{'当前文件':<46}{'目标文件名':<28}{'专辑':<22}{'特辑分组':<12}{'日期':<6}{'封面'}")
    print("-" * 150)
    for r in rows:
        exists_final = (ROOT / r["filename"]).exists()
        exists_orig = (ROOT / r["orig_filename"]).exists()
        if exists_final and exists_orig and r["filename"] != r["orig_filename"]:
            status = "冲突!"
        elif exists_final and r["filename"] == r["orig_filename"]:
            status = "已改名"
        elif exists_orig:
            status = "待改名"
        else:
            status = "文件缺失"
        cur = r["filename"] if exists_final else r["orig_filename"]
        print(
            f"#{int(r['episode']):03d}  {status:<10}{cur:<46}{r['filename']:<28}"
            f"{r['album']:<22}{r['grouping']:<12}{'有' if r['date'] else '-':<6}{'有' if r['cover'] else '-'}"
        )

    eps = [int(r["episode"]) for r in rows]
    specials = [r for r in rows if r["grouping"]]
    print()
    print(f"共 {len(rows)} 期；特辑 {len(specials)} 期："
          + "、".join(f"#{int(r['episode']):03d} {r['grouping']}" for r in specials))
    if eps:
        step = 2 if len({e % 2 for e in eps}) == 1 else 1  # 本栏目为偶数期
        gaps = [n for n in range(min(eps), max(eps) + 1, step) if n not in eps]
        print(f"期号范围 #{min(eps):03d}–#{max(eps):03d}（步长 {step}）；缺失期号：{gaps or '无'}")
    for name in unmatched:
        print(f"警告: 无法解析的文件名（未纳入清单）: {name}")
    for ep in dropped:
        print(f"提示: 清单中原有 #{ep:03d}，当前目录未找到对应音频，已从清单移除")

    if args.check:
        print("\n--check 模式：未写入 manifest.csv")
    else:
        save_manifest(rows)
        print(f"\n已写入 {MANIFEST_PATH.name}")


if __name__ == "__main__":
    main()
