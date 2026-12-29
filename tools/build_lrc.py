"""D3: assemble the final 口播-only LRC from D2 raw transcription + D1 timeline + D2b LID.

Inputs (per episode, all in work/):
  ep_NNN.json            D2 raw pass   (candidate lines with start/end/text)
  ep_NNN.timeline.json   D1 YAMNet     (per-frame speech / singing / music scores, 0.48 s hop)
  ep_NNN.lid.json        D2b Whisper LID (per-line detected language of the surrounding window)

Scope (confirmed 2026-12-29): the LRC contains ONLY Chinese spoken hosting (中文口播).
Sung lyrics (Chinese or English) and music are excluded; clear English song lyrics
are an optional later experiment (D-opt).

A candidate line is DROPPED when any of the following holds:
  1. duration > --max-line-dur (25 s)                     -> degenerate/collapsed line
  2. text looks like a leak of the ASR initial prompt      -> e.g. "与嘉宾聊天，中间穿插中英文歌曲演唱。"
     (character-bigram overlap >= --prompt-leak-th with the prompt, or short line contained in prompt)
  3. text matches boilerplate / hallucination patterns     -> "中文字幕提供", "Amara.org", "谢谢观看", "Outro Music" ...
  4. detected language of its line cluster is not zh        -> e.g. English song lyrics ("When I close my eyes..."),
                                                               English interjections, music-only episodes (#068/#070/#074/#076)
  5. clearly sung: mean singing score >= --singing-th while mean speech score < 0.30

NOTE: no hard threshold on the YAMNet speech score: the host frequently talks over a
music bed, where the "Speech" class score drops to ~0.0-0.2 even though it is real
hosting; such lines are kept (they are zh per LID and pass the rules above).

Outputs:
  <out-dir>/【Silence! Radio】 #NNN.lrc   final sidecar (中文口播字幕)
  <work-dir>/ep_NNN.srt                   filtered subtitle for proof-reading
Existing .lrc files are skipped unless --force is given.

Usage:
    python tools/build_lrc.py --only 36 --show-dropped 20
    python tools/build_lrc.py
    python tools/build_lrc.py --force
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    ROOT, WORK_DIR, load_manifest, lrc_name_for, parse_episode_list,
)
from transcribe_lrc import DEFAULT_INITIAL_PROMPT, atomic_write, render_lrc, render_srt  # noqa: E402

_BOILERPLATE = [re.compile(p, re.I) for p in (
    r"中文字幕", r"字幕(由|提供|制作|组)", r"amara\.?\s*org", r"谢谢观看", r"感谢观看", r"谢谢收看",
    r"thanks?\s*for\s*watching", r"thank\s*you\s*for\s*watching", r"outro\s*music",
    r"请不吝点赞", r"订阅.{0,6}(转发|频道|点赞)", r"打赏支持", r"明镜与点点", r"^www\.", r"^https?://",
)]


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", s).lower()


# For leak detection drop words that occur naturally in the host's real speech
# (the show name, the artist name, the phrase "电台节目") from the prompt before
# comparing, otherwise real opening lines mentioning the show name look like leaks.
_PROMPT_CORE = (DEFAULT_INITIAL_PROMPT
                .replace("Silence! Radio", " ").replace("MagnivincentW", " ").replace("电台节目", " "))
_PROMPT_NORM = _norm(_PROMPT_CORE)
_PROMPT_BIGRAMS = {_PROMPT_NORM[i:i + 2] for i in range(len(_PROMPT_NORM) - 1)}
# distinctive phrases from the initial prompt that a host would not normally say
_LEAK_PHRASES = ("以下是", "普通话录音", "与嘉宾聊天", "中英文歌曲演唱", "中间穿插")


def is_prompt_leak(text: str, th: float = 0.5) -> bool:
    t = _norm(text)
    if not t:
        return False
    if any(p in t for p in _LEAK_PHRASES):
        return True
    if len(t) <= 3:
        return t in _PROMPT_NORM
    grams = [t[i:i + 2] for i in range(len(t) - 1)]
    return sum(1 for g in grams if g in _PROMPT_BIGRAMS) / len(grams) >= th


def is_boilerplate(text: str) -> bool:
    return any(p.search(text) for p in _BOILERPLATE)


def frame_range(t0: float, t1: float, hop: float, n_frames: int) -> tuple[int, int]:
    """Inclusive frame index range whose centres (i+1)*hop fall in [t0, t1]."""
    if n_frames <= 0:
        return 0, -1
    i0 = max(0, int(math.ceil(t0 / hop - 1)))
    i1 = min(n_frames - 1, int(math.floor(t1 / hop - 1)))
    if i1 < i0:  # line shorter than the hop: use the frame nearest the midpoint
        i = int(round((t0 + t1) / 2 / hop - 1))
        i = max(0, min(n_frames - 1, i))
        return i, i
    return i0, i1


def score_line(line: dict, frames: dict, hop: float) -> dict:
    sp = frames["speech"]
    i0, i1 = frame_range(float(line["start"]), float(line["end"]), hop, len(sp))
    seg = sp[i0:i1 + 1]
    mean_sp = sum(seg) / len(seg) if seg else 0.0
    sg = frames.get("singing", [])
    mu = frames.get("music", [])
    mean_sg = sum(sg[i0:i1 + 1]) / len(sg[i0:i1 + 1]) if sg else 0.0
    mean_mu = sum(mu[i0:i1 + 1]) / len(mu[i0:i1 + 1]) if mu else 0.0
    return {"mean_speech": round(mean_sp, 3), "mean_singing": round(mean_sg, 3),
            "mean_music": round(mean_mu, 3)}


def classify_line(ln: dict, sc: dict, lid: dict | None, args) -> str | None:
    """Return drop reason, or None to keep."""
    dur = float(ln["end"]) - float(ln["start"])
    if dur > args.max_line_dur:
        return "long"
    if is_prompt_leak(ln["text"], args.prompt_leak_th):
        return "prompt"
    if is_boilerplate(ln["text"]):
        return "boiler"
    if lid is not None and lid.get("lang") != "zh" and not args.keep_non_zh:
        return f"lang:{lid.get('lang')}"
    if sc["mean_singing"] >= args.singing_th and sc["mean_speech"] < 0.30:
        return "singing"
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="D3 组装最终中文口播 LRC（D2 原始行 + D1 时间轴 + D2b 语言过滤）")
    ap.add_argument("--only", help="只处理指定期号，如 36,64")
    ap.add_argument("--force", action="store_true", help="已有最终 .lrc 也重新生成")
    ap.add_argument("--out-dir", default=str(ROOT), help="最终 .lrc 输出目录（默认仓库根目录）")
    ap.add_argument("--work-dir", default=str(WORK_DIR), help="中间产物目录（默认 work/）")
    ap.add_argument("--max-line-dur", type=float, default=25.0, help="单行超过该秒数视为畸形丢弃（默认 25）")
    ap.add_argument("--prompt-leak-th", type=float, default=0.5, help="与 initial_prompt 的 bigram 重合阈值（默认 0.5）")
    ap.add_argument("--singing-th", type=float, default=0.30, help="mean singing 分数阈值（默认 0.30）")
    ap.add_argument("--keep-non-zh", action="store_true", help="调试：不按语言过滤")
    ap.add_argument("--show-dropped", type=int, default=0, help="打印前 N 条被剔除的行（调试）")
    args = ap.parse_args()

    rows = load_manifest()
    if not rows:
        sys.exit("manifest.csv 不存在或为空")
    only = parse_episode_list(args.only)
    rows = [r for r in rows if only is None or int(r["episode"]) in only]
    out_dir = Path(args.out_dir)
    work_dir = Path(args.work_dir)

    done = skipped = failed = 0
    for r in rows:
        ep = int(r["episode"])
        raw_path = work_dir / f"ep_{ep:03d}.json"
        tl_path = work_dir / f"ep_{ep:03d}.timeline.json"
        lid_path = work_dir / f"ep_{ep:03d}.lid.json"
        lrc_path = out_dir / lrc_name_for(ep)
        if lrc_path.exists() and not args.force:
            print(f"#{ep:03d} 跳过：{lrc_path.name} 已存在（--force 重做）")
            skipped += 1
            continue
        missing = [p.name for p in (raw_path, tl_path) if not p.exists()]
        if missing:
            print(f"#{ep:03d} 跳过：缺少 {', '.join(missing)}")
            failed += 1
            continue

        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        tl = json.loads(tl_path.read_text(encoding="utf-8"))
        lid_lines = []
        if lid_path.exists():
            lid_lines = json.loads(lid_path.read_text(encoding="utf-8")).get("lines", [])
        else:
            print(f"#{ep:03d} 警告：缺少 {lid_path.name}，将不做语言过滤（建议先跑 detect_lang.py）")
        hop = float(tl.get("hop", 0.48))
        frames = tl["frames"]

        kept, dropped = [], []
        for i, ln in enumerate(raw.get("lines", [])):
            sc = score_line(ln, frames, hop)
            lid = lid_lines[i] if i < len(lid_lines) else None
            reason = classify_line(ln, sc, lid, args)
            item = {"start": ln["start"], "end": ln["end"], "text": ln["text"], **sc,
                    "lang": lid.get("lang") if lid else None}
            if reason is None:
                kept.append(item)
            else:
                dropped.append({**item, "reason": reason})

        header = {"title": r["title"], "artist": r["artist"], "album": r["album"]}
        atomic_write(lrc_path, render_lrc(header, kept))
        atomic_write(work_dir / f"ep_{ep:03d}.srt", render_srt(kept))

        dur = float(raw.get("duration") or tl.get("duration") or 0.0)
        reasons = Counter(d["reason"].split(":")[0] for d in dropped)
        reason_txt = " ".join(f"{k}={v}" for k, v in reasons.most_common()) or "无"
        note = "  [无中文口播，仅输出头部]" if not kept else ""
        print(f"#{ep:03d} 原始 {len(raw.get('lines', []))} 行 -> 保留 {len(kept)} 行，剔除 {len(dropped)} 行（{reason_txt}）"
              f" | 音频 {dur / 60:.1f}min{note}")
        if args.show_dropped:
            for d in dropped[:args.show_dropped]:
                print(f"    [drop:{d['reason']}] {d['start']:8.2f} sp={d['mean_speech']:.2f} sg={d['mean_singing']:.2f} "
                      f"mu={d['mean_music']:.2f} | {d['text'][:34]}")
        done += 1

    print(f"汇总: 成功 {done}，跳过 {skipped}，失败 {failed}")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
