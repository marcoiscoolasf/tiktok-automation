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

import autopost  # noqa: E402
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
        self.assertEqual(autopost.hook_day("how it feels during Christmas Eve >>"), ("date", (12, 24), "night"))
        self.assertEqual(autopost.hook_day("how it feels during Christmas morning >>"), ("date", (12, 25), "morning"))
        self.assertEqual(autopost.hook_day("how it feels during New Year’s Eve >>"), ("date", (12, 31), "night"))
        self.assertEqual(autopost.hook_day("how it feels during Halloween >>"), ("date", (10, 31), "night"))

    def test_weekdays_and_time_of_day(self):
        self.assertEqual(autopost.hook_day("how it feels during a Thursday game night >>"), ("weekday", 3, "night"))
        self.assertEqual(autopost.hook_day("how it feels during a Monday morning >>"), ("weekday", 0, "morning"))
        self.assertEqual(autopost.hook_day("how it feels during a lazy Sunday >>"), ("weekday", 6, None))

    def test_hooks_without_a_day(self):
        self.assertIsNone(autopost.hook_day("how it feels during Christmas market season >>"))
        self.assertIsNone(autopost.hook_day("how it feels during a 3am walk >>"))
        self.assertIsNone(autopost.hook_day(""))


class SlotFitsTest(unittest.TestCase):
    def test_holiday_needs_its_date_and_part_of_day(self):
        want = ("date", (12, 24), "night")
        self.assertTrue(autopost.slot_fits(datetime(2026, 12, 24, 19, 0), want, set()))
        self.assertFalse(autopost.slot_fits(datetime(2026, 12, 24, 12, 0), want, set()))
        self.assertFalse(autopost.slot_fits(datetime(2026, 12, 23, 19, 0), want, set()))

    def test_weekday_hooks_skip_used_days_and_holidays(self):
        thursday = datetime(2026, 12, 24, 19, 0)  # also Christmas Eve
        want = ("weekday", 3, None)
        self.assertTrue(autopost.slot_fits(thursday, want, set()))
        self.assertFalse(autopost.slot_fits(thursday, want, {thursday.date()}))
        self.assertFalse(autopost.slot_fits(thursday, want, set(), holiday_days={date(2026, 12, 24)}))
        self.assertFalse(autopost.slot_fits(datetime(2026, 12, 23, 19, 0), want, set()))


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
        with mock.patch.object(autopost, "ROOT", Path(tmp.name)), autopost.run_lock() as first:
            self.assertTrue(first)
            with autopost.run_lock() as second:
                self.assertFalse(second)
        with mock.patch.object(autopost, "ROOT", Path(tmp.name)), autopost.run_lock() as again:
            self.assertTrue(again)


class SlideTimesTest(unittest.TestCase):
    cfg = dict(autopost.DEFAULT_CONFIG)

    def test_without_a_sound(self):
        ends = autopost.slide_times(4, None, self.cfg)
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
                autopost._BEATS.clear()
                found, _, duration = autopost.beat_info(wav)
                self.assertAlmostEqual(found, bpm, delta=0.3)
                self.assertAlmostEqual(duration, 14.0, delta=0.1)
                ends = autopost.slide_times(5, wav, self.cfg)
                self.assertGreaterEqual(ends[0], self.cfg["hook_seconds"])
                beat = 60 / bpm
                for t in ends:
                    beats_in = (t - first) / beat
                    self.assertLess(abs(beats_in - round(beats_in)) * beat, 0.02, f"cut at {t:.3f}s is off the beat")
                # cuts keep their place in the bar: always 1, 2, 4 or 8 beats apart, never 3
                # (the first cut is the exception: it comes on the first beat after hook_seconds)
                self.assertLess(ends[0], self.cfg["hook_seconds"] + beat)
                apart = {round(x / beat) for x in np.diff(ends[1:])}
                self.assertEqual(len(apart), 1)
                self.assertIn(apart.pop(), (1, 2, 4, 8))

    def test_never_three_beats_per_image(self):
        for bpm in range(60, 181, 3):
            self.assertIn(autopost.beats_per_slide(60 / bpm, self.cfg), (1, 2, 4, 8), bpm)

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_cuts_follow_the_strong_beats(self):
        # every 4th click is louder: those are the beats to cut on
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "accents.wav"
            bpm, first, sr = 116.0, 0.3, 22050
            y = np.zeros(int(16 * sr), np.float32)
            k = np.arange(400)
            for i, t in enumerate(np.arange(first, 15.9, 60 / bpm)):
                loud = 0.9 if i % 4 == 2 else 0.25
                j = int(t * sr)
                y[j:j + 400] += (loud * np.sin(2 * np.pi * 90 * k / sr) * np.exp(-k / 120))[:len(y) - j]
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
                w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
            autopost._BEATS.clear()
            ends = autopost.slide_times(4, wav, self.cfg)
            beat = 60 / bpm
            for t in ends[1:]:
                self.assertEqual(round((t - first) / beat) % 4, 2, f"cut at {t:.2f}s is not on a loud beat")

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_video_ends_before_the_sound(self):
        # a loop would jump back to the start of the sound mid-video: images are dropped instead
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "short.wav"
            click_track(wav, bpm=120, seconds=9.0)
            autopost._BEATS.clear()
            ends = autopost.slide_times(8, wav, self.cfg)
            self.assertLess(len(ends), 8)
            self.assertLessEqual(ends[-1] + self.cfg["fade_out"], 9.0)

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_long_sets_stop_near_video_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "long.wav"
            click_track(wav, bpm=116, seconds=40.0)
            autopost._BEATS.clear()
            for sound in (wav, None):
                length = autopost.slide_times(15, sound, self.cfg)[-1] + self.cfg["fade_out"]
                self.assertAlmostEqual(length, self.cfg["video_seconds"], delta=1.2)
            self.assertEqual(len(autopost.slide_times(15, wav, dict(self.cfg, video_seconds=0))), 15)


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class BuildVideoTest(unittest.TestCase):
    def test_liveliest_part_of_a_clip_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "c.mp4"  # still, then a box crosses from 3.0 to 4.5 s, then still
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=270x480:r=24:d=6", "-f", "lavfi",
                            "-i", "color=white:s=90x90:r=24:d=6", "-filter_complex",
                            "[0][1]overlay=x='clip((t-3)/1.5,0,1)*180':y=200:eval=frame", "-pix_fmt", "yuv420p", str(clip)], check=True)
            start = autopost.busiest_start(clip, 2)
            self.assertLessEqual(start, 3.1)
            self.assertGreaterEqual(start + 2, 4.4)
            self.assertEqual(autopost.busiest_start(clip, 10), 0)

    def test_clips_and_images_are_cut_to_the_beat(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for name, color, secs in (("1.mp4", "red", 5), ("3.mp4", "blue", 0.5)):  # the last is too short for its slot
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=464x832:r=24:d={secs}",
                                "-pix_fmt", "yuv420p", str(tmp / name)], check=True)
            Image.new("RGB", (816, 1456), "lime").save(tmp / "2.png")
            click_track(tmp / "s.wav", bpm=120, seconds=12.0)
            autopost._BEATS.clear()
            cfg = dict(autopost.DEFAULT_CONFIG, fade_out=0, film_grade=0)
            files = [tmp / "1.mp4", tmp / "2.png", tmp / "3.mp4"]
            ends = autopost.slide_times(3, tmp / "s.wav", cfg)
            autopost.build_slideshow_video(files, tmp, None, cfg, tmp / "s.wav")
            rate = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=r_frame_rate",
                                   "-of", "csv=p=0", str(tmp / "video.mp4")], capture_output=True, text=True).stdout
            self.assertEqual(rate.strip(), "24/1")  # the clips' own rate, so they don't stutter
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(tmp / "video.mp4"), "-vf", "scale=1:1,format=rgb24",
                                  "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
            shown = np.frombuffer(raw, np.uint8).reshape(-1, 3).argmax(axis=1)
            cuts = np.flatnonzero(np.diff(shown)) + 1
            self.assertEqual([int(shown[0]), *(int(shown[c]) for c in cuts)], [0, 1, 2])
            for cut, end in zip(cuts, ends):
                self.assertLessEqual(abs(cut / 24 - end), 1 / 24 + 1e-6)

    def test_picture_never_shakes(self):
        # between cuts the only movement is the slow zoom: every frame changes about as much as the one before
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            noise = np.random.default_rng(1).integers(0, 255, (64, 36, 3), np.uint8)
            images = []
            for i in range(3):
                images.append(tmp / f"{i}.png")
                Image.fromarray(np.roll(noise, i * 9, 0)).resize((1080, 1920), Image.BICUBIC).save(images[-1])
            click_track(tmp / "s.wav", bpm=120, seconds=12.0)
            autopost._BEATS.clear()
            cfg = dict(autopost.DEFAULT_CONFIG, fade_out=0)
            autopost.build_slideshow_video(images, tmp, None, cfg, tmp / "s.wav")
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(tmp / "video.mp4"), "-vf", "scale=270:480,format=gray",
                                  "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
            frames = np.frombuffer(raw, np.uint8).reshape(-1, 480, 270).astype(np.float32)
            change = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
            moving = change[change < 10]  # the rest are cuts
            self.assertEqual(len(change) - len(moving), 2)
            self.assertLess(moving.max(), 2.5 * np.median(moving))

    def test_slideshow_video(self):
        cfg = autopost.load_config()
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
            files = autopost.build_slideshow_video(sources, out, "how it feels during a test >>", cfg, wav)
            self.assertEqual(files, ["video.mp4"])
            info = probe(out / "video.mp4")
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (1080, 1920))
            self.assertTrue(any(s["codec_type"] == "audio" for s in info["streams"]))
            ends = autopost.slide_times(3, wav, cfg)
            self.assertAlmostEqual(float(info["format"]["duration"]), ends[-1] + cfg["fade_out"], delta=0.15)


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self.patches = [mock.patch.object(autopost, "STATE", tmp / "state.json"),
                        mock.patch.object(autopost, "LOGS", tmp / "logs")]
        for p in self.patches:
            p.start()
        self.shown = []
        notify = mock.patch.object(autopost, "notify", side_effect=lambda title, msg, cfg: self.shown.append(msg) or True)
        notify.start()
        self.patches.append(notify)
        self.cfg = dict(autopost.DEFAULT_CONFIG)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def quiet(self, fn, *args):
        with mock.patch("sys.stdout", io.StringIO()):
            return fn(*args)

    def test_running_low_alerts_once_a_day(self):
        self.quiet(autopost.send_alerts, [("low", "running low")], self.cfg)
        self.quiet(autopost.send_alerts, [("low", "running low")], self.cfg)
        self.assertEqual(self.shown, ["running low"])

    def test_crashes_always_alert(self):
        self.quiet(autopost.send_alerts, [("crash", "crashed")], self.cfg)
        self.quiet(autopost.send_alerts, [("crash", "crashed")], self.cfg)
        self.assertEqual(self.shown, ["crashed", "crashed"])

    def test_auto_alerts_on_a_refused_video(self):
        def push(_args):
            print("  FAILED 2027-01-01_1200_test: TikTok said no")
            return 0
        with mock.patch.object(autopost, "cmd_build"), mock.patch.object(autopost, "cmd_push", side_effect=push), \
                mock.patch.object(autopost, "cmd_sync"), \
                mock.patch.object(autopost, "runway", return_value=(30, datetime(2030, 1, 1), False)):
            code = self.quiet(autopost.cmd_auto, None)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.shown), 1)
        self.assertIn("1 video(s) failed", self.shown[0])
        self.assertIn("TikTok said no", self.shown[0])

    def test_auto_alerts_on_a_crash(self):
        with mock.patch.object(autopost, "cmd_build", side_effect=RuntimeError("boom")):
            code = self.quiet(autopost.cmd_auto, None)
        self.assertEqual(code, 1)
        self.assertEqual(self.shown, ["The automatic run crashed. The reason is in logs/auto.log."])
        self.assertIn("boom", (autopost.LOGS / "auto.log").read_text(encoding="utf-8"))

    def test_auto_is_quiet_when_all_is_well(self):
        with mock.patch.object(autopost, "cmd_build"), mock.patch.object(autopost, "cmd_push", return_value=0), \
                mock.patch.object(autopost, "cmd_sync"), \
                mock.patch.object(autopost, "runway", return_value=(30, datetime(2030, 1, 1), False)):
            self.quiet(autopost.cmd_auto, None)
        self.assertEqual(self.shown, [])


class InboxTest(unittest.TestCase):
    def test_what_each_folder_becomes(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(autopost, "INBOX", Path(tmp)):
            for f in ("one/a.mp4", "clips/b.mp4", "clips/a.mp4", "mixed/2.png", "mixed/1.mp4", "images/1.png", "images/2.png", "_no/1.png"):
                (Path(tmp) / f).parent.mkdir(exist_ok=True)
                (Path(tmp) / f).touch()
            jobs = {name: (kind, [s.name for s in src]) for kind, src, name, _, _ in autopost.collect_jobs(autopost.DEFAULT_CONFIG, False)}
        self.assertEqual(jobs, {"one": ("video", ["a.mp4"]), "clips": ("slideshow", ["a.mp4", "b.mp4"]),
                                "mixed": ("slideshow", ["1.mp4", "2.png"]), "images": ("slideshow", ["1.png", "2.png"])})


if __name__ == "__main__":
    unittest.main()


def chord_track(path, chords, sr=22050, seconds_each=1.5):
    """A wav that plays the given chords (lists of note frequencies) one after another."""
    t = np.arange(int(seconds_each * sr)) / sr
    y = np.concatenate([sum(np.sin(2 * np.pi * f * t) for f in chord) * np.exp(-t) / len(chord) for chord in chords] * 3)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((0.5 * y * 32767).astype("<i2").tobytes())


class FitToImagesTest(unittest.TestCase):
    def make_set(self, tmp, names, color):
        files = []
        for n in names:
            f = Path(tmp) / f"16-bit_pixel_art_{n}_25756855-ef53-459e-9e70-2ae77a6ce23b_0.png"
            Image.new("RGB", (60, 80), color).save(f)
            files.append(f)
        return files

    def test_a_stormy_set_gets_a_storm_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            stormy = self.make_set(tmp, ["wizard_watching_a_thunderstorm", "goblin_in_the_rain", "dock_in_rain"], (120, 130, 150))
            about = autopost.set_profile(stormy)
            self.assertTrue(about["moody"])
            hooks = ["how it feels during a thunderstorm >>", "how it feels during a Saturday morning >>", "how it feels during summer >>"]
            best = max(hooks, key=lambda h: autopost.line_fit(h, about))
            self.assertEqual(best, hooks[0])

    def test_a_sunny_set_never_gets_a_night_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            sunny = self.make_set(tmp, ["dwarf_baking_bread", "elf_in_a_flower_garden", "goblin_fishing"], (200, 180, 120))
            about = autopost.set_profile(sunny)
            self.assertFalse(about["moody"])
            for _ in range(20):
                hook = autopost.pick_fresh(["how it feels during the witching hour >>", "how it feels during a 3am walk >>",
                                            "how it feels during a baking day >>", "how it feels during a lazy Sunday >>"], [], about)
                self.assertNotIn(hook, ("how it feels during the witching hour >>", "how it feels during a 3am walk >>"))

    def test_dark_images_are_moody_whatever_their_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            dark = self.make_set(tmp, ["knight", "castle", "forest"], (25, 25, 40))
            self.assertTrue(autopost.set_profile(dark)["moody"])

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_major_sounds_are_bright_and_minor_ones_moody(self):
        a, cs, c, d, e, f, fs, g, gs, b = 440.0, 554.37, 523.25, 587.33, 659.25, 698.46, 739.99, 783.99, 830.61, 493.88
        with tempfile.TemporaryDirectory() as tmp:
            major, minor = Path(tmp) / "major.wav", Path(tmp) / "minor.wav"
            chord_track(major, [[a, cs, e], [d, fs, a * 2], [e, gs, b * 2], [a, cs, e]])
            chord_track(minor, [[a, c, e], [d, f, a * 2], [e, g, b * 2], [a, c, e]])
            cfg = dict(autopost.DEFAULT_CONFIG)
            self.assertEqual(autopost.sound_mood(major, cfg), "bright")
            self.assertEqual(autopost.sound_mood(minor, cfg), "moody")
            cfg["sound_moods"] = {"minor.wav": "bright"}
            self.assertEqual(autopost.sound_mood(minor, cfg), "bright")
