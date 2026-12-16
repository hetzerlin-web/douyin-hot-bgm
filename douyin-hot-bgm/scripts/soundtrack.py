#!/usr/bin/env python3
"""Locate accents in a local recording and mix the chosen excerpt into a picture lock."""
import argparse
from array import array
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def ffmpeg_path():
    location = os.getenv("FFMPEG_BINARY") or os.getenv("IMAGEIO_FFMPEG_EXE") or shutil.which("ffmpeg")
    if location:
        return location
    local = Path(__file__).with_name("ffmpeg.local.txt")
    if local.is_file():
        exe = Path(local.read_text(encoding="utf-8-sig").strip())
        if exe.is_absolute() and exe.is_file() and exe.name.lower() in ("ffmpeg", "ffmpeg.exe"):
            return str(exe)
    try:
        import imageio_ffmpeg
    except ImportError:
        raise ValueError("找不到 FFmpeg。设置 FFMPEG_BINARY 为本机可执行文件的路径，或用现有剪辑工具。") from None
    return imageio_ffmpeg.get_ffmpeg_exe()


def run(ff, *args):
    command = [ff, "-nostdin", "-hide_banner", "-nostats", "-n", *map(str, args)]
    process = subprocess.run(command, capture_output=True)
    log = process.stderr.decode("utf-8", "replace").replace("\r", "\n")
    if process.returncode:
        raise ValueError(log[-1300:].strip() or "FFmpeg 执行失败")
    return process.stdout, log


def file_path(path):
    value = Path(path).expanduser().resolve(strict=True)
    if not value.is_file():
        raise ValueError(f"输入应为本地文件 {path}")
    return value


def video_info(ff, path):
    # ffprobe is optional, including on systems that use imageio-ffmpeg.
    resolved = shutil.which(str(ff)) or str(ff)
    probe = Path(resolved).with_name("ffprobe" + (".exe" if os.name == "nt" else ""))
    if probe.is_file():
        cmd = [str(probe.resolve()), "-v", "error", "-show_entries",
               "stream=codec_type,duration,start_time:format=duration", "-of", "json", str(path)]
        info = json.loads(subprocess.check_output(cmd, stderr=subprocess.PIPE))
        videos = [s for s in info["streams"] if s["codec_type"] == "video"]
        audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
        if not videos:
            raise ValueError("没有视频流")
        length = float(videos[0].get("duration") or info["format"]["duration"])
        if audio and abs(float(audio[0].get("start_time", 0)) - float(videos[0].get("start_time", 0))) > 0.05:
            raise ValueError("原片音画起点不一致，请先在剪辑时间线确认同步")
        return length, len(audio)
    _, log = run(ff, "-i", path, "-map", "0:v:0", "-t", "0", "-c:v", "copy", "-f", "null", "-")
    log = log.split("Stream mapping:", 1)[0]
    duration = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", log)
    if not duration:
        raise ValueError("未识别视频时长，请用剪辑器查看")
    h, m, s = map(float, duration.groups())
    return 3600 * h + 60 * m + s, len(re.findall(r"Stream #[^\n]*?: Audio:", log))


def envelope(raw):
    """Two-band onset proxy, one value per 10 ms. No synthetic beat grid."""
    pcm = array("h")
    pcm.frombytes(raw)
    if sys.byteorder != "little":
        pcm.byteswap()
    power, hits = [], []
    prev, slow, fast = 0, 0.0, 0.0
    for i in range(0, len(pcm) - 79, 80):
        frame = pcm[i:i+80]
        rms = math.sqrt(sum(x * x for x in frame) / 80)
        high = (abs(frame[0] - prev) + sum(abs(a-b) for a, b in zip(frame, frame[1:]))) / 80
        prev = frame[-1]
        power.append(rms)
        low, hi = math.sqrt(rms), math.sqrt(high)
        hits.append(max(0, low - slow * 1.12) + 0.75 * max(0, hi - fast * 1.15))
        slow, fast = 0.76 * slow + 0.24 * low, 0.76 * fast + 0.24 * hi
    return power, hits


def accents(hits):
    if not hits or max(hits) == 0:
        return []
    threshold = max(sum(hits) * 2 / len(hits), max(hits) * 0.11)
    return [i for i, x in enumerate(hits)
            if x > threshold and x == max(hits[max(0, i-9):i+10])
            and (not i or x > hits[i-1])]


def tempo(hits):
    """Report a pulse only if the excerpt supports repeated, stable transients."""
    peaks = accents(hits)
    if len(peaks) < 6 or len(hits) < 400:
        return None
    energy = sum(v*v for v in hits)
    def score(lag):
        return sum(a*b for a, b in zip(hits, hits[lag:])) / energy
    scores = {lag: score(lag) for lag in range(32, 102)}
    best = max(range(33, 101), key=scores.get)
    center = scores[best]
    if center < 0.24 or center < 1.65 * sum(scores.values()) / len(scores):
        return None
    left, right = scores[best-1], scores[best+1]
    divisor = 2 * (2 * center - left - right)
    shift = min(0.5, max(-0.5, (right-left) / divisor)) if divisor > 0 else 0
    return round(6000 / (best + shift), 1)


def windows(power, hits, length, anchor, fixed, cuts):
    n = len(hits)
    width = round(length * 100)
    if width < 1 or width > n + 1 or length > 600:
        raise ValueError("选段超过实际音源长度，缩短用量或另选版本")
    if fixed is not None and round(fixed * 100) + width > n + 1:
        raise ValueError("指定入点后的音乐长度不足")
    pivot = round(anchor * 100)
    if pivot >= width:
        raise ValueError("目标重音太靠近片尾，请给它留出余量")
    peaks = accents(hits)
    if fixed is not None:
        starts = [round(fixed*100)]
    else:
        starts = [p - pivot for p in peaks if 0 <= p - pivot <= n - width]
        if not starts:
            starts = [0]

    def strength(start):
        k = start + pivot
        score = hits[k] if k < n else 0
        for c in cuts:
            t = start + round(c*100)
            score += max(hits[max(t-6, 0):t+7], default=0) / max(1, len(cuts))
        return score

    selected, results = [], []
    for start in sorted(starts, key=strength, reverse=True):
        if any(abs(start - other) < min(600, width / 2) for other in selected):
            continue
        stop = start + width
        sample = power[start:stop]
        if not sample or max(sample) < 20:
            continue
        selected.append(start)
        excerpt = [p for p in peaks if start <= p < stop]
        notable = []
        for p in sorted(excerpt, key=hits.__getitem__, reverse=True):
            if all(abs(p - other) >= 20 for other in notable):
                notable.append(p)
            if len(notable) == 32:
                break
        near = []
        for c in cuts:
            t = start + round(c * 100)
            p = min(excerpt, key=lambda p: abs(t-p), default=None)
            near.append({"cut_s": c, "near_accent_s": (p-start)/100
                         if p is not None and abs(p-t) <= 15 else None})
        results.append({
            "source_in_s": start/100, "source_out_s": stop/100,
            "anchor_accent_s": pivot/100 if start + pivot in excerpt else None,
            "pulse_bpm_estimate": tempo(hits[start:stop]),
            "accent_offsets_s": [(p - start)/100 for p in sorted(notable)],
            "cuts": near,
        })
        if len(results) == 3:
            break
    if not results:
        raise ValueError("选段接近静音，请试听或更换音源")
    return results


def analyze(ff, args):
    if args.anchor >= args.length or any(c >= args.length for c in args.cuts):
        raise ValueError("重音目标和切点都应在选段内")
    raw, _ = run(ff, "-v", "error", "-i", file_path(args.music), "-map", "0:a:0",
                 "-t", "600", "-ac", "1", "-ar", "8000", "-f", "s16le", "pipe:1")
    power, hits = envelope(raw)
    return {
        "analyzed_s": len(raw) / 16000,
        "notice": "分析前 600 秒内的瞬态。偏移从选段起算，BPM 可能为半速或倍速，须试听确认。",
        "windows": windows(power, hits, args.length, args.anchor, args.start, args.cuts),
    }


def measure(ff, path, start, length):
    # Read decoded length too: container durations often include cover art or padding.
    # Trim *before* ebur128. A muxer-side -t alone measures audio beyond the cut.
    _, log = run(ff, "-ss", start, "-i", path, "-map", "0:a:0",
                 "-af", f"atrim=duration={length},asetpts=PTS-STARTPTS,ebur128=peak=true:framelog=verbose",
                 "-f", "null", "-")
    value = re.findall(r"I:\s*(-?[\d.]+) LUFS", log)
    peak = re.findall(r"Peak:\s*(-?[\d.]+) dBFS", log)
    elapsed = re.findall(r"time=(\d+):(\d+):([\d.]+)", log)
    if not elapsed or not value:
        raise ValueError("选段未解码出有效音频，检查入点、长度和音轨")
    h, m, s = map(float, elapsed[-1])
    return float(value[-1]), float(peak[-1]) if peak else None, h*3600 + m*60 + s


def mix(ff, args):
    video, music = file_path(args.video), file_path(args.music)
    out = Path(args.output).expanduser().absolute()
    if out.suffix.lower() != ".mp4" or out.exists() or out.is_symlink():
        raise ValueError("请指定尚不存在的 .mp4 输出文件，保留原件")
    duration, channels = video_info(ff, video)
    if channels > 1 and args.mode != "music":
        raise ValueError("原片含多条音轨，请先在时间线选定并合并要保留的原声")
    keep = bool(channels and args.mode != "music")
    length = args.length if args.length is not None else duration - args.at
    if length < 0.5 or args.at + length > duration + 0.01:
        raise ValueError("配乐范围需在画面内，至少 0.5 秒")
    loudness, _, actual = measure(ff, music, args.start, length)
    if actual < length - 0.04:
        raise ValueError(f"音源从入点起仅约 {actual:.2f} 秒，改用 --length 明确缩短或另选片段")
    if loudness <= -65:
        raise ValueError("音乐接近静音，确认文件或入点")
    original = measure(ff, video, 0, duration)[0] if keep else None
    speech = keep and args.mode == "speech" and original > -60
    if args.lufs is not None:
        target = args.lufs
    elif speech:
        target = min(-24, original - 9)
    else:
        target = -20 if keep and original > -60 else -16
    gain = min(18, target-loudness)
    audio = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    bed = (f"[1:a:0]atrim=duration={length},asetpts=PTS-STARTPTS,{audio},volume={gain:.3f}dB,"
           f"afade=t=in:d={min(0.04, length/6)},afade=t=out:st={length-min(0.45, length/4)}:"
           f"d={min(0.45, length/4)},adelay={round(1000*args.at)}:all=1,"
           f"apad,atrim=duration={duration}")
    graph = [bed + "[bed]"]
    if keep:
        voice = f"[0:a:0]{audio},apad,atrim=duration={duration}"
        if speech:
            graph += [voice + ",asplit=2[orig][key]",
                      "[bed][key]sidechaincompress=threshold=0.03:ratio=3:attack=12:release=330[duck]"]
        else:
            graph += [voice + "[orig]"]
        source = "[orig]" + ("[duck]" if speech else "[bed]") + "amix=inputs=2:duration=first:normalize=0,"
    else:
        source = "[bed]"
    graph.append(source + "alimiter=limit=0.79:level=0:latency=1[out]")
    run(ff, "-v", "error", "-i", video, "-ss", args.start, "-i", music,
        "-filter_complex", ";".join(graph), "-map", "0:v:0", "-map", "[out]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out)
    final_duration, audio_tracks = video_info(ff, out)
    integrated, peak, decoded = measure(ff, out, 0, duration)
    if abs(final_duration-duration) > 0.05 or audio_tracks != 1 or decoded < duration-0.06 or integrated <= -65:
        raise ValueError(f"导出时长或音轨异常，请检查 {out}")
    return {"output": str(out), "video_s": final_duration, "original_kept": keep,
            "ducking": speech, "original_lufs": original, "music_in_s": args.start,
            "music_out_s": round(args.start+length, 4), "timeline_in_s": args.at,
            "music_gain_db": round(gain, 2), "mix_lufs": integrated, "true_peak_dbtp": peak}


def seconds(value):
    n = float(value)
    if not math.isfinite(n) or n < 0:
        raise argparse.ArgumentTypeError("时间必须是非负秒数")
    return n


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", help="FFmpeg 可执行文件路径")
    modes = parser.add_subparsers(dest="action", required=True)
    a = modes.add_parser("analyze", help="对齐实际音源和关键画面，最多输出三个入点")
    a.add_argument("music")
    a.add_argument("--length", type=seconds, required=True, help="选段时长，秒")
    a.add_argument("--anchor", type=seconds, default=0, help="最重要画面相对音乐入点的秒数")
    a.add_argument("--cuts", nargs="+", type=seconds, default=[], help="其他画面切点，秒")
    a.add_argument("--start", type=seconds, help="指定音乐文件内的入点，只分析这一段")
    m = modes.add_parser("mix", help="为定剪 MP4 混音，保留源文件")
    m.add_argument("video")
    m.add_argument("music")
    m.add_argument("output")
    m.add_argument("--start", type=seconds, required=True, help="音乐文件内的入点，秒")
    m.add_argument("--at", type=seconds, default=0, help="时间线上开始放音乐的位置，秒")
    m.add_argument("--length", type=seconds, help="默认到片尾")
    m.add_argument("--mode", choices=["speech", "ambient", "music"], default="speech",
                   help="speech 原声触发避让，ambient 保留环境音，music 移除原声")
    m.add_argument("--lufs", type=float, help="混入前选段的目标响度，-55 至 -12")
    args = parser.parse_args()
    if args.action == "mix" and args.lufs is not None and not -55 <= args.lufs <= -12:
        parser.error("响度超出范围")
    try:
        result = (analyze if args.action == "analyze" else mix)(args.ffmpeg or ffmpeg_path(), args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, RuntimeError) as exc:
        print("未完成", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
