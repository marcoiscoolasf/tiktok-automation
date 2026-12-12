"""Tests for the post factory. Run from the project folder:

    python -m unittest discover tests -v

The video tests need ffmpeg and ffprobe on PATH and are skipped without them.
"""
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import beatslide  # noqa: E402
from dashboard.server import win_time  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def click_track(path, bpm, seconds=14.0, first=0.25, sr=22050):
    """A wav with a short click on every beat, so the beat finder has a known answer."""
    y = np.zeros(int(seconds * sr), np.float32)
    k = np.arange(400)
    click = 0.8 * np.sin(2 * np.pi * 1000 * k / sr) * np.exp(-k / 80)
    t = first
    while t < seconds - 0.05:
        i = int(t * sr)
        y[i:i + len(click)] += click[:len(y) - i]
        t += 60 / bpm
    pcm = (np.clip(y, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


class HookDayTest(unittest.TestCase):
    def test_holidays_land_on_their_date(self):
        self.assertEqual(beatslide.hook_day("how it feels during Christmas Eve >>"), ("date", (12, 24), "night"))
        self.assertEqual(beatslide.hook_day("how it feels during Christmas morning >>"), ("date", (12, 25), "morning"))
        self.assertEqual(beatslide.hook_day("how it feels during New Year’s Eve >>"), ("date", (12, 31), "night"))
        self.assertEqual(beatslide.hook_day("how it feels during Halloween >>"), ("date", (10, 31), "night"))

    def test_weekdays_and_time_of_day(self):
        self.assertEqual(beatslide.hook_day("how it feels during a Thursday game night >>"), ("weekday", 3, "night"))
        self.assertEqual(beatslide.hook_day("how it feels during a Monday morning >>"), ("weekday", 0, "morning"))
        self.assertEqual(beatslide.hook_day("how it feels during a lazy Sunday >>"), ("weekday", 6, None))

    def test_hooks_without_a_day(self):
        self.assertIsNone(beatslide.hook_day("how it feels during Christmas market season >>"))
        self.assertIsNone(beatslide.hook_day("how it feels during a 3am walk >>"))
        self.assertIsNone(beatslide.hook_day(""))


class SlotFitsTest(unittest.TestCase):
    def test_holiday_needs_its_date_and_part_of_day(self):
        want = ("date", (12, 24), "night")
        self.assertTrue(beatslide.slot_fits(datetime(2026, 12, 24, 19, 0), want, set()))
        self.assertFalse(beatslide.slot_fits(datetime(2026, 12, 24, 12, 0), want, set()))
        self.assertFalse(beatslide.slot_fits(datetime(2026, 12, 23, 19, 0), want, set()))

    def test_weekday_hooks_skip_used_days_and_holidays(self):
        thursday = datetime(2026, 12, 24, 19, 0)  # also Christmas Eve
        want = ("weekday", 3, None)
        self.assertTrue(beatslide.slot_fits(thursday, want, set()))
        self.assertFalse(beatslide.slot_fits(thursday, want, {thursday.date()}))
        self.assertFalse(beatslide.slot_fits(thursday, want, set(), holiday_days={date(2026, 12, 24)}))
        self.assertFalse(beatslide.slot_fits(datetime(2026, 12, 23, 19, 0), want, set()))


class WinTimeTest(unittest.TestCase):
    def test_reads_schtasks_times(self):
        # 12/12 reads the same day-first or month-first, so this holds on any Windows locale
        self.assertEqual(win_time("12/12/2026 9:00:00 PM"), "2026-12-12T21:00:00")
        self.assertEqual(win_time("12/12/2026 12:05:00 AM"), "2026-12-12T00:05:00")

    def test_never_and_missing(self):
        self.assertIsNone(win_time("N/A"))
        self.assertIsNone(win_time(None))
        self.assertIsNone(win_time("30/11/1999 12:00:00 AM"))  # how schtasks shows "never ran"


class RunLockTest(unittest.TestCase):
    def test_only_one_run_at_a_time(self):
        # a lock file of its own, so a real run going on in the project doesn't fail the test
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(beatslide, "ROOT", Path(tmp.name)), beatslide.run_lock() as first:
            self.assertTrue(first)
            with beatslide.run_lock() as second:
                self.assertFalse(second)
        with mock.patch.object(beatslide, "ROOT", Path(tmp.name)), beatslide.run_lock() as again:
            self.assertTrue(again)


class SlideTimesTest(unittest.TestCase):
    cfg = dict(beatslide.DEFAULT_CONFIG)

    def test_without_a_sound(self):
        ends = beatslide.slide_times(4, None, self.cfg)
        self.assertEqual(len(ends), 4)
        self.assertGreaterEqual(ends[0], self.cfg["hook_seconds"])
        steps = np.diff(ends)
        self.assertTrue(np.allclose(steps, self.cfg["slide_seconds"]))

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_cuts_land_on_the_beat(self):
        # 120 bpm sits between two whole-frame lags, where a tempo rounded to frames drifts
        for bpm, first in [(74, 0.25), (92, 0.61), (117, 0.4), (120, 0.25), (128, 0.1)]:
            with self.subTest(bpm=bpm), tempfile.TemporaryDirectory() as tmp:
                wav = Path(tmp) / "clicks.wav"
                click_track(wav, bpm=bpm, first=first)
                beatslide._BEATS.clear()
                found, _, duration = beatslide.beat_info(wav)
                self.assertAlmostEqual(found, bpm, delta=0.3)
                self.assertAlmostEqual(duration, 14.0, delta=0.1)
                ends = beatslide.slide_times(5, wav, self.cfg)
                self.assertGreaterEqual(ends[0], self.cfg["hook_seconds"])
                beat = 60 / bpm
                for t in ends:
                    beats_in = (t - first) / beat
                    self.assertLess(abs(beats_in - round(beats_in)) * beat, 0.02, f"cut at {t:.3f}s is off the beat")


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class BuildVideoTest(unittest.TestCase):
    def test_slideshow_video(self):
        cfg = beatslide.load_config()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            sources = []
            for i, color in enumerate([(40, 30, 90), (200, 120, 40), (20, 110, 90)]):
                f = tmp / f"{i}.png"
                Image.new("RGB", (900, 1200), color).save(f)
                sources.append(f)
            wav = tmp / "clicks.wav"
            click_track(wav, bpm=120)
            out = tmp / "out"
            out.mkdir()
            files = beatslide.build_slideshow_video(sources, out, "how it feels during a test >>", cfg, wav)
            self.assertEqual(files, ["video.mp4"])
            info = probe(out / "video.mp4")
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (1080, 1920))
            self.assertTrue(any(s["codec_type"] == "audio" for s in info["streams"]))
            ends = beatslide.slide_times(3, wav, cfg)
            self.assertAlmostEqual(float(info["format"]["duration"]), ends[-1] + cfg["fade_out"], delta=0.15)


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.patches = [mock.patch.object(beatslide, "STATE", tmp / "state.json"),
                        mock.patch.object(beatslide, "LOGS", tmp / "logs")]
        for p in self.patches:
            p.start()
        self.shown = []
        notify = mock.patch.object(beatslide, "notify", side_effect=lambda title, msg, cfg: self.shown.append(msg) or True)
        notify.start()
        self.patches.append(notify)
        self.cfg = dict(beatslide.DEFAULT_CONFIG)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def quiet(self, fn, *args):
        with mock.patch("sys.stdout", io.StringIO()):
            return fn(*args)

    def test_running_low_alerts_once_a_day(self):
        self.quiet(beatslide.send_alerts, [("low", "running low")], self.cfg)
        self.quiet(beatslide.send_alerts, [("low", "running low")], self.cfg)
        self.assertEqual(self.shown, ["running low"])

    def test_crashes_always_alert(self):
        self.quiet(beatslide.send_alerts, [("crash", "crashed")], self.cfg)
        self.quiet(beatslide.send_alerts, [("crash", "crashed")], self.cfg)
        self.assertEqual(self.shown, ["crashed", "crashed"])

    def test_auto_alerts_on_a_refused_video(self):
        def push(_args):
            print("  FAILED 2027-01-01_1200_test: TikTok said no")
            return 0
        with mock.patch.object(beatslide, "cmd_build"), mock.patch.object(beatslide, "cmd_push", side_effect=push), \
                mock.patch.object(beatslide, "cmd_sync"), \
                mock.patch.object(beatslide, "runway", return_value=(30, datetime(2030, 1, 1), False)):
            code = self.quiet(beatslide.cmd_auto, None)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.shown), 1)
        self.assertIn("1 video(s) failed", self.shown[0])
        self.assertIn("TikTok said no", self.shown[0])

    def test_auto_alerts_on_a_crash(self):
        with mock.patch.object(beatslide, "cmd_build", side_effect=RuntimeError("boom")):
            code = self.quiet(beatslide.cmd_auto, None)
        self.assertEqual(code, 1)
        self.assertEqual(self.shown, ["The automatic run crashed. The reason is in logs/auto.log."])
        self.assertIn("boom", (beatslide.LOGS / "auto.log").read_text(encoding="utf-8"))

    def test_auto_is_quiet_when_all_is_well(self):
        with mock.patch.object(beatslide, "cmd_build"), mock.patch.object(beatslide, "cmd_push", return_value=0), \
                mock.patch.object(beatslide, "cmd_sync"), \
                mock.patch.object(beatslide, "runway", return_value=(30, datetime(2030, 1, 1), False)):
            self.quiet(beatslide.cmd_auto, None)
        self.assertEqual(self.shown, [])


if __name__ == "__main__":
    unittest.main()
