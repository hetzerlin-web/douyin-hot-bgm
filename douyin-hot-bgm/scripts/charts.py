#!/usr/bin/env python3
"""Read public, dated Douyin music chart snapshots. No audio or login required."""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from urllib.parse import quote
from urllib.request import urlopen


CST = timezone(timedelta(hours=8))
BASE = "https://dataxapi.com/zh/tools/hot-search/douyin/music"
SEARCH = "https://www.douyin.com/search/"
STAMP = re.compile(
    r"读取于\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*"
    r"(\d{1,2}):(\d{2})\s*[（(]北京时间[）)]"
)
ROW = re.compile(r"^\|\s*(\d+)\s*\|\s*\[(.+?)\]\(https://www\.douyin\.com/search/[^|]+\)\s*\|")
AUDIO = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".opus", ".ogg", ".aif", ".aiff"}


def key(text):
    # Speed/cover/remix/edition descriptors are part of the identity.
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def parse(text, now, days, expected=None):
    header = text.split("## 榜单", 1)[0][:800]
    stamp = STAMP.search(header)
    if not header.lstrip("\ufeff").startswith("# 抖音音乐榜") or not stamp:
        raise ValueError("未找到抖音音乐榜或北京时间")
    time = datetime(*map(int, stamp.groups()), tzinfo=CST)
    age = (now.date() - time.date()).days
    if not 0 <= age < days or time > now + timedelta(minutes=5):
        raise ValueError(f"榜单时间超出范围 {time.isoformat()}")
    if expected is not None and expected != time.date():
        raise ValueError("归档日期与实际榜单不符")
    rows = []
    for line in text.splitlines():
        match = ROW.match(line)
        if match:
            rank, title = match.groups()
            title = title.strip()
            if not title or len(title) > 250 or int(rank) != len(rows) + 1:
                raise ValueError("标题为空、过长或排名不连续")
            rows.append(title)
    count = re.search(r"(?:共|读取的)\s*(\d+)\s*条", header)
    if not rows or (count and int(count[1]) != len(rows)):
        raise ValueError("榜单为空或条目缺失")
    return time, rows


def fetch(item, now, days):
    if isinstance(item, Path):
        return (*parse(item.read_text(encoding="utf-8-sig"), now, days), str(item))
    page = BASE if item is None else f"{BASE}/{item.isoformat()}"
    with urlopen(page + ".md", timeout=10) as response:
        data = response.read(512001)
        if len(data) > 512000:
            raise ValueError("响应过大")
    return (*parse(data.decode("utf-8-sig"), now, days, item), page + "/")


def collect(items, now, days):
    dates, warnings = {}, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(fetch, x, now, days): x for x in items}
        for job, item in jobs.items():
            try:
                time, rows, source = job.result()
            except (OSError, ValueError, EOFError, HTTPException) as exc:
                warnings.append(f"{item or '最新页'} 获取失败，{exc}")
                continue
            day = time.date()
            if day not in dates or time > dates[day][0]:
                dates[day] = time, rows, source
    return [dates[d] for d in sorted(dates, reverse=True)], warnings


def index_library(folders, warnings):
    titles = {}
    for root in folders:
        root = root.expanduser()
        if not root.is_dir():
            warnings.append(f"曲库目录不可用 {root}")
            continue
        for folder, _, names in os.walk(root, followlinks=False):
            for name in names:
                f = Path(folder) / name
                if f.suffix.lower() not in AUDIO or f.is_symlink():
                    continue
                # A filename only gives a lead; never auto-authorize it.
                variants = [f.stem]
                if " - " in f.stem:
                    variants += [f.stem.split(" - ", 1)[1], f.stem.rsplit(" - ", 1)[0]]
                for variant in variants:
                    titles.setdefault(key(variant), set()).add(str(f))
    return titles


def aggregate(snapshots, library):
    tracks = {}
    for i, (_, rows, _) in enumerate(snapshots):
        for rank, title in enumerate(rows, 1):
            token = key(title)
            if token not in tracks:
                tracks[token] = {
                    "title": title, "ranks": [None] * len(snapshots),
                    "search": SEARCH + quote(title, safe=""),
                    "local_leads": sorted(library.get(token, [])),
                }
            ranks = tracks[token]["ranks"]
            if ranks[i] is None:
                ranks[i] = rank
            else:
                # Multiple recordings may share a title. Keep all positions.
                ranks[i] = ([ranks[i]] if isinstance(ranks[i], int) else ranks[i]) + [rank]
    return list(tracks.values())


def report(now, days, snapshots, warnings, tracks):
    return {
        "checked_at": now.isoformat(timespec="minutes"), "days": days,
        "source": "DataXAPI 抖音音乐榜（第三方记录）",
        "snapshots": [{"time": t.isoformat(timespec="minutes"), "url": link, "count": len(rows)}
                      for t, rows, link in snapshots],
        "warnings": warnings, "tracks": tracks,
    }


def show(result):
    print(result["source"], "· 北京时间，按列从新到旧，- 表示当日未见")
    for row in result["snapshots"]:
        print(row["time"][:16].replace("T", " "), row["count"], row["url"])
    print("标题只作检索线索，艺人、版本、使用范围和实际听感需要另行核实。")
    for track in result["tracks"]:
        print(" ".join(str(i or "-") for i in track["ranks"]), " ", track["title"])
        for f in track["local_leads"]:
            print("  文件名匹配待核对", f)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--days", type=int, default=7, choices=range(1, 31),
                     help="北京时间，含今天共几天，默认 7")
    cli.add_argument("--snapshot", type=Path, action="append",
                     help="读取已保存的 DataXAPI .md，可重复，完全离线")
    cli.add_argument("--library", type=Path, action="append", default=[],
                     help="只在给定的本地音乐目录找同名文件，可重复")
    cli.add_argument("--json", action="store_true", help="在标准输出给出 JSON 和抖音搜索链接")
    args = cli.parse_args()
    now = datetime.now(CST)
    items = args.snapshot or [None] + [now.date() - timedelta(days=i) for i in range(1, args.days)]
    snaps, warnings = collect(items, now, args.days)
    if len(snaps) < args.days:
        warnings.append(f"近 {args.days} 天只取得 {len(snaps)} 天，缺失日期不能当作落榜")
    if snaps and snaps[0][0].date() != now.date():
        warnings.append("未取得今天的榜单，请用最新实际日期标注")
    library = index_library(args.library, warnings) if snaps else {}
    result = report(now, args.days, snaps, warnings, aggregate(snaps, library))
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for warning in warnings:
            print("注意", warning, file=sys.stderr)
        if snaps:
            show(result)
    if not snaps:
        print("缺少时段内可核实的榜单，请改用网页搜索或用户提供的带日期榜单。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
