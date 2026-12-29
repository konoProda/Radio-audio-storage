"""Fill manifest.csv `date` column from the uploader's Bilibili video publish dates.

Data source: Bilibili web search API (x/web-interface/search/type) with buvid cookies,
filtered to the uploader MID 419578689 (Magnivincentw).  The space video-list API is
behind WBI risk control on this network; the search API works and returns every upload
(title, pubdate, bvid, duration) when paginated across a few keywords.

Matching: parse the episode number out of the video title (old naming
【6861 Radio】金融DJ电台第…期 and new naming 【Silence! Radio】#NNN), then sanity-check
the video duration against the local audio (<= 2 s difference).
Date written = publish date (pubdate, Beijing time) as YYYY-MM-DD.

Usage:
    python tools/fetch_dates.py            # dry run: fetch and show matches
    python tools/fetch_dates.py --write    # also write dates into manifest.csv
"""
from __future__ import annotations

import argparse
import datetime
import html
import http.cookiejar
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from radio_common import (  # noqa: E402
    ROOT, WORK_DIR, cn_to_int, load_manifest, resolve_audio, save_manifest,
)

MID = 419578689
KEYWORDS = ["Silence! Radio", "6861 Radio", "金融DJ电台", "Magnivincentw"]
CACHE = WORK_DIR / "bili_search_all.json"
BJ = datetime.timezone(datetime.timedelta(hours=8))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

_RE_6861 = re.compile(r"金融DJ电台第?([零〇一二两三四五六七八九十百]+)期")
_RE_SILENCE = re.compile(r"【Silence!\s*Radio】\s*#(\d+)")


def _fetch_all() -> list[dict]:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def jget(url: str) -> dict:
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Referer": "https://search.bilibili.com/",
            "Accept": "application/json",
        })
        return json.load(opener.open(req, timeout=20))

    spi = json.load(opener.open(urllib.request.Request(
        "https://api.bilibili.com/x/frontend/finger/spi",
        headers={"User-Agent": UA}), timeout=20))["data"]
    for name, val in (("buvid3", spi["b_3"]), ("buvid4", spi["b_4"]),
                      ("b_nut", str(int(time.time())))):
        cj.set_cookie(http.cookiejar.Cookie(
            0, name, val, None, False, ".bilibili.com", True, False, "/", True, False, None, False, None, None, {}))

    found: dict[str, dict] = {}
    for kw in KEYWORDS:
        page = 1
        while page <= 10:
            url = ("https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword="
                   + urllib.parse.quote(kw) + f"&order=pubdate&page={page}")
            try:
                d = jget(url)
            except Exception as e:  # network hiccup: stop this keyword
                print(f"[warn] 搜索 '{kw}' 第 {page} 页失败: {e}")
                break
            if d.get("code") != 0:
                print(f"[warn] 搜索 '{kw}' 第 {page} 页返回 code={d.get('code')} {d.get('message')}")
                break
            data = d.get("data") or {}
            res = data.get("result") or []
            for r in res:
                if r.get("mid") == MID:
                    title = re.sub(r"</?em[^>]*>", "", r.get("title", "")).strip()
                    found[r["bvid"]] = {
                        "bvid": r["bvid"], "title": html.unescape(title),
                        "pubdate": r.get("pubdate"), "duration": r.get("duration"),
                        "mid": r.get("mid"),
                    }
            if page >= (data.get("numPages") or 1) or not res:
                break
            page += 1
            time.sleep(1.2)
        time.sleep(1.2)
    return sorted(found.values(), key=lambda x: x["pubdate"])


def _parse_episode(title: str) -> int | None:
    m = _RE_6861.search(title)
    if m:
        return cn_to_int(m.group(1))
    m = _RE_SILENCE.search(title)
    if m:
        return int(m.group(1))
    return None


def _dur_seconds(s: str | None) -> int | None:
    if not s:
        return None
    parts = [p for p in str(s).split(":") if p != ""]
    try:
        secs = 0
        for p in parts:
            secs = secs * 60 + int(p)
        return secs
    except ValueError:
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description="从 B 站搜索接口抓取投稿发布时间写入 manifest.csv 的 date 列")
    ap.add_argument("--write", action="store_true", help="写入 manifest.csv（不加则只预览）")
    ap.add_argument("--offline", action="store_true", help="使用 work/bili_search_all.json 缓存，不联网")
    args = ap.parse_args()

    if args.offline and CACHE.exists():
        videos = json.loads(CACHE.read_text(encoding="utf-8"))
        print(f"使用缓存 {CACHE}")
    else:
        print("正在从 B 站搜索接口抓取投稿列表（4 个关键词翻页，约 1 分钟）...")
        videos = _fetch_all()
        WORK_DIR.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps(videos, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"共获取 UP 主(mid={MID}) 视频 {len(videos)} 个")

    by_ep: dict[int, dict] = {}
    for v in videos:
        ep = _parse_episode(v["title"])
        if ep is not None:
            by_ep.setdefault(ep, v)

    from mutagen.mp4 import MP4
    rows = load_manifest()
    matches, problems = [], []
    print(f"\n{'期号':<6}{'B站发布时间':<18}{'BV号':<14}{'时长核对':<10}B站标题")
    print("-" * 100)
    for r in rows:
        ep = int(r["episode"])
        v = by_ep.get(ep)
        if v is None:
            problems.append(f"#{ep:03d}: B站未匹配到视频")
            print(f"#{ep:03d}  -- 未匹配")
            continue
        local = MP4(str(resolve_audio(r))).info.length
        api_s = _dur_seconds(v["duration"])
        dur_ok = api_s is not None and abs(api_s - round(local)) <= 2
        dt = datetime.datetime.fromtimestamp(v["pubdate"], BJ)
        date = dt.strftime("%Y-%m-%d")
        check = "OK" if dur_ok else f"差异!(本地{local:.0f}s 视频{api_s}s)"
        print(f"#{ep:03d}  {date:<18}{v['bvid']:<14}{check:<10}{v['title']}")
        if not dur_ok:
            problems.append(f"#{ep:03d}: 时长不符，未采用（本地 {local:.0f}s, 视频 {api_s}s）")
            continue
        r["date"] = date
        matches.append({"episode": ep, "date": date, "bvid": v["bvid"], "title": v["title"],
                        "pubdate": v["pubdate"], "local_dur": round(local, 2), "api_dur": api_s})

    WORK_DIR.mkdir(exist_ok=True)
    (WORK_DIR / "bili_matches.json").write_text(
        json.dumps(matches, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n匹配 {len(matches)}/{len(rows)} 期" + (f"；问题 {len(problems)} 条:" if problems else ""))
    for p in problems:
        print("  -", p)
    if args.write:
        save_manifest(rows)
        print(f"已写入 manifest.csv 的 date 列（{len(matches)} 期）")
    else:
        print("预览模式：未写入 manifest.csv（加 --write 写入）")


if __name__ == "__main__":
    main()
