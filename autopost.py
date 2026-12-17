#!/usr/bin/env python3
"""TikTok Automation: folders of images in, beat-synced TikTok slideshows out, posted on a schedule.

Drop images or clips into ./inbox, run `python autopost.py build`, and get
ready-to-post TikTok posts (9:16 slides or video + caption + hashtags) in ./queue,
each with a scheduled slot.

Automatic posting: `push` sends queued posts to a posting service (Zernio by default,
or Upload-Post) with their slot as the scheduled time, so they publish even with this
PC off. `sync` records which went live, and `auto` runs build + push + sync for the
daily Windows task.
Manual fallback: `next` opens the next post and copies its caption, `done` moves it to ./posted.
"""
import argparse
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
INBOX = ROOT / "inbox"
USED = INBOX / "_used"
QUEUE = ROOT / "queue"          # built, not yet sent anywhere
SCHEDULED = ROOT / "scheduled"  # sent to Upload-Post, waiting for its slot
POSTED = ROOT / "posted"
FAILED = ROOT / "failed"
LOGS = ROOT / "logs"
ENV = ROOT / ".env"
CONFIG = ROOT / "config.json"
STATE = ROOT / "state.json"
HOOKS = ROOT / "hooks.txt"
CAPTIONS = ROOT / "captions.txt"

W, H = 1080, 1920
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VID_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
MAX_SLIDES = 35  # TikTok photo post limit

DEFAULT_CONFIG = {
    "slides_per_post": 5,
    "min_slides": 3,
    "post_times": ["12:00", "19:00"],
    "hook_on_cover": True,
    "hook_on_video": True,
    "hook_y": 0.50,
    "hook_font_size": 68,
    "hook_margin": 110,
    "label_y": 0.66,
    "label_font_size": 54,
    "font": "fonts/TikTokSans.ttf",  # TikTok's own typeface (SIL OFL), bundled
    "font_weight": "SemiBold",       # named style of a variable font; ignored for static fonts
    "text_stroke": 0.04,             # outline width as a fraction of the font size
    "text_shadow": 0.55,             # soft drop-shadow opacity, 0 = none
    "film_grade": 0.6,
    "jpeg_quality": 92,
    "always_hashtags": ["#fyp"],
    "extra_hashtags": [],
    "extra_hashtags_per_post": 3,
    "ai_label_reminder": True,
    "poster": "zernio",
    "zernio_base": "https://zernio.com/api/v1",
    "zernio_account_id": "",
    "uploadpost_user": "",
    "uploadpost_base": "https://api.upload-post.com",
    "privacy_level": "PUBLIC_TO_EVERYONE",
    "is_aigc": True,
    "ai_hashtag": "#aiart",
    "auto_add_music": True,
    "music_volume": 100,  # 0-100, the attached TikTok track's volume on video posts
    # "video": slideshows are posted as videos with a sound from sounds_dir baked in (any sound,
    # not only TikTok's licensed library). "photo": TikTok photo posts with library music.
    "slideshow_format": "video",
    "sounds_dir": "sounds",
    "slide_seconds": 2.2,   # target time per image: cuts come every 2, 4 or 8 beats, whichever is closest
    "hook_seconds": 2.0,    # the first image (with the hook) stays at least this long
    "slide_zoom": 0.03,     # gentle zoom per image (0.03 = 3%), in then out; 0 = still
    "fill": "crop",         # "crop": images fill the screen; "blur": whole image on blurred bands
    "fade_out": 1.2,        # seconds the ending fades to black (picture and sound)
    "fps": 30,
    "audio_lufs": -14,
    "push_ahead_days": 5,
    "min_lead_minutes": 20,
    "low_stock_days": 7,    # warn this many days before the videos run out (new images take time)
    "notify": True,         # Windows notification when an automatic run needs you
    "task_name": "TikTok auto-post",  # the Windows task setup_daily_task.ps1 registers
}


# ---------------------------------------------------------------- config/state
def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG.exists():
        cfg.update(json.loads(CONFIG.read_text(encoding="utf-8")))
    return cfg


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"used_hooks": [], "used_captions": []}


def save_state(state):
    STATE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def read_lines(path):
    if not path.exists():
        # hooks.txt / captions.txt are yours; until you make them, the examples are used
        path = path.with_name(f"{path.stem}.example{path.suffix}")
        if not path.exists():
            return []
    return [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def pick_fresh(pool, used, about=None):
    """Random item from pool, avoiding the most recent half of what was used. With `about` (what
    a set of images shows, from set_profile), only the items that fit those images best."""
    if not pool:
        return ""
    recent = set(used[-max(1, len(pool) // 2):])
    choices = [p for p in pool if p not in recent] or pool
    if about:
        fit = {c: line_fit(c, about) for c in choices}
        top = max(fit.values())
        choices = [c for c in choices if fit[c] == top]
    item = random.choice(choices)
    used.append(item)
    del used[:-200]
    return item


def read_override(folder, name):
    """None = no override file; "" = file exists but empty (means: no text)."""
    if folder is None:
        return None
    p = folder / name
    return p.read_text(encoding="utf-8").strip() if p.exists() else None


# ---------------------------------------------------------------- imaging
def fit_9x16(img, fill="crop"):
    """fill "crop": zoom the image until it fills the whole 9:16 screen (edges are cut off).
    fill "blur": show all of it, with a blurred copy behind it in the empty bands."""
    img = ImageOps.exif_transpose(img).convert("RGB")
    ratio = img.width / img.height
    if fill == "crop" or 0.48 <= ratio <= 0.70:  # 9:16 up to 2:3 always fills
        return ImageOps.fit(img, (W, H), Image.LANCZOS)
    bg = ImageOps.fit(img, (W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(45))
    bg = Image.blend(bg, Image.new("RGB", (W, H)), 0.45)
    fg = ImageOps.contain(img, (W, H), Image.LANCZOS)
    bg.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
    return bg


def film_grade(img, strength):
    if strength <= 0:
        return img
    arr = np.asarray(img).astype(np.float32)
    yy, xx = np.ogrid[:H, :W]
    d = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2) / np.sqrt(2)
    vignette = 1 - 0.35 * strength * np.clip((d - 0.35) / 0.65, 0, 1) ** 1.5
    arr *= vignette[..., None]
    arr += np.random.normal(0, 7 * strength, (H, W, 1))
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


# Character pairs drawn closer than the font sets them, in em. TikTok Sans has no kerning
# for ">>", so the two chevrons read as "> >" without this.
TIGHT_PAIRS = {">>": 0.10}


def _segments(line):
    """[(text, em shift before it)]: the line split wherever a tight pair meets."""
    out, start, shift = [], 0, 0.0
    for i in range(1, len(line)):
        tight = TIGHT_PAIRS.get(line[i - 1:i + 1])
        if tight:
            out.append((line[start:i], shift))
            start, shift = i, -tight
    out.append((line[start:], shift))
    return out


def line_length(draw, line, font):
    return sum(draw.textlength(t, font=font) + shift * font.size for t, shift in _segments(line))


def draw_line(draw, xy, line, font, **kw):
    x, y = xy
    for t, shift in _segments(line):
        x += shift * font.size
        draw.text((x, y), t, font=font, **kw)
        x += draw.textlength(t, font=font)


def _greedy_wrap(draw, words, font, max_w, stroke):
    lines, cur = [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if line_length(draw, trial, font) + 2 * stroke <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def wrap_text(draw, text, font, max_w, stroke):
    """Fewest lines that fit, balanced in width, and a trailing ">>" (or any lone
    punctuation) never ends up alone on a line."""
    words = []
    for w in text.split():
        if words and not any(c.isalnum() for c in w):
            words[-1] += " " + w
        else:
            words.append(w)
    lines = _greedy_wrap(draw, words, font, max_w, stroke)
    if len(lines) < 2:
        return lines
    lo, hi = 1, max_w  # narrowest width that still gives the same number of lines
    while lo < hi:
        mid = (lo + hi) // 2
        if len(_greedy_wrap(draw, words, font, mid, stroke)) <= len(lines):
            hi = mid
        else:
            lo = mid + 1
    return _greedy_wrap(draw, words, font, lo, stroke)


def load_font(cfg, size):
    path = Path(cfg["font"])
    if not path.is_absolute():
        path = ROOT / path
    font = ImageFont.truetype(str(path), size)
    weight = cfg.get("font_weight")
    if weight:
        try:
            font.set_variation_by_name(weight)
        except (OSError, ValueError):
            pass  # static font, or no such named style: use it as it is
    return font


def text_layer(text, cfg, y_frac, size, layer=None):
    """White text with a thin outline and soft shadow (TikTok's in-app look), centred on y_frac."""
    layer = layer or Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if not text:
        return layer
    draw = ImageDraw.Draw(layer)
    max_w = W - 2 * cfg["hook_margin"]
    while True:
        font = load_font(cfg, size)
        stroke = max(1, round(size * cfg["text_stroke"]))
        lines = wrap_text(draw, text, font, max_w, stroke)
        if len(lines) <= 3 or size <= 36:
            break
        size -= 6
    line_h = int(size * 1.22)
    top = int(H * y_frac) - (line_h * len(lines)) // 2
    placed = []
    for i, line in enumerate(lines):
        placed.append(((W - line_length(draw, line, font)) / 2, top + i * line_h, line))

    if cfg["text_shadow"] > 0:
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        alpha = int(255 * cfg["text_shadow"])
        off = max(2, size // 20)
        for x, y, line in placed:
            draw_line(sd, (x + off, y + off), line, font, fill=(0, 0, 0, alpha),
                      stroke_width=stroke, stroke_fill=(0, 0, 0, alpha))
        layer = Image.alpha_composite(layer, shadow.filter(ImageFilter.GaussianBlur(max(3, size // 12))))
        draw = ImageDraw.Draw(layer)

    for x, y, line in placed:
        draw_line(draw, (x, y), line, font, fill="white", stroke_width=stroke, stroke_fill="black")
    return layer


def hook_layer(text, cfg):
    return text_layer(text, cfg, cfg["hook_y"], cfg["hook_font_size"])


def build_slideshow(sources, out_dir, hook, cfg, labels=None):
    """labels: optional per-slide text (day-in-the-life times, numbered names...)."""
    files = []
    labels = labels or []
    for i, src in enumerate(sources[:MAX_SLIDES], 1):
        with Image.open(src) as im:
            slide = film_grade(fit_9x16(im, cfg["fill"]), cfg["film_grade"])
        label = labels[i - 1].strip() if i <= len(labels) else ""
        if (i == 1 and hook) or label:
            layer = hook_layer(hook, cfg) if i == 1 and hook else None
            layer = text_layer(label, cfg, cfg["label_y"], cfg["label_font_size"], layer)
            slide = Image.alpha_composite(slide.convert("RGBA"), layer).convert("RGB")
        name = f"{i:02d}.jpg"
        slide.save(out_dir / name, "JPEG", quality=cfg["jpeg_quality"], optimize=True)
        files.append(name)
    return files


def probe_duration(src):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(src)],
        capture_output=True, text=True,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None


def has_audio(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(src)], capture_output=True, text=True)
    return bool(r.stdout.strip())


def build_video(src, out_dir, hook, cfg, sound=None):
    """sound: an audio file to use as the soundtrack (replaces the clip's own audio)."""
    dur = probe_duration(src)
    if dur is None:
        raise RuntimeError("ffprobe could not read the clip")
    if dur < 3 or dur > 600:
        raise RuntimeError(f"clip is {dur:.1f}s; TikTok needs 3-600s")
    g = cfg["film_grade"]
    if cfg["fill"] == "crop":
        fc = "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30,setsar=1"
    else:
        fc = (
            "[0:v]split[a][b];"
            "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            "boxblur=40:2,eq=brightness=-0.12[bg];"
            "[b]scale=1080:1920:force_original_aspect_ratio=decrease[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=30,setsar=1"
        )
    if g > 0:
        fc += f",vignette=angle=PI/{max(4, int(8 - 3 * g))},noise=alls={max(1, int(8 * g))}:allf=t"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)]
    if hook:
        hook_png = out_dir / "_hook.png"
        hook_layer(hook, cfg).save(hook_png)
        cmd += ["-i", str(hook_png)]
        fc += "[base];[base][1:v]overlay=0:0,format=yuv420p[v]"
    else:
        fc += ",format=yuv420p[v]"
    audio_map = ["-map", "0:a?"]
    if sound:
        idx = 2 if hook else 1
        cmd += ["-stream_loop", "-1", "-i", str(sound)]
        fc += f";[{idx}:a]{audio_filter(cfg, dur)}[aout]"
        audio_map = ["-map", "[aout]", "-t", f"{dur:.3f}"]
    cmd += [
        "-filter_complex", fc, "-map", "[v]", *audio_map,
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-movflags", "+faststart",
        str(out_dir / "video.mp4"),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if hook:
        (out_dir / "_hook.png").unlink(missing_ok=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-600:])
    return ["video.mp4"]


# ---------------------------------------------------------------- sounds and slideshow videos
# ---------------------------------------------------------------- fitting words and sounds to the images
# Topics a hook, caption or image prompt can be about. Midjourney names each file after its prompt,
# so a set's file names (and its folder's name) say what is in it.
TOPICS = {
    "night": "night nights midnight moon moonlit moonlight stars starry stargazing meteor 3am witching "
             "lantern lanterns fireflies candle candlelit candlelight nocturnal owl sleepless",
    "storm": "storm stormy rain rainy thunder thunderstorm lightning drizzle downpour",
    "dark": "dark cursed haunted shadow shadows hooded ruins forgotten troll witch skull 80s gothic",
    "snow": "snow snowy snowfall winter frost frosty frozen ice icy christmas snowman snowmen blizzard",
    "autumn": "autumn fall leaves pumpkin pumpkins harvest october",
    "summer": "summer beach coast sea ocean seaside sunny tide island swim swimming sailing ships",
    "spring": "spring flower flowers bloom blooming blossom wildflower wildflowers meadow petals wreath",
    "morning": "morning mornings sunrise dawn breakfast coffee",
    "tea": "tea teapot cocoa chocolate",
    "books": "book books library read reading study studying scholar storybook letters newspaper",
    "food": "bake baking bread bakery oven pastries kitchen cook cooking stew soup feast lunch picnic snacks",
    "water": "fish fishing lake river pond dock boat",
    "camping": "camp camping campfire tent bonfire marshmallows roasting",
    "friends": "friend friends friendly together companions companion sharing party tavern",
    "music": "music musical lute harp guitar fiddle song songs jam bard instruments",
    "travel": "train trains railway station journey road travel trip quest map exploring wandering",
    "work": "work job jobs forge smithing blacksmith shop market merchant crafting pottery carving apprentice",
    "rest": "sleep sleeping sleepover nap napping hammock bed rest resting relaxing lazy lazily slow quiet peaceful",
    "garden": "garden gardening plants greenhouse herbs vegetable tending watering plant",
    "games": "chess game games board cards",
    "fog": "fog foggy mist misty haze",
}
TOPICS = {t: set(words.split()) for t, words in TOPICS.items()}
PLAIN_WORDS = set("a an the of in on at to for with and or is it its this that you your my me one how feels during "
                  "16 bit pixel art".split())
MOODY = {"night", "storm", "dark"}          # topics that belong with dark images and minor-key sounds
DAYLIT = {"morning", "summer", "spring"}    # topics that clash with a dark set
_MJ_JOB = re.compile(r"_[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}(_\d+)?$")
_PROFILES, _MOODS = {}, {}


def words_in(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def topics_of(words):
    return {t for t, ws in TOPICS.items() if words & ws}


def set_profile(sources, folder=None):
    """What a set of images shows: the words of its file and folder names, their topics, and
    whether it is a moody set (night, storm or dark images) that wants a minor-key sound."""
    key = (str(folder), tuple(str(s) for s in sources))
    if key in _PROFILES:
        return _PROFILES[key]
    names = [_MJ_JOB.sub("", Path(s).stem).replace("_", " ").replace("-", " ") for s in sources]
    folder_words = words_in(folder.name.replace("-", " ").replace("_", " ")) if folder else set()
    lum, blue = [], []
    for src in sources:
        try:
            with Image.open(src) as im:
                x = np.asarray(im.convert("RGB").resize((48, 64)), dtype=np.float32) / 255
        except (OSError, ValueError):  # a video clip, say
            continue
        lum.append(float((x @ np.array([0.299, 0.587, 0.114], dtype=np.float32)).mean()))
        blue.append(float((x[..., 2] - x[..., :2].mean(-1)).mean()))
    lum, blue = (np.mean(lum), np.mean(blue)) if lum else (0.4, 0.0)
    # a set is about what at least a third of its images are about (or what its folder is called)
    per_image = [words_in(n) for n in names]
    share = lambda hit: sum(map(hit, per_image)) / max(1, len(per_image))
    themes = topics_of(folder_words) | {t for t, ws in TOPICS.items() if share(lambda w: bool(w & ws)) >= 1 / 3}
    common = folder_words | {w for w in set().union(*per_image) if share(lambda ws: w in ws) >= 1 / 3}
    moody = lum < 0.25 or (lum < 0.36 and blue > 0.05) or bool(themes & MOODY)
    _PROFILES[key] = {"words": common, "topics": themes, "moody": bool(moody)}
    return _PROFILES[key]


def line_fit(line, about):
    """How well a hook or caption fits a set of images: topics in common count, saying night over
    a bright set (or morning over a dark one) counts against."""
    words = words_in(line)
    topics = topics_of(words)
    score = 2 * len(topics & about["topics"]) + len((words & about["words"]) - PLAIN_WORDS)
    if topics & MOODY and not about["moody"]:
        score -= 3
    if about["moody"] and topics & DAYLIT and not topics & MOODY:
        score -= 2
    return score


def sound_mood(path, cfg):
    """'moody' for a sound in a minor key, 'bright' for a major one (sound_moods in config.json
    can say otherwise for a file)."""
    name = Path(path).name
    if cfg.get("sound_moods", {}).get(name):
        return cfg["sound_moods"][name]
    if str(path) not in _MOODS:
        sr, nfft, hop = 22050, 8192, 2048
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                             capture_output=True, check=True).stdout
        y = np.frombuffer(raw, dtype=np.float32)
        n = 1 + max(0, (len(y) - nfft) // hop)
        frames = np.lib.stride_tricks.as_strided(y, (n, nfft), (y.strides[0] * hop, y.strides[0]))
        spec = np.abs(np.fft.rfft(frames * np.hanning(nfft).astype(np.float32), axis=1))
        f = np.fft.rfftfreq(nfft, 1 / sr)
        sel = (f > 65) & (f < 1500)
        pitch = (np.round(12 * np.log2(f[sel] / 440) + 69) % 12).astype(int)
        chroma = np.array([np.sqrt(spec[:, sel][:, pitch == c]).sum() for c in range(12)])
        # Krumhansl-Kessler key profiles: the best-fitting key says major or minor
        major = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
        minor = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
        fit = lambda prof: max(np.corrcoef(np.roll(prof, k), chroma)[0, 1] for k in range(12))
        _MOODS[str(path)] = "moody" if fit(minor) > fit(major) else "bright"
    return _MOODS[str(path)]


AUDIO_EXT = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac"}
_BEATS = {}
# The onset envelope peaks before the sound it marks (its frames reach ahead of their start
# time): measured on click tracks at 66-160 bpm, beats come out 64 ms early, so add it back.
ONSET_DELAY = 0.064


def sound_pool(cfg):
    d = ROOT / cfg["sounds_dir"]
    return sorted(f for f in d.iterdir() if f.suffix.lower() in AUDIO_EXT) if d.exists() else []


def sound_path(cfg, name):
    return ROOT / cfg["sounds_dir"] / name


def sound_for(folder, state, cfg, sources=None):
    """sound.txt in an inbox subfolder names a file in sounds/. Otherwise a sound whose mood fits
    the images (minor key for night, storm and dark sets, major for the rest), the one of those
    used longest ago."""
    pool = [f.name for f in sound_pool(cfg)]
    override = read_override(folder, "sound.txt")
    if override:
        if override not in pool:
            raise RuntimeError(f"sound.txt names {override}, which is not in {cfg['sounds_dir']}/")
        return override
    if not pool:
        return None
    used = state.setdefault("used_sounds", [])
    if sources:
        mood = "moody" if set_profile(sources, folder)["moody"] else "bright"
        pool = [n for n in pool if sound_mood(sound_path(cfg, n), cfg) == mood] or pool
    last = {n: max((i for i, u in enumerate(used) if u == n), default=-1) for n in pool}
    oldest = min(last.values())
    name = random.choice([n for n in pool if last[n] == oldest])
    used.append(name)
    del used[:-200]
    return name


def audio_filter(cfg, length):
    """Even loudness across sounds (TikTok plays at about -14 LUFS) and a fade-out at the end."""
    fade = min(cfg["fade_out"], length / 4) or 0.05
    return (f"loudnorm=I={cfg['audio_lufs']}:TP=-1.5:LRA=11,aresample=44100,"
            f"afade=t=out:st={max(0, length - fade):.3f}:d={fade:.3f}")


def beat_analysis(path):
    """Tempo, first beat and length of a sound, plus how hard the music hits on each beat.

    Beats come from spectral flux + autocorrelation. Returns a dict: bpm, first (s), duration (s),
    accents (one per beat from the first: 1 is a typical beat, 2 one that hits twice as hard).
    """
    key = str(path)
    if key in _BEATS:
        return _BEATS[key]
    sr, hop, nfft = 22050, 512, 2048
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", key, "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    y = np.frombuffer(raw, dtype=np.float32)
    n = 1 + max(0, (len(y) - nfft) // hop)
    frames = np.lib.stride_tricks.as_strided(y, (n, nfft), (y.strides[0] * hop, y.strides[0]))
    mag = np.log1p(10 * np.abs(np.fft.rfft(frames * np.hanning(nfft).astype(np.float32), axis=1)))
    rise = np.maximum(0, np.diff(mag, axis=0))
    env = np.concatenate([[0], rise.sum(axis=1)])
    low = np.concatenate([[0], rise[:, np.fft.rfftfreq(nfft, 1 / sr)[: mag.shape[1]] < 150].sum(axis=1)])
    env = np.maximum(env - np.convolve(env, np.ones(16) / 16, mode="same"), 0)
    fps = sr / hop
    ac = np.correlate(env, env, mode="full")[len(env) - 1:]
    lags = np.arange(len(ac))
    bpm = 60 * fps / np.maximum(lags, 1)
    ok = (bpm >= 60) & (bpm <= 180)
    weight = np.exp(-0.5 * (np.log2(bpm / 110) / 0.9) ** 2)
    lag = int(lags[ok][np.argmax((ac * weight)[ok])])
    # A whole-frame lag only gives the tempo in ~2% steps (enough to drift a quarter second
    # off the beat in 15 s): read the peak at later multiples of the period instead, with
    # parabolic interpolation, from the autocorrelation scaled for its shrinking overlap.
    acu = ac / np.maximum(len(env) - lags, 1)
    period = float(lag)
    for m in (2, 4, 8, 16):
        c = int(round(m * period))
        if c + 3 >= 0.6 * len(acu):
            break
        j = c - 2 + int(np.argmax(acu[c - 2:c + 3]))
        a, b, d = acu[j - 1], acu[j], acu[j + 1]
        den = a - 2 * b + d
        period = (j + (0.5 * (a - d) / den if den < 0 else 0.0)) / m
    # first beat: the offset (in quarter frames) whose comb of beats collects the most onset strength
    t = np.arange(len(env))
    offsets = np.arange(0, period, 0.25)
    phase = offsets[int(np.argmax([np.interp(np.arange(o, len(env) - 1, period), t, env).sum() for o in offsets]))]
    # how hard each beat hits: the onset peak around it, the low end (kick, bass) counting as much as the rest
    at = np.round(np.arange(phase, len(env) - 1, period)).astype(int)

    def peaks(sig):
        v = np.array([sig[max(0, i - 2):i + 3].max() for i in at])
        return v / (np.median(v) or 1)
    accents = (peaks(env) + peaks(low)) / 2 if len(at) else np.zeros(0)
    _BEATS[key] = {"bpm": 60 * fps / period, "first": phase / fps + ONSET_DELAY, "duration": len(y) / sr,
                   "accents": accents}
    return _BEATS[key]


def beat_info(path):
    """(bpm, first beat in s, duration in s)."""
    b = beat_analysis(path)
    return b["bpm"], b["first"], b["duration"]


def beats_per_slide(beat, cfg):
    """1, 2, 4 or 8 beats per image, whichever comes closest to slide_seconds. Never 3 or 6:
    a cut every 3 beats lands on a different part of the bar each time and feels off the beat."""
    return min((1, 2, 4, 8), key=lambda b: abs(math.log(b * beat / cfg["slide_seconds"])))


def slide_times(n, sound, cfg):
    """End time of each slide. With a sound, cuts come every 2, 4 or 8 beats on the beats that
    hit hardest; the hook slide stays up at least hook_seconds, and the video ends before the
    sound does, so fewer than n times can come back."""
    if not sound:
        step = cfg["slide_seconds"]
        ends = [cfg["hook_seconds"] + step * i for i in range(n)]
        return [max(e, cfg["hook_seconds"]) for e in ends]
    info = beat_analysis(sound)
    beat, first, acc = 60 / info["bpm"], info["first"], info["accents"]
    k = beats_per_slide(beat, cfg)
    times = first + beat * np.arange(len(acc))

    def first_cut(o):  # index of the first cut on grid o after the hook has had its time
        i = o
        while i < len(times) and times[i] < cfg["hook_seconds"] - 0.01:
            i += k
        return i
    # the grid of cuts whose beats hit hardest; of it and the one half a grid over (beat 1 or 3
    # of the bar, say), take the one that ends the hook sooner unless its beats are much weaker
    strength = [acc[o::k].mean() if len(acc[o::k]) else 0 for o in range(k)]
    best = int(np.argmax(strength))
    other = (best + k // 2) % k
    if k >= 2 and strength[other] >= 0.75 * strength[best] and first_cut(other) < first_cut(best):
        best = other
    i0 = first_cut(best)
    t0 = first + beat * i0
    ends = [t0 + k * beat * j for j in range(n)]
    # a loop would jump back to the sound's start mid-video, off the beat: drop images instead
    end_by = info["duration"] - 0.05 - cfg["fade_out"]
    while len(ends) > max(1, cfg["min_slides"]) and ends[-1] > end_by:
        ends.pop()
    return ends


def is_clip(src):
    return Path(src).suffix.lower() in VID_EXT


def clip_fps(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
                        "-of", "csv=p=0", str(src)], capture_output=True, text=True)
    try:
        num, _, den = r.stdout.strip().strip(",").partition("/")
        return min(60, max(12, float(num) / float(den or 1)))
    except (ValueError, ZeroDivisionError):
        return None


def busiest_start(src, seconds):
    """Where to start a clip so its liveliest part fills these seconds: the wolf raising its head,
    not the moment before it."""
    rate, w, h = 12, 54, 96
    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(src), "-vf",
                          f"fps={rate},scale={w}:{h},format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    frames = np.frombuffer(raw[:len(raw) // (w * h) * w * h], np.uint8).reshape(-1, h, w).astype(np.float32)
    n = math.ceil(seconds * rate)
    if len(frames) <= n + 1:
        return 0.0
    change = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    total = np.convolve(change, np.ones(n), "valid")  # how much happens in each stretch of n frames
    return int(np.argmax(total)) / rate


def clip_frames(src, count, fps, cfg):
    """count full-screen frames of a moving clip. One that is too short holds its last frame."""
    start = busiest_start(src, count / fps)
    g = cfg["film_grade"]
    vf = f"fps={fps:g},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},cas=0.4"
    if g > 0:
        vf += f",vignette=angle=PI/{max(4, int(8 - 3 * g))},noise=alls={max(1, int(8 * g))}:allf=t"
    proc = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}",
                             "-i", str(src), "-vf", vf, "-frames:v", str(count), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                            stdout=subprocess.PIPE)
    last, size = None, W * H * 3
    try:
        for _ in range(count):
            raw = proc.stdout.read(size)
            if len(raw) == size:
                last = raw
            elif last is None:
                raise RuntimeError(f"ffmpeg could not read {Path(src).name}")
            yield Image.frombytes("RGB", (W, H), last)
    finally:
        proc.stdout.close()
        proc.wait()


def image_frames(src, count, zoom, inward, cfg):
    """count frames of a slow, smooth zoom. It is the only movement: anything that jumps on the
    beat looks like shaking."""
    with Image.open(src) as im:
        base = film_grade(fit_9x16(im, cfg["fill"]), cfg["film_grade"])
    for f in range(count):
        z = 1 + zoom * (f / count if inward else 1 - f / count)
        w, h = W / z, H / z
        x0, y0 = (W - w) / 2, (H - h) / 2
        yield base.resize((W, H), Image.BICUBIC, box=(x0, y0, x0 + w, y0 + h))


def build_slideshow_video(sources, out_dir, hook, cfg, sound=None):
    """Images and clips edited into one video: cuts on the beat, a slow zoom on each image, the
    hook on the first one only, and the sound as the soundtrack."""
    sources = sources[:MAX_SLIDES]
    # with clips, the whole video runs at their frame rate: converting it would make them stutter
    fps = next((r for r in map(clip_fps, filter(is_clip, sources)) if r), cfg["fps"])
    ends = slide_times(len(sources), sound, cfg)
    if len(ends) < len(sources):
        print(f"    the sound ends at {beat_info(sound)[2]:.1f} s: using the first {len(ends)} of {len(sources)} images")
        sources = sources[:len(ends)]
    fade = cfg["fade_out"]
    ends[-1] += fade  # the last image gets its full time, then fades out
    total = ends[-1]
    if total < 3:
        raise RuntimeError("slideshow video would be under TikTok's 3 s minimum")
    out = out_dir / "video.mp4"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", f"{fps:g}", "-i", "-"]
    if sound:
        cmd += ["-stream_loop", "-1", "-i", str(sound), "-filter_complex", f"[1:a]{audio_filter(cfg, total)}[a]",
                "-map", "0:v", "-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-ar", "44100"]
    if fade > 0:
        cmd += ["-vf", f"fade=t=out:st={total - fade:.3f}:d={fade:.3f}"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
            "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    hook_rgba = hook_layer(hook, cfg) if hook else None
    if hook_rgba is not None:  # only the text's own box gets pasted on each frame
        box = hook_rgba.getbbox()
        hook_rgba, hook_at = (hook_rgba.crop(box), box[:2]) if box else (None, None)
    start_f = 0
    try:
        for i, (src, end) in enumerate(zip(sources, ends)):
            end_f = math.floor(end * fps + 1e-6)  # the cut is on the frame showing when the beat sounds
            count = max(1, end_f - start_f)
            frames = clip_frames(src, count, fps, cfg) if is_clip(src) else \
                image_frames(src, count, cfg["slide_zoom"], i % 2 == 0, cfg)  # in, out, in, ...
            for frame in frames:
                if i == 0 and hook_rgba is not None:
                    frame.paste(hook_rgba, hook_at, hook_rgba)
                proc.stdin.write(frame.tobytes())
            start_f = end_f
        proc.stdin.close()
    except BrokenPipeError:
        pass
    err = proc.stderr.read().decode(errors="replace")
    proc.stderr.close()
    if proc.wait() != 0:
        raise RuntimeError(err.strip()[-600:] or "ffmpeg failed")
    return ["video.mp4"]


# ---------------------------------------------------------------- queue
def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s or "post")[:30]


def posts_in(folder):
    posts = []
    for d in sorted(folder.glob("*/post.json")):
        p = json.loads(d.read_text(encoding="utf-8"))
        p["_dir"] = d.parent
        posts.append(p)
    return sorted(posts, key=lambda p: p["scheduled"])


def queued_posts():
    return posts_in(QUEUE)


def write_post(p):
    data = {k: v for k, v in p.items() if not k.startswith("_")}
    (p["_dir"] / "post.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def move_post(p, dest_root):
    dest_root.mkdir(exist_ok=True)
    dest = dest_root / p["_dir"].name
    shutil.move(str(p["_dir"]), str(dest))
    p["_dir"] = dest


def slot_generator(cfg, after=None, skip=()):
    """Yield free posting slots after every post already queued or scheduled."""
    times = sorted(time.fromisoformat(t) for t in cfg["post_times"])
    taken = [datetime.fromisoformat(p["scheduled"]) for p in posts_in(QUEUE) + posts_in(SCHEDULED)
             if p["id"] not in skip]
    latest = max([after or datetime.now()] + taken)
    day = latest.date()
    while True:
        for t in times:
            dt = datetime.combine(day, t)
            if dt > latest:
                latest = dt
                yield dt
        day += timedelta(days=1)


def collect_jobs(cfg, take_all):
    """Each job: (kind, sources, name, folder_for_overrides, move_unit)."""
    jobs = []
    INBOX.mkdir(exist_ok=True)
    for d in sorted(p for p in INBOX.iterdir() if p.is_dir() and not p.name.startswith("_")):
        files = sorted(f for f in d.iterdir() if f.is_file())
        imgs = [f for f in files if f.suffix.lower() in IMG_EXT]
        vids = [f for f in files if f.suffix.lower() in VID_EXT]
        if len(vids) == 1 and not imgs:
            jobs.append(("video", vids, d.name, d, d))
        elif imgs or vids:  # several clips, or clips and images, are edited into one video
            jobs.append(("slideshow", sorted(imgs + vids), d.name, d, d))
    loose = sorted(f for f in INBOX.iterdir() if f.is_file())
    for v in (f for f in loose if f.suffix.lower() in VID_EXT):
        jobs.append(("video", [v], v.stem, None, [v]))
    imgs = [f for f in loose if f.suffix.lower() in IMG_EXT]
    n = max(1, min(cfg["slides_per_post"], MAX_SLIDES))
    for i in range(0, len(imgs), n):
        chunk = imgs[i:i + n]
        if len(chunk) < cfg["min_slides"] and not take_all:
            print(f"  leaving {len(chunk)} loose image(s) in inbox until there are {cfg['min_slides']}"
                  " (or run build --all)")
            break
        jobs.append(("slideshow", chunk, chunk[0].stem, None, chunk))
    return jobs


def caption_for(folder, state, cfg, sources=None):
    override = read_override(folder, "caption.txt")
    about = set_profile(sources, folder) if sources else None
    text = override if override is not None else pick_fresh(read_lines(CAPTIONS), state["used_captions"], about)
    tags = list(cfg["always_hashtags"])
    extra = [t for t in cfg["extra_hashtags"] if t not in tags]
    tags += random.sample(extra, min(cfg["extra_hashtags_per_post"], len(extra)))
    return text, tags


def hook_for(folder, kind, state, cfg, sources=None):
    override = read_override(folder, "hook.txt")
    if override is not None:
        return override
    enabled = cfg["hook_on_cover"] if kind == "slideshow" else cfg["hook_on_video"]
    about = set_profile(sources, folder) if sources and kind == "slideshow" else None
    return pick_fresh(read_lines(HOOKS), state["used_hooks"], about) if enabled else ""


def labels_for(folder):
    """labels.txt in an inbox subfolder: one line of on-image text per slide (blank = none)."""
    text = read_override(folder, "labels.txt")
    return text.splitlines() if text else []


def music_for(folder):
    """music.txt in an inbox subfolder: '<TikTok clip id> | <track name>'. None = TikTok picks."""
    text = read_override(folder, "music.txt")
    if not text:
        return None
    clip_id, _, name = text.partition("|")
    return {"id": clip_id.strip(), "name": name.strip()}


def move_sources(unit, post_id):
    USED.mkdir(parents=True, exist_ok=True)
    if isinstance(unit, Path):  # a whole subfolder
        dest = USED / unit.name
        if dest.exists():
            dest = USED / f"{unit.name}_{post_id}"
        shutil.move(str(unit), str(dest))
    else:
        dest = USED / post_id
        dest.mkdir(exist_ok=True)
        for f in unit:
            shutil.move(str(f), str(dest / f.name))


def cmd_build(args):
    cfg, state = load_config(), load_state()
    QUEUE.mkdir(exist_ok=True)
    jobs = collect_jobs(cfg, args.all)
    if not jobs:
        print("Inbox is empty. Drop images or clips into:", INBOX)
        return
    slots = slot_generator(cfg)
    folder_results = {}
    made = 0
    free_slot = None  # a slot left unused by a failed post gets reused
    for kind, sources, name, folder, unit in jobs:
        when = free_slot or next(slots)
        free_slot = None
        post_id = f"{when:%Y-%m-%d_%H%M}_{slug(name)}"
        if args.dry_run:
            print(f"  [dry run] {post_id}: {kind}, {len(sources)} file(s)")
            continue
        out = QUEUE / post_id
        out.mkdir(parents=True, exist_ok=True)
        hook = hook_for(folder, kind, state, cfg, sources)
        sound, ptype = None, kind
        try:
            if kind == "slideshow" and (cfg["slideshow_format"] == "video" or any(map(is_clip, sources))):
                sound = sound_for(folder, state, cfg, sources)
                files = build_slideshow_video(sources, out, hook, cfg, sound and sound_path(cfg, sound))
                ptype = "video"
            elif kind == "slideshow":
                files = build_slideshow(sources, out, hook, cfg, labels_for(folder))
            else:
                if not has_audio(sources[0]):
                    sound = sound_for(folder, state, cfg)
                files = build_video(sources[0], out, hook, cfg, sound and sound_path(cfg, sound))
        except Exception as e:  # keep going with the other posts
            shutil.rmtree(out, ignore_errors=True)
            free_slot = when
            print(f"  FAILED {name}: {e}")
            if isinstance(unit, Path):
                folder_results[unit] = False
            continue
        caption, tags = caption_for(folder, state, cfg, sources if kind == "slideshow" else None)
        post = {
            "id": post_id, "type": ptype, "format": kind, "scheduled": when.isoformat(timespec="minutes"),
            "hook": hook, "caption": caption, "hashtags": tags, "files": files,
            "music": None if sound else music_for(folder),  # a baked-in sound replaces TikTok music
            "sound": sound,
            "sources": [s.name for s in sources], "created": datetime.now().isoformat(timespec="seconds"),
        }
        (out / "post.json").write_text(json.dumps(post, indent=2, ensure_ascii=False), encoding="utf-8")
        (out / "caption.txt").write_text(f"{caption}\n\n{' '.join(tags)}".strip() + "\n", encoding="utf-8")
        save_state(state)
        made += 1
        music = sound or (post["music"]["name"] if post["music"] else "TikTok picks")
        print(f"  + {post_id}  ({kind}, {len(files)} file(s))  hook: {hook or '-'}  music: {music}")
        if isinstance(unit, Path):
            folder_results.setdefault(unit, True)
        else:
            move_sources(unit, post_id)
    for folder, ok in folder_results.items():
        if ok:
            move_sources(folder, folder.name)
        else:
            print(f"  left {folder.name} in inbox because a post from it failed")
    if not args.dry_run:
        print(f"\n{made} post(s) queued. `python autopost.py push` schedules them on TikTok.")


def find_source(name):
    """A queued post's original file, now in inbox/_used/<folder>/."""
    return next(USED.rglob(name), None) if USED.exists() else None


def cmd_restyle(args):
    """Re-render queued posts with the current text/font/grade settings. Keeps each post's
    schedule, hook, caption and music. Posts already pushed to TikTok are not touched."""
    cfg, state = load_config(), load_state()
    posts = [p for p in posts_in(QUEUE) if not args.ids or any(i in p["id"] for i in args.ids)]
    if not posts:
        print("No queued posts to restyle.")
        return
    redone = 0
    for p in posts:
        sources = [find_source(n) for n in p["sources"]]
        if not all(sources):
            missing = [n for n, s in zip(p["sources"], sources) if not s]
            print(f"  SKIP {p['id']}: source not found in inbox/_used: {missing[0]}")
            continue
        out = p["_dir"]
        with tempfile.TemporaryDirectory(dir=QUEUE) as tmp:
            tmp = Path(tmp)
            kind = p.get("format") or p["type"]  # what the sources are: slideshow images or a clip
            sound = p.get("sound")
            if args.sound:
                sound = args.sound
            try:
                if sound and not sound_path(cfg, sound).exists():
                    raise RuntimeError(f"{sound} is not in {cfg['sounds_dir']}/")
                if kind == "slideshow" and (cfg["slideshow_format"] == "video" or any(map(is_clip, sources))):
                    sound = sound or sound_for(None, state, cfg, sources)
                    files = build_slideshow_video(sources, tmp, p["hook"], cfg, sound and sound_path(cfg, sound))
                    ptype = "video"
                elif kind == "slideshow":
                    sound, ptype = None, "slideshow"
                    files = build_slideshow(sources, tmp, p["hook"], cfg)
                else:
                    if not sound and not has_audio(sources[0]):
                        sound = sound_for(None, state, cfg)
                    files = build_video(sources[0], tmp, p["hook"], cfg, sound and sound_path(cfg, sound))
                    ptype = "video"
            except Exception as e:
                print(f"  FAILED {p['id']}: {e} (old files kept)")
                continue
            for f in p["files"]:
                (out / f).unlink(missing_ok=True)
            for f in files:
                shutil.move(str(tmp / f), str(out / f))
        p.update(files=files, type=ptype, format=kind, sound=sound)
        if sound:
            p["music"] = None  # the sound is in the file; no TikTok track on top
        p.pop("media", None)  # cached uploads are of the old files
        p["restyled"] = datetime.now().isoformat(timespec="seconds")
        write_post(p)
        save_state(state)
        redone += 1
        print(f"  ~ {p['id']}  ({ptype}, {len(files)} file(s)){'  sound: ' + sound if sound else ''}")
    print(f"\n{redone} post(s) re-rendered.")


def runway(cfg):
    """(number of upcoming posts, last scheduled datetime or None, low stock?)."""
    upcoming = posts_in(QUEUE) + posts_in(SCHEDULED)
    last = max((datetime.fromisoformat(p["scheduled"]) for p in upcoming), default=None)
    low = last is None or last < datetime.now() + timedelta(days=cfg["low_stock_days"])
    return len(upcoming), last, low


def cmd_list(_args):
    cfg = load_config()
    now = datetime.now()
    rows = [("queued", p) for p in posts_in(QUEUE)] + [("on TikTok", p) for p in posts_in(SCHEDULED)]
    if not rows:
        print("Nothing queued or scheduled.")
    for state, p in sorted(rows, key=lambda r: r[1]["scheduled"]):
        due = datetime.fromisoformat(p["scheduled"])
        flag = "OVERDUE " if state == "queued" and due <= now else ""
        print(f"{due:%a %d %b %H:%M}  {state:<9}  {p['type']:<9} {len(p['files']):>2}  {p['id']}  {flag}")
    n, last, low = runway(cfg)
    if last:
        print(f"\n{n} upcoming post(s); content lasts until {last:%a %d %b %H:%M}.")
    if low:
        print(f"LOW STOCK: less than {cfg['low_stock_days']} day(s) of posts left. Add files to inbox/.")


# ---------------------------------------------------------------- posting services
class PostError(Exception):
    def __init__(self, message, fatal=False):
        super().__init__(message)
        self.fatal = fatal  # stop pushing the rest (bad key, wrong plan, ...)


def env_value(name):
    value = os.environ.get(name, "").strip()
    if not value and ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() == name:
                value = v.strip().strip('"').strip("'")
    return value


def post_text(p, cfg):
    """(caption, hashtag string). Slideshows can't carry TikTok's AI label via API, so every
    post gets the ai_hashtag as a visible disclosure (videos also get the official label)."""
    tags = list(p["hashtags"])
    if cfg["is_aigc"] and cfg.get("ai_hashtag") and cfg["ai_hashtag"] not in tags:
        tags.append(cfg["ai_hashtag"])
    return p["caption"].strip(), " ".join(tags)


def photo_title_desc(caption, tags):
    """TikTok photo posts: title max 90 chars, description max 4000."""
    if len(caption) <= 90:
        return caption, tags
    return caption[:87].rstrip() + "...", f"{caption}\n\n{tags}"


def scheduled_utc(p):
    return datetime.fromisoformat(p["scheduled"]).astimezone(timezone.utc)  # naive = local time


class Zernio:
    """Zernio API v1 (https://docs.zernio.com). Free for the first 2 connected accounts."""
    name = "zernio"
    key_name = "ZERNIO_API_KEY"

    def __init__(self, cfg, key):
        import requests
        self.http = requests
        self.cfg, self.key = cfg, key
        self.base = cfg["zernio_base"].rstrip("/")
        self._account = cfg.get("zernio_account_id") or None

    def _call(self, method, path, **kw):
        headers = {"Authorization": f"Bearer {self.key}", **kw.pop("headers", {})}
        for attempt in range(4):
            r = self.http.request(method, self.base + path, headers=headers, timeout=120, **kw)
            if r.status_code != 429 or attempt == 3:
                return r
            wait = min(int(r.headers.get("Retry-After", "10") or 10), 60)
            print(f"  rate limited, waiting {wait}s")
            import time as _t
            _t.sleep(wait)

    @staticmethod
    def _error(r):
        try:
            body = r.json()
        except ValueError:
            return f"HTTP {r.status_code} {r.text[:300]}"
        err, code = body.get("error"), body.get("code") or ""
        if isinstance(err, dict):
            code = err.get("code") or code
            err = err.get("message")
        return " ".join(x for x in (f"HTTP {r.status_code}", code, str(err or body.get("message") or body)) if x)

    def setup_problem(self):
        return None

    def tiktok_accounts(self):
        r = self._call("GET", "/accounts", params={"platform": "tiktok"})
        if r.status_code in (401, 403):
            raise PostError(f"Zernio rejected the API key: {self._error(r)}", fatal=True)
        if not r.ok:
            raise PostError(f"could not list Zernio accounts: {self._error(r)}", fatal=True)
        return [a for a in r.json().get("accounts", []) if a.get("platform") == "tiktok"]

    def creator_info(self, media_type):
        r = self._call("GET", f"/accounts/{self.account_id()}/tiktok/creator-info", params={"mediaType": media_type})
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"raw": r.text[:300]}

    def account_id(self):
        if self._account:
            return self._account
        accounts = [a for a in self.tiktok_accounts() if a.get("isActive", True)]
        if not accounts:
            raise PostError("no connected TikTok account in Zernio; connect one in the Zernio dashboard", fatal=True)
        if len(accounts) > 1:
            names = ", ".join(f"{a.get('username')} = {a.get('_id')}" for a in accounts)
            raise PostError(f'several TikTok accounts in Zernio; set "zernio_account_id" in config.json ({names})',
                            fatal=True)
        self._account = accounts[0]["_id"]
        return self._account

    def body(self, p, media_urls, account):
        cfg = self.cfg
        caption, tags = post_text(p, cfg)
        tiktok = {
            "privacy_level": cfg["privacy_level"],
            "allow_comment": True,
            "content_preview_confirmed": True,
            "express_consent_given": True,
        }
        music = p.get("music")
        if p["type"] == "slideshow":
            content, desc = photo_title_desc(caption, tags)
            tiktok.update(media_type="photo", photo_cover_index=0, description=desc,
                          auto_add_music=bool(cfg["auto_add_music"]) and not music)
            items = [{"type": "image", "url": u} for u in media_urls]
        else:
            content = f"{caption}\n\n{tags}".strip()
            tiktok.update(allow_duet=True, allow_stitch=True, video_made_with_ai=bool(cfg["is_aigc"]))
            items = [{"type": "video", "url": media_urls[0]}]
        if music:  # a TikTok Commercial Music Library clip id (Business-app connections)
            tiktok["musicSoundInfo"] = {"musicSoundId": music["id"]}
            if p["type"] == "video":
                tiktok["musicSoundInfo"]["musicSoundVolume"] = cfg["music_volume"]
        body = {
            "content": content,
            "mediaItems": items,
            "platforms": [{"platform": "tiktok", "accountId": account}],
            "tiktokSettings": tiktok,
        }
        if p.get("publish_now"):
            body["publishNow"] = True
        else:
            body["scheduledFor"] = scheduled_utc(p).strftime("%Y-%m-%dT%H:%M:%SZ")
        return body

    def describe(self, p):
        files = [p["_dir"] / f for f in p["files"]]
        body = self.body(p, [f"<upload of {f.name}>" for f in files], self._account or "<your TikTok account>")
        return f"POST {self.base}/posts", json.dumps(body, indent=2, ensure_ascii=False)

    def upload(self, path, mime):
        r = self._call("POST", "/media/presign", json={"filename": path.name, "contentType": mime})
        if not r.ok:
            raise PostError(f"media upload refused: {self._error(r)}", fatal=r.status_code in (401, 402, 403))
        info = r.json()
        with open(path, "rb") as fh:  # the presigned URL takes no Authorization header
            put = self.http.put(info["uploadUrl"], data=fh, headers={"Content-Type": mime}, timeout=900)
        if not put.ok:
            raise PostError(f"uploading {path.name} failed: HTTP {put.status_code}")
        return info["publicUrl"]

    def media_urls(self, p):
        """Upload a post's files once and reuse the URLs on retries (Zernio keeps uploads 7 days)."""
        cached = p.get("media") or {}
        fresh = cached.get("uploaded") and \
            datetime.fromisoformat(cached["uploaded"]) > datetime.now() - timedelta(days=6)
        if cached.get("service") == self.name and cached.get("urls") and fresh:
            return cached["urls"]
        mime = "image/jpeg" if p["type"] == "slideshow" else "video/mp4"
        urls = [self.upload(p["_dir"] / f, mime) for f in p["files"]]
        p["media"] = {"service": self.name, "urls": urls, "uploaded": datetime.now().isoformat(timespec="seconds")}
        write_post(p)
        return urls

    def schedule(self, p):
        account = self.account_id()
        body = self.body(p, self.media_urls(p), account)
        # Same key + same body = safe retry. The slot is in the key because moving it changes the body.
        r = self._call("POST", "/posts", json=body, headers={"Idempotency-Key": f"{p['id']}@{p['scheduled']}"})
        if r.status_code == 409:  # Zernio already has this exact post
            try:
                existing = (r.json().get("details") or {}).get("existingPostId")
            except ValueError:
                existing = None
            if existing:
                return {"service": self.name, "post_id": existing, "status": "already on Zernio"}
        if not r.ok:
            raise PostError(self._error(r), fatal=r.status_code in (401, 402, 403))
        post = r.json().get("post", {})
        return {"service": self.name, "post_id": post.get("_id"), "status": post.get("status")}

    def validate(self, p):
        """Ask Zernio whether this post would publish. dryRun: nothing is saved or posted."""
        body = dict(self.body(p, self.media_urls(p), self.account_id()), dryRun=True)
        r = self._call("POST", "/posts", json=body)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"raw": r.text[:500]}

    def status(self, p):
        """("posted", url, note) | ("failed", reason, None) | ("waiting", status, None)."""
        r = self._call("GET", f"/posts/{p['upload']['post_id']}")
        if r.status_code == 404:
            return "failed", "post no longer exists on Zernio", None
        if not r.ok:
            return "waiting", self._error(r), None
        post = r.json().get("post", {})
        leg = next((x for x in post.get("platforms", []) if x.get("platform") == "tiktok"), {})
        state = leg.get("status") or post.get("status")
        if state == "published" or post.get("status") == "published":
            return "posted", leg.get("platformPostUrl"), None
        if state in ("failed", "cancelled") or post.get("status") in ("failed", "cancelled"):
            return "failed", leg.get("errorMessage") or post.get("status"), None
        return "waiting", f"{state}: {leg.get('errorMessage') or ''}".strip(": "), None


class UploadPost:
    """Upload-Post (https://docs.upload-post.com). TikTok needs a paid plan."""
    name = "uploadpost"
    key_name = "UPLOADPOST_API_KEY"

    def __init__(self, cfg, key):
        import requests
        self.http = requests
        self.cfg, self.key = cfg, key
        self.base = cfg["uploadpost_base"].rstrip("/")

    def setup_problem(self):
        if not self.cfg["uploadpost_user"]:
            return 'Set "uploadpost_user" in config.json to your Upload-Post profile name.'
        return None

    def request(self, p):
        cfg = self.cfg
        caption, tags = post_text(p, cfg)
        data = [
            ("user", cfg["uploadpost_user"]),
            ("platform[]", "tiktok"),
            ("privacy_level", cfg["privacy_level"]),
            ("external_id", p["id"]),
        ]
        if not p.get("publish_now"):  # without a date Upload-Post publishes at once
            data.append(("scheduled_date", scheduled_utc(p).strftime("%Y-%m-%dT%H:%M:%SZ")))
        if p.get("music"):
            data.append(("tiktok_music_id", p["music"]["id"]))
        if p["type"] == "slideshow":
            title, desc = photo_title_desc(caption, tags)
            data += [
                ("title", title), ("tiktok_title", title), ("tiktok_description", desc),
                ("auto_add_music", str(bool(cfg["auto_add_music"]) and not p.get("music")).lower()),
                ("photo_cover_index", "0"),
            ]
            files = [("photos[]", p["_dir"] / f, "image/jpeg") for f in p["files"]]
            return self.base + "/api/upload_photos", data, files
        data += [("title", f"{caption}\n\n{tags}".strip()), ("is_aigc", str(bool(cfg["is_aigc"])).lower())]
        return self.base + "/api/upload", data, [("video", p["_dir"] / p["files"][0], "video/mp4")]

    def describe(self, p):
        url, data, files = self.request(p)
        lines = [f"{k} = {v!r}" for k, v in data] + [f"{f} = <file {path.name}>" for f, path, _ in files]
        return f"POST {url}", "\n".join(lines)

    def schedule(self, p):
        url, data, files = self.request(p)
        handles = [(field, (path.name, open(path, "rb"), mime)) for field, path, mime in files]
        try:
            r = self.http.post(url, data=data, files=handles, timeout=900,
                               headers={"Authorization": f"Apikey {self.key}", "Idempotency-Key": p["id"]})
        finally:
            for _, (_, fh, _) in handles:
                fh.close()
        try:
            body = r.json()
        except ValueError:
            body = {"raw": r.text[:500]}
        if not (r.ok and body.get("success", True)):
            msg = body.get("message") or body.get("error") or body
            raise PostError(f"HTTP {r.status_code} {body.get('error_code', '')} {msg}",
                            fatal=r.status_code in (401, 403))
        return {"service": self.name, "job_id": body.get("job_id"), "request_id": body.get("request_id")}

    def status(self, p):
        up = p["upload"]
        params = {"job_id": up["job_id"]} if up.get("job_id") else {"request_id": up.get("request_id")}
        r = self.http.get(self.base + "/api/uploadposts/status", params=params,
                          headers={"Authorization": f"Apikey {self.key}"}, timeout=60)
        try:
            body = r.json()
        except ValueError:
            return "waiting", f"HTTP {r.status_code}", None
        status = body.get("status")
        results = body.get("results") or []
        if isinstance(results, dict):
            results = [dict(v, platform=k) for k, v in results.items()]
        leg = next((x for x in results if x.get("platform") == "tiktok"), results[0] if results else {})
        if status == "completed" and leg.get("success"):
            note = "TikTok put it in your drafts instead of publishing" if leg.get("fallback_to_inbox") else None
            return "posted", leg.get("url") or leg.get("post_url"), note
        late = datetime.fromisoformat(p["scheduled"]) < datetime.now() - timedelta(hours=2)
        if status in ("completed", "failed") or (status == "not_found" and late):
            return "failed", leg.get("error") or leg.get("message") or body.get("message"), None
        return "waiting", status, None


POSTERS = {"zernio": Zernio, "uploadpost": UploadPost}


def get_poster(cfg, need_key=True):
    cls = POSTERS.get(cfg["poster"])
    if cls is None:
        raise SystemExit(f'Unknown "poster" in config.json: {cfg["poster"]!r} (use {" or ".join(POSTERS)})')
    key = env_value(cls.key_name)
    if need_key and not key:
        raise PostError(f"No API key. Put {cls.key_name}=... in {ENV}", fatal=True)
    return cls(cfg, key)


def reslot_overdue(posts, cfg):
    """Posts whose slot passed (PC was off, etc.) move to the next free slots."""
    soon = datetime.now() + timedelta(minutes=cfg["min_lead_minutes"])
    overdue = [p for p in posts if datetime.fromisoformat(p["scheduled"]) < soon]
    if not overdue:
        return
    slots = slot_generator(cfg, after=soon, skip={p["id"] for p in overdue})
    for p in overdue:
        old = p["scheduled"]
        p["scheduled"] = next(slots).isoformat(timespec="minutes")
        write_post(p)
        print(f"  moved overdue {p['id']}: {old} -> {p['scheduled']}")


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# Hooks that name a date go on that date: (month, day, "morning"/"night"/None).
HOLIDAYS = {
    "christmas eve": (12, 24, "night"),
    "christmas morning": (12, 25, "morning"),
    "christmas day": (12, 25, None),
    "day after christmas": (12, 26, None),
    "boxing day": (12, 26, None),
    "new year's eve": (12, 31, "night"),
    "new year's day": (1, 1, None),
    "valentine's day": (2, 14, None),
    "halloween": (10, 31, "night"),
}


def hook_day(hook):
    """When a hook names its day: ("date", (month, day), part) for holidays, ("weekday", n, part)
    for hooks like "a Friday night", else None. part is "morning", "night" or None."""
    text = (hook or "").lower().replace("\u2019", "'")
    for name, (month, day, part) in HOLIDAYS.items():
        if re.search(rf"\b{re.escape(name)}\b", text):
            return "date", (month, day), part
    day = next((i for i, d in enumerate(WEEKDAYS) if re.search(rf"\b{d}\b", text)), None)
    if day is None:
        return None
    return "weekday", day, "night" if "night" in text else "morning" if "morning" in text else None


def slot_fits(slot, want, used_days, holiday_days=()):
    kind, day, part = want
    if kind == "date":
        if (slot.month, slot.day) != day:
            return False
    elif slot.weekday() != day or slot.date() in used_days or slot.date() in holiday_days:
        return False
    return part is None or (slot.hour >= 17) == (part == "night")


def cmd_reschedule(_args):
    """Give queued posts the next free slots in their current order, with no gaps. A hook that
    names a weekday ("a Monday morning") goes on that day, one a holiday ("Christmas Eve") on
    that date; morning/night slot if named."""
    cfg = load_config()
    posts = posts_in(QUEUE)
    if not posts:
        print("No queued posts.")
        return 0
    soon = datetime.now() + timedelta(minutes=cfg["min_lead_minutes"])
    slots = slot_generator(cfg, after=soon, skip={p["id"] for p in posts})
    plain = [p for p in posts if not hook_day(p["hook"])]
    # holiday posts first, so a weekday post never takes their slot
    named = sorted((p for p in posts if hook_day(p["hook"])), key=lambda p: hook_day(p["hook"])[0] != "date")
    holiday_days = set()
    for p in named:
        kind, when, _ = hook_day(p["hook"])
        if kind == "date":  # weekday posts keep off the holidays' days
            month, day = when
            year = soon.year + ((month, day) < (soon.month, soon.day))
            holiday_days.add(datetime(year, month, day).date())
    used_days = set()
    for _ in range(10000):
        if not (plain or named):
            break
        slot = next(slots)
        pick = next((p for p in named if slot_fits(slot, hook_day(p["hook"]), used_days, holiday_days)), None)
        if pick:
            named.remove(pick)
            used_days.add(slot.date())
        elif plain:
            pick = plain.pop(0)
        else:
            continue  # only named-day posts left; wait for their day
        new = slot.isoformat(timespec="minutes")
        if new != pick["scheduled"]:
            pick["scheduled"] = new
            write_post(pick)
        print(f"  {slot:%a %d %b %H:%M}  {pick['id']}  {pick['hook']}")
    print(f"\n{len(posts)} queued post(s) rescheduled.")
    return 0


def cmd_dashboard(args):
    from dashboard import server
    return server.run(sys.modules[__name__], port=args.port, open_browser=not args.no_open)


def cmd_push(args):
    """Send queued posts that are due within push_ahead_days to the posting service."""
    cfg = load_config()
    try:
        poster = get_poster(cfg, need_key=not args.dry_run)
    except PostError as e:
        print(e)
        return 1
    problem = poster.setup_problem()
    if problem and not args.dry_run:
        print(problem)
        return 1
    posts = [p for p in posts_in(QUEUE) if not args.ids or any(i in p["id"] for i in args.ids)]
    if args.now:
        posts = [p for p in posts if args.now in p["id"]]
        if len(posts) != 1:
            print(f'--now needs exactly one queued post whose id contains "{args.now}"; '
                  f"found {len(posts)}: {', '.join(p['id'] for p in posts) or '-'}")
            return 1
        posts[0]["publish_now"] = True
        posts[0]["scheduled"] = datetime.now().isoformat(timespec="minutes")
    elif not args.dry_run:
        reslot_overdue(posts, cfg)
        posts.sort(key=lambda p: p["scheduled"])
    horizon = datetime.now() + timedelta(days=cfg["push_ahead_days"])
    due = [p for p in posts if datetime.fromisoformat(p["scheduled"]) <= horizon]
    later = len(posts) - len(due)
    if not due:
        print("Nothing to push." + (f" {later} post(s) wait until they are within "
                                    f"{cfg['push_ahead_days']} days of their slot." if later else ""))
        return 0
    pushed = 0
    for p in due:
        if args.dry_run:
            target, detail = poster.describe(p)
            print(f"  [dry run] {p['id']} via {poster.name}: {target}")
            print("      " + detail.replace("\n", "\n      "))
            continue
        try:
            p["upload"] = dict(poster.schedule(p), sent=datetime.now().isoformat(timespec="seconds"))
        except PostError as e:
            print(f"  FAILED {p['id']}: {e}")
            if e.fatal:
                print("  Stopping: check the API key, the account connection and your plan.")
                return 1
            continue
        except Exception as e:  # network trouble etc.: try again next run
            print(f"  FAILED {p['id']}: {e}")
            continue
        write_post(p)
        move_post(p, SCHEDULED)
        pushed += 1
        when = "now" if p.get("publish_now") else p["scheduled"].replace("T", " ")
        print(f"  scheduled {p['id']} for {when} via {poster.name}")
    if not args.dry_run:
        print(f"\n{pushed} post(s) scheduled." + (f" {later} more wait in queue/ until closer to their slot."
                                                 if later else ""))
    return 0


def cmd_check(_args):
    """Verify the Zernio key and TikTok connection, then have Zernio validate the next queued
    post without publishing it (dryRun)."""
    cfg = load_config()
    if cfg["poster"] != "zernio":
        print('check works with "poster": "zernio" only.')
        return 1
    try:
        z = get_poster(cfg)
        accounts = z.tiktok_accounts()
    except PostError as e:
        print(e)
        return 1
    print("API key works.")
    if not accounts:
        print("No TikTok account connected yet. Connect it in the Zernio dashboard, then run check again.")
        return 1
    for a in accounts:
        print(f"  TikTok @{a.get('username')}  id={a.get('_id')}  active={a.get('isActive')}"
              f"  type={a.get('tiktokAccountType', '?')}")
    try:
        account = z.account_id()
    except PostError as e:
        print(e)
        return 1
    print(f"Posting to account id {account}")
    for media_type in ("photo", "video"):
        code, info = z.creator_info(media_type)
        levels = info.get("privacyLevels", info) if isinstance(info, dict) else info
        print(f"  {media_type} posts may use privacy levels: {json.dumps(levels)[:300]}")
    if cfg["privacy_level"] not in json.dumps(z.creator_info("photo")[1]):
        print(f'  WARNING: privacy_level "{cfg["privacy_level"]}" was not in the list above.')
    posts = posts_in(QUEUE)
    if not posts:
        print("No queued post to test. Add files to inbox/, run build, then check again.")
        return 0
    p = posts[0]
    print(f"\nAsking Zernio to validate {p['id']} (dry run, nothing is posted)...")
    try:
        code, verdict = z.validate(p)
    except PostError as e:
        print(f"  {e}")
        return 1
    print(f"  HTTP {code}")
    print("  " + json.dumps(verdict, indent=2, ensure_ascii=False)[:3000].replace("\n", "\n  "))
    return 0 if 200 <= code < 300 else 1


def cmd_sync(_args):
    cfg = load_config()
    now = datetime.now()
    pending = [p for p in posts_in(SCHEDULED) if datetime.fromisoformat(p["scheduled"]) <= now]
    if not pending:
        return 0
    posters = {}
    for p in pending:
        name = p.get("upload", {}).get("service", "uploadpost")
        try:
            if name not in posters:
                posters[name] = get_poster(dict(cfg, poster=name))
            state, info, note = posters[name].status(p)
        except Exception as e:
            print(f"  could not check {p['id']}: {e}")
            continue
        p["status"] = state
        if state == "posted":
            p["posted"] = now.isoformat(timespec="minutes")
            p["url"] = info
            if note:
                p["note"] = note
            write_post(p)
            move_post(p, POSTED)
            print(f"  posted {p['id']}  {info or '(link not ready yet)'}  {note or ''}")
        elif state == "failed":
            p["error"] = info
            write_post(p)
            move_post(p, FAILED)
            print(f"  FAILED on TikTok {p['id']}: {info}")
        else:
            write_post(p)
            print(f"  waiting {p['id']}: {info}")
    return 0


class Tee:
    def __init__(self, *streams):
        self.streams = [s for s in streams if s is not None]

    def write(self, text):
        for s in self.streams:
            s.write(text)

    def flush(self):
        for s in self.streams:
            s.flush()


def notify(title, message, cfg):
    """Show a Windows notification, so a problem in an unattended run gets seen. Returns False
    where none can be shown (other systems, "notify" off in config.json, or an error)."""
    if os.name != "nt" or not cfg.get("notify", True):
        return False
    from xml.sax.saxutils import escape
    xml = (f'<toast><visual><binding template="ToastGeneric"><text>{escape(title)}</text>'
           f'<text>{escape(message)}</text></binding></visual></toast>')
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime] | Out-Null; "
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml($env:AUTOPOST_TOAST); "
        r"$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show("
        "[Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                           env=dict(os.environ, AUTOPOST_TOAST=xml), capture_output=True, text=True,
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def send_alerts(alerts, cfg):
    """alerts: (kind, message) pairs. Crashes and refused videos always alert; running low
    alerts at most once a day."""
    if not alerts:
        return
    state = load_state()
    sent = state.setdefault("alerted", {})
    today = datetime.now().date().isoformat()
    for kind, message in alerts:
        if kind == "low" and sent.get("low") == today:
            continue
        shown = notify("Post factory", message, cfg)
        if shown:
            sent[kind] = today
        print(f"alert {'shown' if shown else 'not shown'}: {message}")
    save_state(state)


def cmd_auto(_args):
    """What the daily Windows task runs: build, push, sync, then report stock. Anything that
    needs the user (a crash, a refused video, running low) also pops up a notification."""
    cfg = load_config()
    LOGS.mkdir(exist_ok=True)
    run, alerts = io.StringIO(), []
    with open(LOGS / "auto.log", "a", encoding="utf-8") as log:
        real_stdout = sys.stdout
        sys.stdout = Tee(real_stdout, log, run)
        try:
            print(f"\n===== {datetime.now():%Y-%m-%d %H:%M} =====")
            cmd_build(argparse.Namespace(all=False, dry_run=False))
            code = cmd_push(argparse.Namespace(dry_run=False, ids=[], now=None))
            cmd_sync(None)
            n, last, low = runway(cfg)
            print(f"{n} upcoming post(s)" + (f", content lasts until {last:%a %d %b %H:%M}" if last else ""))
            if low:
                print(f"LOW STOCK: less than {cfg['low_stock_days']} day(s) of posts left. Add files to inbox/.")
                alerts.append(("low", (f"Your videos run out on {last:%A %d %B}." if last else "There are no videos left.")
                               + " Add images to the inbox."))
            failed = [line.strip() for line in run.getvalue().splitlines() if "FAILED" in line]
            if failed:
                alerts.append(("failed", f"{len(failed)} video(s) failed. {failed[0][:160]}"))
            return code
        except Exception:
            # pythonw has no console, so a crash would vanish: put the traceback in the log.
            import traceback
            print("CRASHED:\n" + traceback.format_exc())
            alerts.append(("crash", "The automatic run crashed. The reason is in logs/auto.log."))
            return 1
        finally:
            send_alerts(alerts, cfg)
            sys.stdout = real_stdout


def copy_to_clipboard(text):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(text)
        tmp = f.name
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"Get-Content -Raw -Encoding UTF8 -LiteralPath '{tmp}' | Set-Clipboard"],
            check=True, capture_output=True,
        )
        return True
    except Exception:
        return False
    finally:
        os.unlink(tmp)


def cmd_next(args):
    cfg = load_config()
    posts = queued_posts()
    if not posts:
        print("Queue is empty. Add to inbox and run `python autopost.py build`.")
        return
    p = posts[0]
    caption = (p["_dir"] / "caption.txt").read_text(encoding="utf-8").strip()
    print(f"NEXT: {p['id']}  (scheduled {p['scheduled'].replace('T', ' ')})")
    print(f"Type: {p['type']}  Files: {', '.join(p['files'])}")
    print(f"Folder: {p['_dir']}\n")
    print("Caption:\n" + caption + "\n")
    if copy_to_clipboard(caption):
        print("Caption copied to clipboard.")
    print("\nChecklist:")
    if p["type"] == "slideshow":
        print("  - Upload the slides in order (01, 02, ...) as a photo post")
    else:
        print("  - Upload video.mp4")
    print("  - Paste the caption, then add a sound in TikTok")
    if cfg["ai_label_reminder"]:
        print("  - Turn on 'AI-generated content' (More options) if the images are AI")
    print("  - Then run: python autopost.py done")
    if not args.no_open:
        os.startfile(p["_dir"])


def cmd_done(args):
    posts = queued_posts()
    if not posts:
        print("Queue is empty.")
        return
    p = next((x for x in posts if x["id"] == args.id), None) if args.id else posts[0]
    if p is None:
        print("No queued post with id", args.id)
        return
    POSTED.mkdir(exist_ok=True)
    meta = p["_dir"] / "post.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["posted"] = datetime.now().isoformat(timespec="minutes")
    meta.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    shutil.move(str(p["_dir"]), str(POSTED / p["id"]))
    print(f"Marked posted: {p['id']}  ({len(posts) - 1} left in queue)")


# Commands that render or move posts. Two at once (say the 21:00 task while you run a build)
# could render the same inbox folder twice, so they take turns.
WRITERS = {"build", "restyle", "reschedule", "push", "sync", "auto", "done"}


class run_lock:
    """An OS file lock on .autopost.lock: freed by the OS even if the process dies, so it never goes stale."""

    def __enter__(self):
        self.f = open(ROOT / ".autopost.lock", "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def __exit__(self, *exc):
        self.f.close()  # closing the handle releases the lock
        return False


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="TikTok Automation: beat-synced slideshow videos, posted on a schedule")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="turn inbox files into queued posts")
    b.add_argument("--all", action="store_true", help="also post leftover images below min_slides")
    b.add_argument("--dry-run", action="store_true", help="show what would be made")
    r = sub.add_parser("restyle", help="re-render queued posts with the current text/font settings")
    r.add_argument("ids", nargs="*", help="only posts whose id contains one of these")
    r.add_argument("--sound", help="use this file from sounds/ for the restyled posts")
    sub.add_parser("list", help="show queued and scheduled posts")
    p = sub.add_parser("push", help="schedule queued posts on TikTok via the configured service")
    p.add_argument("--dry-run", action="store_true", help="print the requests, send nothing")
    p.add_argument("--now", metavar="ID", help="publish this one queued post right away")
    p.add_argument("ids", nargs="*", help="only push posts whose id contains one of these")
    sub.add_parser("reschedule", help="re-pack queued posts into the next free slots, weekday hooks on their day")
    db = sub.add_parser("dashboard", help="open a local dashboard of everything (queue, schedule, stats)")
    db.add_argument("--port", type=int, default=8765)
    db.add_argument("--no-open", action="store_true", help="don't open the browser")
    sub.add_parser("sync", help="check which scheduled posts went live")
    sub.add_parser("check", help="verify the Zernio key/account and dry-run the next post")
    sub.add_parser("auto", help="build + push + sync (for the daily task)")
    n = sub.add_parser("next", help="manual mode: open the next post and copy its caption")
    n.add_argument("--no-open", action="store_true", help="don't open the folder")
    d = sub.add_parser("done", help="manual mode: mark the next (or given) post as posted")
    d.add_argument("id", nargs="?")
    args = ap.parse_args()
    commands = {"build": cmd_build, "restyle": cmd_restyle, "reschedule": cmd_reschedule, "dashboard": cmd_dashboard, "list": cmd_list, "push": cmd_push, "sync": cmd_sync, "check": cmd_check,
                "auto": cmd_auto, "next": cmd_next, "done": cmd_done}
    if args.cmd in WRITERS:
        with run_lock() as free:
            if not free:
                msg = f"Another autopost.py {'/'.join(sorted(WRITERS))} run is busy; try again when it ends."
                if args.cmd == "auto":  # the scheduled task: note it in the log and try next time
                    LOGS.mkdir(exist_ok=True)
                    with open(LOGS / "auto.log", "a", encoding="utf-8") as log:
                        log.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M} =====\nskipped: {msg}\n")
                print(msg)
                sys.exit(0 if args.cmd == "auto" else 1)
            sys.exit(commands[args.cmd](args) or 0)
    sys.exit(commands[args.cmd](args) or 0)


if __name__ == "__main__":
    main()
