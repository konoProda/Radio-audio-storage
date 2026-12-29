"""Check the local environment, models, manifest and progress. Read-only.

Usage:
    python tools/check_env.py
"""
from __future__ import annotations

import importlib.metadata as md
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    MANIFEST_PATH, MODELS_DIR, ROOT, load_manifest, lrc_name_for, resolve_audio,
)


def _pkg(name: str) -> str:
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        return "未安装"


def _size_gb(path: Path) -> float:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) / 1e9


def main() -> int:
    ok = True
    print("== Python ==")
    print(f"解释器: {sys.executable}  ({sys.version.split()[0]})")
    for p in ("mutagen", "faster-whisper", "ctranslate2", "opencc-python-reimplemented",
              "imageio-ffmpeg", "huggingface-hub", "nvidia-cublas-cu12", "nvidia-cudnn-cu12"):
        v = _pkg(p)
        print(f"  {p:<34}{v}")
        if v == "未安装" and p in ("mutagen", "faster-whisper", "ctranslate2",
                                   "opencc-python-reimplemented", "imageio-ffmpeg"):
            ok = False

    print("\n== ffmpeg ==")
    ff = Path(sys.prefix) / "Scripts" / "ffmpeg.exe"
    if ff.exists():
        try:
            out = subprocess.run([str(ff), "-version"], capture_output=True, text=True, timeout=15)
            print(f"  {ff}\n  {out.stdout.splitlines()[0]}")
        except Exception as e:
            print("  运行失败:", e)
            ok = False
    else:
        print("  未找到 .venv/Scripts/ffmpeg.exe（可由 imageio-ffmpeg 复制，见 WORKFLOW.md）")
        ok = False

    print("\n== GPU (CTranslate2 CUDA) ==")
    sp = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for sub in ("cublas", "cudnn", "cuda_nvrtc"):
        for d in (sp / sub).glob("bin"):
            if d.is_dir():
                os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
    try:
        import ctranslate2
        n = ctranslate2.get_cuda_device_count()
        print(f"  CUDA 设备数: {n}")
        if n == 0:
            ok = False
    except Exception as e:
        print("  检测失败:", e)
        ok = False

    print("\n== 模型 (models/) ==")
    for folder in ("faster-whisper-large-v3", "faster-whisper-large-v3-turbo"):
        d = MODELS_DIR / folder
        if (d / "model.bin").exists():
            print(f"  [OK] {folder}  {_size_gb(d):.2f} GB")
        else:
            print(f"  [--] {folder}  (未下载，运行 tools/download_models.py)")

    print("\n== 资产状态 ==")
    rows = load_manifest()
    audio_files = sorted(ROOT.glob("*.m4a"))
    print(f"  目录中 .m4a: {len(audio_files)} 个")
    print(f"  manifest.csv: {'存在' if MANIFEST_PATH.exists() else '不存在'}，{len(rows)} 行")
    renamed = tagged_hint = lrc_done = 0
    for r in rows:
        ep = int(r["episode"])
        audio = resolve_audio(r)
        if audio is not None and audio.name == r["filename"]:
            renamed += 1
        if audio is not None:
            try:
                from mutagen.mp4 import MP4
                tags = MP4(str(audio)).tags or {}
                if tags.get("\xa9nam") and tags.get("\xa9ART"):
                    tagged_hint += 1
            except Exception:
                pass
        if (ROOT / lrc_name_for(ep)).exists():
            lrc_done += 1
    print(f"  已改名为最终文件名: {renamed}/{len(rows)}")
    print(f"  已含标题+艺术家标签: {tagged_hint}/{len(rows)}")
    print(f"  已有同名 .lrc: {lrc_done}/{len(rows)}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
