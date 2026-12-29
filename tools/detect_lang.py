"""D2b: per-line language detection for the D2 raw candidate lines.

The D2 raw pass runs Whisper with language=zh forced, so non-Chinese content (e.g.
English spoken-word / sung vocals in music-heavy episodes) gets *translated* into
Chinese and cannot be told apart by its text.  For every candidate line we run
Whisper's language detector on the 30 s audio window starting at the line
(features are computed once and encoded in batches on the GPU), and D3 build_lrc.py
keeps only lines detected as Chinese (zh).

Output: work/ep_NNN.lid.json
  {"episode": N, "model": ..., "window": 30,
   "lines": [{"index": i, "start": .., "end": .., "lang": "zh", "prob": 0.97}, ...]}

Usage:
    python tools/detect_lang.py --only 36
    python tools/detect_lang.py
    python tools/detect_lang.py --force
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    MODELS_DIR, WORK_DIR, load_manifest, parse_episode_list, resolve_audio,
)
from transcribe_lrc import _setup_cuda_dll_paths, pick_device, resolve_model  # noqa: E402

_setup_cuda_dll_paths()


def main() -> None:
    ap = argparse.ArgumentParser(description="D2b 逐行语言检测（只保留中文 zh 行进入口播 LRC）")
    ap.add_argument("--only", help="只处理指定期号，如 36,64")
    ap.add_argument("--force", action="store_true", help="已有 lid 也重算")
    ap.add_argument("--model", help="Whisper 模型（默认 models/faster-whisper-large-v3）")
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument("--compute-type", help="默认 cuda=float16 / cpu=int8")
    ap.add_argument("--window", type=float, default=30.0, help="检测音频窗口长度（秒，默认 30）")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--work-dir", default=str(WORK_DIR))
    args = ap.parse_args()

    rows = load_manifest()
    if not rows:
        sys.exit("manifest.csv 不存在或为空")
    only = parse_episode_list(args.only)
    rows = [r for r in rows if only is None or int(r["episode"]) in only]
    work_dir = Path(args.work_dir)
    todo = [r for r in rows
            if args.force or not (work_dir / f"ep_{int(r['episode']):03d}.lid.json").exists()]
    if not todo:
        print("所有期号已有 lid.json，跳过（--force 重算）")
        return

    device = pick_device(args.device)
    compute_type = args.compute_type or ("float16" if device == "cuda" else "int8")
    model_ref = resolve_model(args.model)

    from faster_whisper import WhisperModel
    from faster_whisper.audio import decode_audio, pad_or_trim

    print(f"模型: {model_ref} | 设备: {device} ({compute_type}) | 待处理 {len(todo)} 期", flush=True)
    model = WhisperModel(model_ref, device=device, compute_type=compute_type,
                         download_root=str(MODELS_DIR / "hf-cache"))
    n_frames = model.feature_extractor.nb_max_frames
    win = int(args.window * 16000)

    done = skipped = failed = 0
    for r in rows:
        ep = int(r["episode"])
        out_path = work_dir / f"ep_{ep:03d}.lid.json"
        if out_path.exists() and not args.force:
            print(f"#{ep:03d} 跳过：{out_path.name} 已存在")
            skipped += 1
            continue
        raw_path = work_dir / f"ep_{ep:03d}.json"
        if not raw_path.exists():
            print(f"#{ep:03d} 跳过：缺少 {raw_path.name}")
            failed += 1
            continue
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        lines = raw.get("lines", [])
        if not lines:
            out_path.write_text(json.dumps({"episode": ep, "lines": []}, ensure_ascii=False), encoding="utf-8")
            print(f"#{ep:03d} 完成：0 行")
            done += 1
            continue
        t0 = time.time()
        try:
            wav = decode_audio(str(resolve_audio(r)))
            n = len(wav)
            # group contiguous lines into clusters that share one 30 s window
            clusters: list[list[int]] = []
            for i, ln in enumerate(lines):
                if clusters:
                    c = clusters[-1]
                    if (float(ln["start"]) - float(lines[c[-1]]["end"]) <= 2.0
                            and float(ln["start"]) - float(lines[c[0]]["start"]) <= 26.0):
                        c.append(i)
                        continue
                clusters.append([i])
            feats = []
            for c in clusters:
                first = float(lines[c[0]]["start"])
                # window starts 5 s before the first line of the cluster
                s = int((first - 5.0) * 16000)
                s = max(0, min(s, n - win)) if n > win else 0
                e = min(n, s + win)
                feats.append(pad_or_trim(model.feature_extractor(wav[s:e]), n_frames))
            cluster_lang: list[tuple[str, float]] = []
            for b0 in range(0, len(feats), args.batch_size):
                batch = np.stack(feats[b0:b0 + args.batch_size])
                enc = model.encode(batch)
                for probs in model.model.detect_language(enc):
                    tok, prob = probs[0]
                    cluster_lang.append((tok[2:-2] if tok.startswith("<|") else tok, float(prob)))
            result = []
            for c, (lang, prob) in zip(clusters, cluster_lang):
                for i in c:
                    ln = lines[i]
                    result.append({"index": i, "start": ln["start"], "end": ln["end"],
                                   "lang": lang, "prob": round(prob, 3)})
        except Exception as e:
            print(f"#{ep:03d} 失败: {type(e).__name__}: {e}")
            failed += 1
            continue
        payload = {"episode": ep, "model": model_ref, "window": args.window,
                   "clusters": len(clusters), "lines": result}
        tmp = out_path.with_name(out_path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, out_path)
        cnt = Counter(x["lang"] for x in result)
        top = ", ".join(f"{k}:{v}" for k, v in cnt.most_common(4))
        print(f"#{ep:03d} 完成: {len(result)} 行 | {top} | {time.time() - t0:.1f}s", flush=True)
        done += 1

    print(f"汇总: 成功 {done}，跳过 {skipped}，失败 {failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
