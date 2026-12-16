"""Offline regression tests. FFmpeg cases use temporary calibration signals only."""
import json
import math
import subprocess
import sys
import tempfile
import unittest
import wave
from array import array
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "douyin-hot-bgm" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import charts
import soundtrack as sound


def chart(at, titles):
    rows = [f"| {i} | [{name}](https://www.douyin.com/search/xx) | 100 |"
            for i, name in enumerate(titles, 1)]
    return (f"# 抖音音乐榜\n共 {len(titles)} 条，读取于 {at:%Y 年 %m 月 %d 日 %H:%M}（北京时间）"
            + "\n## 榜单\n" + "\n".join(rows))


class ChartTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 3, 10, 30, tzinfo=charts.CST)

    def test_window_and_invalid_dates(self):
        for age in [-1, 7, 30]:
            with self.assertRaises(ValueError):
                charts.parse(chart(self.now - timedelta(days=age), ["a"]), self.now, 7)
        for age in [0, 6]:
            time = self.now - timedelta(days=age)
            self.assertEqual(charts.parse(chart(time, ["a"]), self.now, 7), (time, ["a"]))
        with self.assertRaises(ValueError):
            charts.parse(chart(self.now, ["a"]), self.now, 7, self.now.date() - timedelta(days=1))

    def test_reject_incomplete_or_unrelated_data(self):
        for text in ["<html>登录</html>", chart(self.now, []),
                     chart(self.now, ["1", "2"]).splitlines()[:-1],
                     chart(self.now, ["a"]).replace("音乐榜", "热搜榜")]:
            with self.assertRaises(ValueError):
                charts.parse("\n".join(text) if isinstance(text, list) else text, self.now, 7)

    def test_separate_editions_preserve_ambiguous_titles(self):
        today = ["同名", "同名（剪辑版2）", "同名", "同名 (Remix)"]
        prior = ["同名(剪辑版2)", "同名(剪辑版1)"]
        raw = [(self.now, today, "a"), (self.now-timedelta(days=1), prior, "b")]
        tracks = charts.aggregate(raw, {})
        self.assertEqual(len(tracks), 4)
        self.assertEqual([t["ranks"] for t in tracks], [[[1, 3], None], [2, 1], [4, None], [None, 2]])
        self.assertIn("%28Remix%29", tracks[2]["search"])

    def test_saved_chart_cli_and_scoped_local_leads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            today = datetime.now(charts.CST)
            library = root / "样本 音乐"
            library.mkdir()
            song = library / "艺人 - 同名（纯音版）.WAV"
            song.touch()
            (root / "同名.mp3").touch()
            md = root / "chart.md"
            md.write_text(chart(today, ["同名", "同名(纯音版)"]), encoding="utf-8-sig")
            cmd = [sys.executable, "-B", str(SCRIPTS/"charts.py"), "--library", str(library),
                   "--snapshot", str(md), "--snapshot", str(md), "--json"]
            data = json.loads(subprocess.check_output(cmd))
            self.assertEqual(len(data["snapshots"]), 1)
            self.assertEqual(data["tracks"][0]["local_leads"], [])
            self.assertEqual(data["tracks"][1]["local_leads"], [str(song)])
            self.assertTrue(data["warnings"])

    def test_partial_network_failure_keeps_other_days(self):
        with patch.object(charts, "fetch", side_effect=lambda x, *_: self.fake_fetch(x)):
            snapshots, warnings = charts.collect([0, 1, 2], self.now, 7)
        self.assertEqual(len(warnings), 1)
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0][0], self.now)

    def fake_fetch(self, days):
        if days == 1:
            raise TimeoutError("offline")
        return self.now-timedelta(days=days), ["a"], str(days)


class TimingTest(unittest.TestCase):
    def test_measured_pulses_and_cut_offsets(self):
        # A train of diagnostic impulses 0.5s apart, starting 0.17s into the file.
        data = array("h", [0]) * (8000*24)
        for i in range(1360, len(data), 4000):
            data[i] = 22000
        if sys.byteorder == "big":
            data.byteswap()
        power, hits = sound.envelope(data.tobytes())
        windows = sound.windows(power, hits, 12, 3.2, None, [4.2, 5.45])
        for w in windows:
            self.assertAlmostEqual((w["source_in_s"] + 3.2) % 0.5, 0.17, places=3)
            self.assertAlmostEqual(w["pulse_bpm_estimate"], 120, delta=0.5)
            self.assertEqual(w["cuts"][0]["near_accent_s"], 4.2)
            self.assertIsNone(w["cuts"][1]["near_accent_s"])
            self.assertLessEqual(w["source_out_s"], 24)

    def test_no_invented_tempo_or_overrun(self):
        self.assertIsNone(sound.tempo([0]*500))
        result = sound.windows([100]*500, [0]*500, 4, 0.5, 1, [])
        self.assertIsNone(result[0]["anchor_accent_s"])
        self.assertEqual(result[0]["accent_offsets_s"], [])
        for power, length, fixed in [([0]*500, 4, 0), ([500]*500, 4, 3), ([500]*500, 7, None)]:
            with self.assertRaises(ValueError):
                sound.windows(power, [0]*500, length, 0, fixed, [])


def signal(path, frequency, active):
    samples = array("h", (round(8500*math.sin(2*math.pi*frequency*i/16000)) if active(i/16000) else 0
                          for i in range(16000*6)))
    if sys.byteorder == "big":
        samples.byteswap()
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(samples.tobytes())


class MixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.ff = sound.ffmpeg_path()
        except ValueError as e:
            raise unittest.SkipTest(str(e))
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.voice, cls.bed = cls.root/"原声.wav", cls.root/"校准音.wav"
        signal(cls.voice, 800, lambda t: 1.5 <= t < 3.5)
        signal(cls.bed, 250, lambda t: True)
        cls.no_audio = cls.root / "无声.mp4"
        cls.video = cls.root / "测试 视频.mp4"
        sound.run(cls.ff, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=128x72:r=25:d=6",
                  "-c:v", "mpeg4", cls.no_audio)
        sound.run(cls.ff, "-v", "error", "-i", cls.no_audio, "-i", cls.voice,
                  "-c:v", "copy", "-c:a", "aac", cls.video)

    def mix(self, src, out, *args, fail=False):
        cmd = [sys.executable, "-B", str(SCRIPTS/"soundtrack.py"), "--ffmpeg", self.ff,
               "mix", src, self.bed, out, "--start", "0", *args]
        test = subprocess.run(cmd, capture_output=True)
        if fail:
            self.assertNotEqual(test.returncode, 0)
            return
        self.assertEqual(test.returncode, 0, test.stderr.decode("utf-8", "replace"))
        return json.loads(test.stdout)

    def test_speech_ducking_and_video_stream(self):
        path = self.root / "speech.mp4"
        info = self.mix(self.video, path)
        self.assertTrue(info["ducking"] and info["original_kept"])
        self.assertAlmostEqual(info["video_s"], 6, delta=0.04)
        self.assertLess(info["true_peak_dbtp"], -0.1)
        def digest(p):
            return sound.run(self.ff, "-v", "error", "-i", p, "-map", "0:v:0",
                             "-c", "copy", "-f", "md5", "-")[0]
        self.assertEqual(digest(path), digest(self.video))
        raw, _ = sound.run(self.ff, "-v", "error", "-i", path, "-map", "0:a:0",
                           "-ac", "1", "-ar", "8000", "-f", "s16le", "-")
        samples = array("h")
        samples.frombytes(raw)
        if sys.byteorder == "big":
            samples.byteswap()
        def power(start, hz):
            lo = int(start*8000)
            a = [x for x in samples[lo:lo+3200]]
            return math.hypot(*(sum(v*f(2*math.pi*i*hz/8000) for i, v in enumerate(a))
                                for f in (math.sin, math.cos))) / len(a)
        self.assertGreater(power(0.5, 250), power(2.5, 250)*1.5)
        self.assertGreater(power(4.8, 250), power(2.5, 250)*1.5)
        self.assertGreater(power(2.5, 800), power(2.5, 250)*3)

    def test_delayed_bed_without_original(self):
        path = self.root / "delayed.mp4"
        info = self.mix(self.no_audio, path, "--at", "1", "--length", "3")
        self.assertFalse(info["ducking"] or info["original_kept"])
        self.assertLess(sound.measure(self.ff, path, 0, 0.94)[0], -60)
        self.assertGreater(sound.measure(self.ff, path, 1.5, 1)[0], -25)
        self.assertLess(sound.measure(self.ff, path, 4.2, 1)[0], -60)

    def test_ambient_and_music_only_modes(self):
        for mode in ("ambient", "music"):
            info = self.mix(self.video, self.root / f"{mode}.mp4", "--mode", mode)
            self.assertEqual(info["original_kept"], mode == "ambient")
            self.assertFalse(info["ducking"])

    def test_no_overwrite_or_auto_loop(self):
        collision = self.root / "exists.mp4"
        collision.write_bytes(b"keep me")
        self.mix(self.video, collision, fail=True)
        self.assertEqual(collision.read_bytes(), b"keep me")
        too_short = self.root / "short.mp4"
        self.mix(self.video, too_short, "--start", "4", fail=True)
        self.assertFalse(too_short.exists())

    def test_ffmpeg_only_metadata_fallback(self):
        with patch.object(Path, "is_file", return_value=False):
            self.assertEqual(sound.video_info(self.ff, self.video), (6, 1))
            self.assertEqual(sound.video_info(self.ff, self.no_audio), (6, 0))


if __name__ == "__main__":
    unittest.main()
