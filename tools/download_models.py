"""Download faster-whisper (CTranslate2) models into ./models/ for offline use.

Uses plain HTTP against hf-mirror.com via curl (resumable with -C -).
(huggingface_hub >= 2.5 defaults to the Xet protocol, which hf-mirror does not
support and which stalls with a 0-byte .incomplete file, so it is not used here.)

Usage:
    python tools/download_models.py                      # large-v3 + large-v3-turbo
    python tools/download_models.py --models large-v3    # only large-v3
    python tools/download_models.py --force              # verify size & re-fetch if needed
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import MODELS_DIR  # noqa: E402

ENDPOINT = os.environ.get("HF_ENDPOINT", "https://hf-mirror.com").rstrip("/")

# name -> (HF repo, local folder name, files needed at runtime)
_WHISPER_FILES = {"model.bin", "config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json"}
MODELS = {
    "large-v3": ("Systran/faster-whisper-large-v3", "faster-whisper-large-v3", _WHISPER_FILES),
    "large-v3-turbo": ("deepdml/faster-whisper-large-v3-turbo-ct2", "faster-whisper-large-v3-turbo", _WHISPER_FILES),
    # D1 acoustic segmentation (speech / singing / music)
    "yamnet": ("jafet21/yamnetonnx", "yamnet", {"yamnet.onnx", "yamnet_class_map.csv"}),
}


def _repo_files(repo: str, needed: set[str]) -> list[tuple[str, int]]:
    url = f"{ENDPOINT}/api/models/{repo}?blobs=true"
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    out = []
    for s in data.get("siblings", []):
        name = s.get("rfilename", "")
        if name in needed and s.get("size"):
            out.append((name, int(s["size"])))
    return out


def _curl(url: str, dest: Path) -> None:
    cmd = ["curl", "-L", "-sS", "-C", "-", "--retry", "8", "--retry-delay", "3",
           "--connect-timeout", "30", "-o", str(dest), url]
    subprocess.run(cmd, check=False)


def download(name: str) -> bool:
    repo, folder, needed = MODELS[name]
    dest = MODELS_DIR / folder
    dest.mkdir(parents=True, exist_ok=True)
    files = _repo_files(repo, needed)
    if len(files) < len(needed):
        print(f"[ERROR] {name}: 文件列表不完整 ({[f for f,_ in files]})")
        return False
    total = sum(sz for _, sz in files)
    print(f"[{name}] {repo} -> {dest}  ({total / 1e9:.2f} GB, {len(files)} files)", flush=True)
    for fname, size in sorted(files, key=lambda x: -x[1]):
        out = dest / fname
        if out.exists() and out.stat().st_size == size:
            print(f"  [ok] {fname} ({size / 1e6:.1f} MB)", flush=True)
            continue
        url = f"{ENDPOINT}/{repo}/resolve/main/{urllib.parse.quote(fname)}"
        print(f"  [get] {fname} ({size / 1e6:.1f} MB) ...", flush=True)
        _curl(url, out)
        got = out.stat().st_size if out.exists() else 0
        if got != size:
            print(f"  [FAIL] {fname}: got {got}, expected {size} (重跑本脚本可续传)", flush=True)
            return False
        print(f"  [ok] {fname}", flush=True)
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description="下载 faster-whisper 模型到 models/（hf-mirror + curl 续传）")
    ap.add_argument("--models", nargs="+", default=list(MODELS), choices=list(MODELS))
    args = ap.parse_args()
    print(f"HF_ENDPOINT = {ENDPOINT}")
    failed = [n for n in args.models if not download(n)]
    if failed:
        print("失败:", failed)
        sys.exit(1)
    print("全部模型就绪")


if __name__ == "__main__":
    main()
