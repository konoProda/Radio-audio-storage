"""Convert AVIF covers in cover/ to JPEG and assign covers in manifest.csv.

Why JPEG: m4a cover art lives in the `covr` atom, which in practice must be JPEG/PNG
(mutagen MP4Cover only supports JPEG/PNG; most players / taggers do not render AVIF).
The bundled ffmpeg (AV1 decoder) converts the AVIF originals to high-quality JPEG
(q:v 2) next to the originals as cover/<same stem>.jpg; those JPEGs are what gets
embedded into the audio files.

Assignment rule: a cover file whose name contains #<number> is the specific cover for
that episode (e.g. #70封面.avif -> #070, 地平线6特辑#64封面.avif -> #064); every other
episode uses the default cover (the one without #, 充电封面.avif).

Usage:
    python tools/prepare_covers.py            # convert missing .jpg + show mapping
    python tools/prepare_covers.py --write    # also write the cover column into manifest.csv
    python tools/prepare_covers.py --force    # re-convert all avif files
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import ROOT, load_manifest, save_manifest  # noqa: E402

COVER_DIR = ROOT / "cover"


def _ffmpeg_exe() -> str:
    local = Path(sys.prefix) / "Scripts" / "ffmpeg.exe"
    if local.exists():
        return str(local)
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def convert(avif: Path, jpg: Path, force: bool = False) -> bool:
    if jpg.exists() and not force and jpg.stat().st_mtime >= avif.stat().st_mtime:
        return False
    tmp = jpg.with_name(jpg.name + ".tmp.jpg")
    cmd = [_ffmpeg_exe(), "-v", "error", "-y", "-i", str(avif), "-q:v", "2", str(tmp)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        raise RuntimeError(f"ffmpeg 转换失败 {avif.name}: {res.stderr.strip()[:200]}")
    tmp.replace(jpg)
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description="AVIF 封面转 JPEG 并写入 manifest.csv 的 cover 列")
    ap.add_argument("--write", action="store_true", help="写入 manifest.csv")
    ap.add_argument("--force", action="store_true", help="即使 jpg 已存在也重新转换")
    args = ap.parse_args()

    if not COVER_DIR.is_dir():
        sys.exit("找不到 cover/ 目录")
    avifs = sorted(COVER_DIR.glob("*.avif"))
    if not avifs:
        sys.exit("cover/ 下没有 .avif 文件")

    default_jpg: Path | None = None
    specific: dict[int, Path] = {}
    print(f"{'源文件':<36}{'转换':<8}{'JPEG 大小':<12}适用")
    print("-" * 90)
    for src in avifs:
        jpg = src.with_suffix(".jpg")
        did = convert(src, jpg, args.force)
        m = re.search(r"#(\d+)", src.stem)
        if m:
            ep = int(m.group(1))
            if ep in specific:
                sys.exit(f"期号 #{ep} 对应多个封面: {specific[ep].name} / {src.name}")
            specific[ep] = jpg
            use = f"仅 #{ep:03d}"
        else:
            if default_jpg is not None:
                sys.exit(f"存在多个默认封面: {default_jpg.name} / {src.name}")
            default_jpg = jpg
            use = "默认（未指定特定封面的期数）"
        print(f"{src.name:<36}{'已转' if did else '已有':<8}{jpg.stat().st_size / 1024:>7.0f} KB   {use}")

    if default_jpg is None:
        sys.exit("未找到默认封面（文件名不含 # 期号）")

    rows = load_manifest()
    print(f"\n{'期号':<6}{'封面'}")
    for r in rows:
        ep = int(r["episode"])
        jpg = specific.get(ep, default_jpg)
        r["cover"] = jpg.relative_to(ROOT).as_posix()
        print(f"#{ep:03d}  {'特定 ' if ep in specific else '默认 '}{r['cover']}")

    if args.write:
        save_manifest(rows)
        print(f"\n已写入 manifest.csv 的 cover 列（特定封面 {len(specific)} 期，其余 {len(rows) - len(specific)} 期用默认封面）")
    else:
        print("\n预览模式：未写入 manifest.csv（加 --write 写入）")


if __name__ == "__main__":
    main()
