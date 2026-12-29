"""D1: acoustic segmentation into speech (口播) / singing (歌唱) / music (音乐).

Uses YAMNet (AudioSet 521 classes, ONNX, CPU via onnxruntime) on 16 kHz mono audio.
YAMNet emits one score vector per 0.48 s frame (0.96 s patch, 0.48 s hop);
frame i is centred at (i + 1) * 0.48 s.

Per frame we reduce the 521 class probabilities to three scores:
  speech  = max over speech-ish classes   (Speech, Male/Female speech, Conversation,
                                            Narration, monologue, Shout, Whispering, ...)
  singing = max over singing classes      (Singing, Vocal music, Choir, Rapping, Humming, ...)
  music   = max over music classes        (Music, * music genres, Song, ...)

Frame label:
  speech  if speech >= speech_th and speech >= singing
  singing if singing >= singing_th and singing > speech
  music   if not the above and music >= 0.2 (else "other")
Labels are majority-smoothed over 5 frames (~2.4 s) and merged into segments, kept
in the timeline JSON together with the raw per-frame scores (used by build_lrc.py).

Output: work/ep_NNN.timeline.json

Usage:
    python tools/classify_audio.py --only 36     # one episode
    python tools/classify_audio.py               # all remaining episodes
    python tools/classify_audio.py --force       # recompute
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    MODELS_DIR, WORK_DIR, load_manifest, parse_episode_list, resolve_audio,
)

MODEL_DIR = MODELS_DIR / "yamnet"
HOP = 0.48
SPEECH_CLASSES = {
    "Speech", "Male speech, man speaking", "Female speech, woman speaking",
    "Child speech, kid speaking", "Conversation", "Narration, monologue",
    "Speech synthesizer", "Shout", "Whispering", "Hubbub, speech noise, speech babble",
    "Babbling",
}
SINGING_CLASSES = {"Singing", "Choir", "Child singing", "Synthetic singing", "Rapping",
                   "Humming", "Vocal music", "A capella"}


def _is_music_class(name: str) -> bool:
    low = name.lower()
    return "music" in low or name in ("Song", "Jingle (music)")


def load_class_ids(csv_path: Path) -> tuple[list[int], list[int], list[int]]:
    names: dict[int, str] = {}
    with open(csv_path, encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        next(reader)  # header: index,mid,display_name
        for row in reader:
            if row:
                names[int(row[0])] = row[2]
    speech_ids = [i for i, n in names.items() if n in SPEECH_CLASSES]
    singing_ids = [i for i, n in names.items() if n in SINGING_CLASSES]
    music_ids = [i for i, n in names.items() if _is_music_class(n)]
    if not speech_ids or not singing_ids or not music_ids:
        raise RuntimeError("YAMNet class map 解析失败")
    return speech_ids, singing_ids, music_ids


def score_audio(audio: np.ndarray, session, speech_ids, singing_ids, music_ids):
    """Return per-frame (speech, singing, music) score arrays for float32 16 kHz audio.

    The whole episode is fed in one call (YAMNet ONNX has a dynamic input length and
    runs a 1-hour episode in a few seconds; frame i is centred at (i+1)*0.48 s).
    Chunking is avoided because chunk boundaries do not align with the 0.48 s hop
    (a 60 s chunk yields 124 frames, not 125) and would drift over a long episode.
    """
    inp = session.get_inputs()[0].name
    raw = session.run(None, {inp: np.ascontiguousarray(audio, dtype=np.float32)})[0]
    sp = raw[:, speech_ids].max(axis=1)
    sg = raw[:, singing_ids].max(axis=1)
    mu = raw[:, music_ids].max(axis=1)
    return sp.astype(np.float32), sg.astype(np.float32), mu.astype(np.float32)


def frame_labels(frames: list[tuple[float, float, float]], speech_th: float, singing_th: float) -> list[str]:
    """Label each frame, then majority-smooth with a 5-frame window."""
    labels = []
    for sp, sg, mu in frames:
        if sp >= speech_th and sp >= sg:
            labels.append("speech")
        elif sg >= singing_th and sg > sp:
            labels.append("singing")
        elif mu >= 0.2:
            labels.append("music")
        else:
            labels.append("other")
    n = len(labels)
    smoothed = []
    for i in range(n):
        window = labels[max(0, i - 2):min(n, i + 3)]
        smoothed.append(max(set(window), key=lambda x: (window.count(x), x == labels[i])))
    return smoothed


def to_segments(ts: list[float], labels: list[str], min_len: float = 1.5) -> list[dict]:
    """Merge consecutive same-label frames into [start, end) segments, drop tiny ones."""
    segs: list[dict] = []
    if not labels:
        return segs
    cur_label, cur_start = labels[0], 0.0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != cur_label:
            end = ts[i - 1] + HOP / 2
            if segs and segs[-1]["label"] == cur_label and abs(segs[-1]["end"] - cur_start) < 1e-6:
                segs[-1]["end"] = round(end, 2)
            else:
                segs.append({"start": round(cur_start, 2), "end": round(end, 2), "label": cur_label})
            if i < len(labels):
                cur_label, cur_start = labels[i], ts[i] - HOP / 2
    # absorb very short segments into their neighbour
    out: list[dict] = []
    for s in segs:
        if s["end"] - s["start"] < min_len:
            if out:
                out[-1]["end"] = s["end"]
                continue
            s["label"] = "other"
        if out and out[-1]["label"] == s["label"]:
            out[-1]["end"] = s["end"]
        else:
            out.append(s)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="D1 声学分段：YAMNet 输出 口播/歌唱/音乐 时间轴（work/ep_NNN.timeline.json）")
    ap.add_argument("--only", help="只处理指定期号，如 36,64")
    ap.add_argument("--force", action="store_true", help="已有 timeline 也重算")
    ap.add_argument("--speech-th", type=float, default=0.30, help="口播判定阈值（speech 分数，默认 0.30）")
    ap.add_argument("--singing-th", type=float, default=0.10, help="歌唱判定阈值（singing 分数，默认 0.10）")
    ap.add_argument("--out-dir", default=str(WORK_DIR), help="timeline 输出目录（默认 work/）")
    args = ap.parse_args()

    model_path = MODEL_DIR / "yamnet.onnx"
    map_path = MODEL_DIR / "yamnet_class_map.csv"
    if not model_path.exists() or not map_path.exists():
        sys.exit(f"缺少 YAMNet 模型文件，请先运行 tools/download_models.py（需要 {model_path}）")

    import onnxruntime as ort
    from faster_whisper.audio import decode_audio

    speech_ids, singing_ids, music_ids = load_class_ids(map_path)
    so = ort.SessionOptions()
    so.intra_op_num_threads = max(1, (os.cpu_count() or 4))
    session = ort.InferenceSession(str(model_path), sess_options=so, providers=["CPUExecutionProvider"])

    rows = load_manifest()
    if not rows:
        sys.exit("manifest.csv 不存在或为空，请先运行 tools/build_manifest.py")
    only = parse_episode_list(args.only)
    rows = [r for r in rows if only is None or int(r["episode"]) in only]
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    done = skipped = failed = 0
    for r in rows:
        ep = int(r["episode"])
        audio = resolve_audio(r)
        if audio is None:
            print(f"#{ep:03d} 跳过：找不到音频")
            failed += 1
            continue
        out_path = out_dir / f"ep_{ep:03d}.timeline.json"
        if out_path.exists() and not args.force:
            print(f"#{ep:03d} 跳过：{out_path.name} 已存在（--force 重算）")
            skipped += 1
            continue
        t0 = time.time()
        try:
            wav = decode_audio(str(audio))
            sp, sg, mu = score_audio(wav, session, speech_ids, singing_ids, music_ids)
        except Exception as e:
            print(f"#{ep:03d} 失败: {type(e).__name__}: {e}")
            failed += 1
            continue
        ts = [(i + 1) * HOP for i in range(len(sp))]
        labels = frame_labels(list(zip(sp.tolist(), sg.tolist(), mu.tolist())), args.speech_th, args.singing_th)
        segments = to_segments(ts, labels)
        duration = round(len(wav) / 16000, 2)
        payload = {
            "episode": ep, "audio": audio.name, "duration": duration,
            "model": "yamnet-onnx (jafet21/yamnetonnx)", "hop": HOP,
            "frame_center_offset": HOP,
            "thresholds": {"speech": args.speech_th, "singing": args.singing_th},
            "frames": {
                "speech": [round(float(x), 3) for x in sp],
                "singing": [round(float(x), 3) for x in sg],
                "music": [round(float(x), 3) for x in mu],
            },
            "segments": segments,
        }
        tmp = out_path.with_name(out_path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, out_path)

        sec_by = {}
        for s in segments:
            sec_by[s["label"]] = sec_by.get(s["label"], 0.0) + (s["end"] - s["start"])
        summary = " ".join(f"{k}={sec_by.get(k, 0) / 60:.1f}min" for k in ("speech", "singing", "music", "other"))
        print(f"#{ep:03d} 完成: {duration / 60:.1f}min | {summary} | 段数 {len(segments)} | {time.time() - t0:.1f}s")
        done += 1

    print(f"汇总: 成功 {done}，跳过 {skipped}，失败 {failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
