"""Transcribe episode audio with faster-whisper and write sidecar .lrc files.

Outputs (per episode):
  * <out-dir>/【Silence! Radio】 #NNN.lrc   sidecar lyric file next to the audio
  * <work-dir>/ep_NNN.srt                  subtitle file for proof-reading / editing
  * <work-dir>/ep_NNN.json                 raw segments + word timestamps (for re-processing)

Behaviour:
  * Existing .lrc files are skipped, so an interrupted batch can simply be re-run
    (use --force to redo one).
  * Only reads the audio; never modifies it.
  * Chinese output is normalised to Simplified via OpenCC; line breaks are built from
    word timestamps (pause / punctuation / max length), boilerplate hallucinations
    are filtered out.

Usage:
    python tools/transcribe_lrc.py --only 36            # one episode
    python tools/transcribe_lrc.py                      # all remaining episodes
    python tools/transcribe_lrc.py --model large-v3-turbo
    python tools/transcribe_lrc.py --only 36 --force --language auto
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path


def _setup_cuda_dll_paths() -> None:
    """Make cuBLAS / cuDNN DLLs from pip-installed nvidia wheels discoverable (Windows)."""
    sp = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    for sub in ("cublas", "cudnn", "cuda_nvrtc"):
        base = sp / sub
        if not base.is_dir():
            continue
        for d in base.glob("bin"):
            if not d.is_dir():
                continue
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(str(d))
                except OSError:
                    pass
            os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")


_setup_cuda_dll_paths()

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    MODELS_DIR, ROOT, WORK_DIR, load_manifest, lrc_name_for,
    parse_episode_list, resolve_audio,
)

DEFAULT_INITIAL_PROMPT = (
    "以下是【Silence! Radio】电台节目的普通话录音，主持人 MagnivincentW 与嘉宾聊天，"
    "中间穿插中英文歌曲演唱。"
)

# Boilerplate lines Whisper tends to invent on music / silence.
_HALLUCINATION_PATTERNS = [re.compile(p) for p in (
    r"请不吝点赞", r"订阅.{0,6}转发", r"打赏支持", r"明镜与点点", r"字幕由.{0,12}提供",
    r"Amara\.org", r"^谢谢观看[。！!]?$", r"^感谢观看[。！!]?$", r"^谢谢收看[。！!]?$",
    r"^请订阅", r"^点赞.{0,4}订阅", r"^www\.", r"^https?://",
)]

SENT_END = set("。！？!?；;")
PAUSE_PUNCT = set("，,、：:…")

try:
    import opencc
    _cc = opencc.OpenCC("t2s")
except Exception:  # pragma: no cover - opencc is installed in the venv
    _cc = None


# --------------------------------------------------------------------------- text helpers
def to_simplified(text: str) -> str:
    return _cc.convert(text) if _cc is not None else text


def clean_text(text: str) -> str:
    t = to_simplified(text)
    t = re.sub(r"\s+", " ", t).strip()
    # drop spaces Whisper sometimes puts between CJK characters
    t = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", t)
    # normalise ASCII punctuation that follows Chinese text into full-width
    cjk = r"[\u4e00-\u9fff]"
    t = re.sub(rf"(?<={cjk})\s*,\s*", "，", t)
    t = re.sub(rf"(?<={cjk})\s*\?\s*", "？", t)
    t = re.sub(rf"(?<={cjk})\s*!\s*", "！", t)
    t = re.sub(rf"(?<={cjk})\s*;\s*", "；", t)
    t = re.sub(rf"(?<={cjk})\s*:\s*", "：", t)
    t = re.sub(rf"(?<={cjk})\.(?=\s*$|\s*{cjk})", "。", t)
    return t


def _join_words(cur: str, nxt: str) -> str:
    if not cur:
        return nxt
    if not nxt:
        return cur
    a, b = cur[-1], nxt[0]
    if a.isascii() and a.isalnum() and b.isascii() and b.isalnum():
        return cur + " " + nxt
    return cur + nxt


def _has_content(text: str) -> bool:
    return bool(re.sub(r"[\W_]+", "", text))


def is_hallucination(text: str) -> bool:
    return any(p.search(text) for p in _HALLUCINATION_PATTERNS)


# --------------------------------------------------------------------------- line building
def build_lines(words: list[dict], max_chars: int = 24, min_gap: float = 0.8,
                min_comma_split: int = 14) -> list[dict]:
    """Group word-level timestamps into LRC lines."""
    lines: list[dict] = []
    cur: dict | None = None
    for w in words:
        txt = (w.get("word") or "").strip()
        if not txt:
            continue
        start, end = float(w["start"]), float(w["end"])
        if cur is None:
            cur = {"start": start, "end": end, "text": txt}
            continue
        gap = start - cur["end"]
        length = len(cur["text"])
        last_ch = cur["text"][-1]
        split = (
            gap >= min_gap
            or last_ch in SENT_END
            or (last_ch in PAUSE_PUNCT and length >= min_comma_split)
            or (length + len(txt) > max_chars and length >= 4)
        )
        if split:
            lines.append(cur)
            cur = {"start": start, "end": end, "text": txt}
        else:
            cur["text"] = _join_words(cur["text"], txt)
            cur["end"] = end
    if cur is not None:
        lines.append(cur)
    return lines


# --------------------------------------------------------------------------- output formats
def lrc_time(t: float) -> str:
    cs = max(0, int(round(t * 100)))
    return f"[{cs // 6000:02d}:{(cs % 6000) / 100:05.2f}]"


def srt_time(t: float) -> str:
    ms = max(0, int(round(t * 1000)))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def render_lrc(header: dict, lines: list[dict]) -> str:
    out = [
        f"[ti:{header['title']}]",
        f"[ar:{header['artist']}]",
        f"[al:{header['album']}]",
        "[offset:0]",
    ]
    out += [f"{lrc_time(l['start'])}{l['text']}" for l in lines]
    return "\n".join(out) + "\n"


def render_srt(lines: list[dict]) -> str:
    blocks = []
    for i, l in enumerate(lines, 1):
        blocks.append(f"{i}\n{srt_time(l['start'])} --> {srt_time(l['end'])}\n{l['text']}\n")
    return "\n".join(blocks)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- model helpers
def resolve_model(arg: str | None) -> str:
    if arg:
        return str(Path(arg)) if Path(arg).exists() else arg
    local = MODELS_DIR / "faster-whisper-large-v3"
    if (local / "model.bin").exists():
        return str(local)
    return "large-v3"


def pick_device(arg: str) -> str:
    if arg != "auto":
        return arg
    try:
        import ctranslate2
        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:
        return "cpu"


# --------------------------------------------------------------------------- core
def _is_fragment(text: str) -> bool:
    return len(re.sub(r"[\W_]+", "", text)) <= 4


def _continues(prev: str, nxt: str) -> bool:
    """True when `nxt` looks like the continuation of `prev` (split mid-phrase/mid-word)."""
    if not prev or not nxt:
        return False
    if nxt[0] in "'’":
        return True
    if prev.endswith(("，", ",", "、", "：", ":", "…")):
        return True
    if prev[-1].isascii() and prev[-1].isalnum() and nxt[0].isascii() and nxt[0].isalnum():
        return True
    return False


def merge_lines(lines: list[dict], max_chars: int, max_gap: float = 0.3) -> list[dict]:
    """Re-join Whisper segments that were split mid-phrase.

    Only joins when the next line starts right after (< max_gap, e.g. 0 s at a
    segment boundary), the combined text fits max_chars, and either the previous
    line is a short fragment, the next line is an ASCII continuation ("'s go"),
    or the previous line ends with comma-like punctuation.
    """
    out: list[dict] = []
    for ln in lines:
        if out:
            p = out[-1]
            gap = float(ln["start"]) - float(p["end"])
            combined = len(p["text"]) + len(ln["text"])
            if (gap <= max_gap and combined <= max_chars
                    and (_is_fragment(p["text"]) or _continues(p["text"], ln["text"]))):
                p["text"] = _join_words(p["text"], ln["text"])
                p["end"] = ln["end"]
                continue
        out.append({"start": ln["start"], "end": ln["end"], "text": ln["text"]})
    return out


def postprocess(segments: list[dict], max_chars: int, min_gap: float) -> tuple[list[dict], dict]:
    """Filter noise/hallucination segments, build per-segment lines, then merge split fragments."""
    stats = {"noise": 0, "hallu": 0, "dup": 0}
    cand: list[dict] = []
    prev_seg_key, prev_seg_end = None, -1e9
    for seg in segments:
        if seg["no_speech_prob"] > 0.65 and seg["avg_logprob"] < -0.9:
            stats["noise"] += 1
            continue
        seg_text = clean_text(seg.get("text") or "")
        if seg_text and is_hallucination(seg_text):
            stats["hallu"] += 1
            continue
        seg_key = re.sub(r"[\W_]+", "", seg_text)
        seg_start, seg_end = float(seg["start"]), float(seg["end"])
        if seg_key and seg_key == prev_seg_key and seg_start - prev_seg_end < 1.0:
            # back-to-back identical segment = Whisper repetition loop
            stats["dup"] += 1
            prev_seg_end = seg_end
            continue
        if seg_key:
            prev_seg_key, prev_seg_end = seg_key, seg_end
        ws = seg.get("words") or []
        if ws:
            cand.extend(build_lines(ws, max_chars, min_gap))
        elif seg_text:
            cand.append({"start": seg_start, "end": seg_end, "text": seg["text"]})

    lines: list[dict] = []
    last_key: str | None = None
    for ln in merge_lines(cand, max_chars):
        text = clean_text(ln["text"])
        if not _has_content(text):
            continue
        if is_hallucination(text):
            stats["hallu"] += 1
            continue
        key = re.sub(r"[\W_]+", "", text)
        if key == last_key:
            stats["dup"] += 1
            continue
        last_key = key
        lines.append({"start": max(0.0, float(ln["start"])),
                      "end": max(0.0, float(ln["end"])), "text": text})
    lines.sort(key=lambda l: l["start"])
    return lines, stats


def main() -> None:
    ap = argparse.ArgumentParser(description="faster-whisper 转写并生成 sidecar .lrc / .srt / .json")
    ap.add_argument("--only", help="只处理指定期号，如 36,64")
    ap.add_argument("--model", help="模型名或本地目录；默认 models/faster-whisper-large-v3（存在时）")
    ap.add_argument("--language", default="zh", help="语言代码，默认 zh；auto 为自动检测")
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument("--compute-type", help="默认 cuda=float16 / cpu=int8")
    ap.add_argument("--beam-size", type=int, default=5)
    ap.add_argument("--max-chars", type=int, default=24, help="LRC 单行最大字数（默认 24）")
    ap.add_argument("--min-gap", type=float, default=0.8, help="词间停顿超过该秒数即断行（默认 0.8）")
    ap.add_argument("--initial-prompt", default=DEFAULT_INITIAL_PROMPT, help="传空字符串可禁用")
    ap.add_argument("--no-vad", action="store_true", help="关闭 Silero VAD 过滤")
    ap.add_argument("--threads", type=int, default=0, help="CPU 线程数（0=自动）")
    ap.add_argument("--force", action="store_true", help="已有 .lrc 也重新生成")
    ap.add_argument("--raw-only", action="store_true",
                    help="D2 原始转写 pass：只写 work/ep_NNN.json（+ ep_NNN.raw.lrc/.raw.srt 供调试），不写最终 sidecar .lrc")
    ap.add_argument("--out-dir", default=str(ROOT), help=".lrc 输出目录（默认仓库根目录）")
    ap.add_argument("--work-dir", default=str(WORK_DIR), help=".srt/.json 输出目录（默认 work/）")
    ap.add_argument("--no-srt", action="store_true")
    ap.add_argument("--no-json", action="store_true")
    args = ap.parse_args()

    from faster_whisper import WhisperModel

    rows = load_manifest()
    if not rows:
        sys.exit("manifest.csv 不存在或为空，请先运行 python tools/build_manifest.py")
    only = parse_episode_list(args.only)
    rows = [r for r in rows if only is None or int(r["episode"]) in only]
    if not rows:
        sys.exit("没有匹配的期号")

    out_dir = Path(args.out_dir)
    work_dir = Path(args.work_dir)
    device = pick_device(args.device)
    compute_type = args.compute_type or ("float16" if device == "cuda" else "int8")
    model_ref = resolve_model(args.model)

    print(f"模型: {model_ref}")
    print(f"设备: {device} ({compute_type}) | 语言: {args.language} | 期数: {len(rows)}\n", flush=True)
    model = WhisperModel(model_ref, device=device, compute_type=compute_type,
                         cpu_threads=args.threads, download_root=str(MODELS_DIR / "hf-cache"))

    ok = skipped = failed = 0
    for r in rows:
        ep = int(r["episode"])
        audio = resolve_audio(r)
        if audio is None:
            print(f"#{ep:03d} 跳过：找不到音频文件")
            failed += 1
            continue
        lrc_path = out_dir / lrc_name_for(ep)
        done_path = (work_dir / f"ep_{ep:03d}.json") if args.raw_only else lrc_path
        if done_path.exists() and not args.force:
            print(f"#{ep:03d} 跳过：{done_path.name} 已存在（--force 可重做）")
            skipped += 1
            continue

        t0 = time.time()
        print(f"#{ep:03d} 开始转写: {audio.name}", flush=True)
        try:
            seg_iter, info = model.transcribe(
                str(audio),
                language=None if args.language == "auto" else args.language,
                beam_size=args.beam_size,
                vad_filter=not args.no_vad,
                vad_parameters=dict(min_silence_duration_ms=500),
                word_timestamps=True,
                condition_on_previous_text=False,
                initial_prompt=args.initial_prompt or None,
                no_speech_threshold=0.6,
                log_prob_threshold=-1.0,
                compression_ratio_threshold=2.4,
            )
            raw: list[dict] = []
            for seg in seg_iter:
                d = {
                    "start": round(seg.start, 3), "end": round(seg.end, 3),
                    "text": seg.text.strip(),
                    "avg_logprob": round(seg.avg_logprob, 3),
                    "no_speech_prob": round(seg.no_speech_prob, 3),
                    "compression_ratio": round(seg.compression_ratio, 2),
                }
                if seg.words:
                    d["words"] = [
                        {"start": round(w.start, 3), "end": round(w.end, 3),
                         "word": w.word, "prob": round(w.probability, 3)}
                        for w in seg.words
                    ]
                raw.append(d)
        except Exception as e:  # keep going with the next episode
            print(f"#{ep:03d} 转写失败: {type(e).__name__}: {e}\n", flush=True)
            failed += 1
            continue

        lines, stats = postprocess(raw, args.max_chars, args.min_gap)
        header = {"title": r["title"], "artist": r["artist"], "album": r["album"]}
        if args.raw_only:
            # D2: raw pass only; final sidecar .lrc is produced later by build_lrc.py after D1 filtering
            main_out = work_dir / f"ep_{ep:03d}.raw.lrc"
            atomic_write(main_out, render_lrc(header, lines))
            if not args.no_srt:
                atomic_write(work_dir / f"ep_{ep:03d}.raw.srt", render_srt(lines))
        else:
            main_out = lrc_path
            atomic_write(lrc_path, render_lrc(header, lines))
            if not args.no_srt:
                atomic_write(work_dir / f"ep_{ep:03d}.srt", render_srt(lines))
        if not args.no_json:
            payload = {
                "episode": ep, "audio": audio.name, "model": model_ref,
                "language": info.language, "language_probability": round(info.language_probability, 3),
                "duration": round(info.duration, 2), "stats": stats,
                "lines": lines, "segments": raw,
            }
            atomic_write(work_dir / f"ep_{ep:03d}.json",
                         json.dumps(payload, ensure_ascii=False, indent=1))

        dt = time.time() - t0
        dur = info.duration or 0.0
        speed = dur / dt if dt > 0 else 0.0
        print(
            f"#{ep:03d} 完成: {len(lines)} 行 | 音频 {dur / 60:.1f} 分钟 | 耗时 {dt:.1f}s ({speed:.1f}x 实时) "
            f"| 过滤: 噪声段{stats['noise']} 幻觉{stats['hallu']} 重复{stats['dup']}"
            f" | 语言 {info.language} {info.language_probability:.2f}",
            flush=True,
        )
        print(f"    -> {main_out}\n", flush=True)
        ok += 1

    print(f"汇总: 成功 {ok}，跳过 {skipped}，失败 {failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
