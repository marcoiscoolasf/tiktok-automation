"""Make sets of images in a fixed style with GPT Image (the gptimage tool, through a ChatGPT plan).

    python tools/gpt_images.py plan.json                 # make every image the plan asks for
    python tools/gpt_images.py plan.json --only storm    # only sets whose name contains "storm"
    python tools/gpt_images.py plan.json --add storm     # put a finished set in inbox/ to become a video

plan.json lists sets of plain scenes; the look comes from STYLES below plus the images in
references/<style>/, which are sent along as style examples:

    {"sets": [{"name": "storm-watch", "style": "pixel", "hook": "how it feels during ... >>",
               "scenes": [{"name": "a_witch_watching_lightning", "prompt": "a witch on a cliff ..."}]}]}

Images land in gpt_images/<set>/. Ones that exist are skipped, so a stopped run picks up where it
was; to redo one, delete it and run again. Needs https://github.com/Connected-Mate/gptimage in
~/gptimage (or GPTIMAGE_DIR) and a signed-in ChatGPT account.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "gpt_images"
REFS = ROOT / "references"
GPTIMAGE = Path(os.environ.get("GPTIMAGE_DIR", Path.home() / "gptimage"))
SIZE = "1152x2048"  # exactly 9:16

STYLES = {
    "pixel": """Detailed 16-bit pixel art, like a hand-drawn background from an early-1990s fantasy adventure game.
PIXELS: low resolution, one consistent grid of big, clearly visible square pixels, about 270 pixels across the
width of the image. Bold flat patches of colour with jagged stair-stepped edges, three or four tones per material.
Leaves, rock and cloth are loose blotchy clusters of pixels, never thin drawn lines or outlines. Scattered
dithering in the sky. About 48 colours. No smooth gradients, no blur, no anti-aliasing.
COMPOSITION: open and airy. Half the picture is sky or a grand distant view. A few big simple shapes, one clear
point of interest, lots of depth, nothing cluttered.
COLOUR AND LIGHT: clear outdoor light in slightly faded, earthy colours: dusty teal and grey-blue skies, huge
sculpted cream cumulus clouds, olive and forest greens (never lime), deep blue-green shadows, with accents of
brick red and burnt orange. The scene says the time of day. One side sunlit, the other in deep cool shadow, and
the nearest foreground dark.
CHARACTER: one or two small characters, natural adult proportions, calmly doing one simple thing.
AVOID: dark brown interiors, machinery, clutter, small busy detail everywhere, photorealism, smooth digital
painting, chibi characters, modern flat pixel art, text, letters, watermark, border.""",
}


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def full_prompt(style, scene, n_refs):
    refs = (f"The {n_refs} attached images are style references only. Match their rendering, colours, light, "
            "texture, sharpness and openness exactly, as if this were another picture from the same series. The "
            "place, subject, camera angle and layout must be new: do not repeat anything shown in them.\n\n") if n_refs else ""
    return ("A TALL VERTICAL picture in 9:16 portrait format for a phone screen. Keep characters and the main "
            f"subject well away from the left and right edges.\n\n{refs}SCENE: {scene}\n\nSTYLE: {STYLES[style]}")


def make(job):
    out, style, scene, again = job
    refs = sorted((REFS / style).glob("*.png"))[:4]
    cmd = ["node", str(GPTIMAGE / "src" / "gen.js"), "--prompt", full_prompt(style, scene, len(refs)),
           "--out", str(out), "--size", SIZE, "--quality", "high"]
    for r in refs:
        cmd += ["--ref", str(r)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    except subprocess.TimeoutExpired:
        return out, "timed out"
    if not out.exists():
        return out, r.stderr.strip()[-300:] or "no image came back"
    with Image.open(out) as im:
        wide = im.width >= im.height
    if wide:  # it sometimes ignores the size asked for, and a sideways image is no use in a video
        out.unlink()
        return make((out, style, scene, False)) if again else (out, "came out sideways twice")
    return out, None


def add_to_inbox(s):
    """Copy a finished set into inbox/ in one move, so a build never sees half of it."""
    images = sorted((OUT / s["name"]).glob("*.png"))
    if not images:
        raise SystemExit(f"{s['name']} has no images yet")
    tmp, dest = ROOT / "inbox" / "_incoming" / s["name"], ROOT / "inbox" / s["name"]
    if dest.exists() or tmp.exists():
        raise SystemExit(f"{dest} is already there")
    tmp.mkdir(parents=True)
    for f in images:
        shutil.copy2(f, tmp / f.name)
    for key in ("hook", "caption", "sound"):  # without these, ones that fit the images are picked
        if s.get(key):
            (tmp / f"{key}.txt").write_text(s[key], encoding="utf-8")
    tmp.rename(dest)
    print(f"added {s['name']}: {len(images)} images")


def main():
    ap = argparse.ArgumentParser(description="Make sets of images in a fixed style with GPT Image")
    ap.add_argument("plan", type=Path)
    ap.add_argument("--only", help="only sets whose name contains this")
    ap.add_argument("--add", metavar="SET", help="put finished sets whose name contains this in inbox/")
    ap.add_argument("--jobs", type=int, default=2, help="images at a time (more can hit your plan's limit)")
    args = ap.parse_args()
    sets = json.loads(args.plan.read_text(encoding="utf-8"))["sets"]
    want = args.add or args.only
    sets = [s for s in sets if not want or want in s["name"]]
    if args.add:
        for s in sets:
            add_to_inbox(s)
        return 0
    jobs = []
    for s in sets:
        if s["style"] not in STYLES:
            raise SystemExit(f"{s['name']}: unknown style {s['style']!r} (use {' or '.join(STYLES)})")
        (OUT / s["name"]).mkdir(parents=True, exist_ok=True)
        for i, scene in enumerate(s["scenes"], 1):
            out = OUT / s["name"] / f"{i:02d}_{slug(scene['name'])}.png"
            if not out.exists():
                jobs.append((out, s["style"], scene["prompt"], True))
    print(f"{len(jobs)} image(s) to make")
    failed, stop = 0, False
    with ThreadPoolExecutor(max(1, args.jobs)) as pool:
        for out, error in pool.map(lambda j: (j[0], "skipped") if stop else make(j), jobs):
            print(f"  {'FAILED ' + error if error else 'made'}  {out.relative_to(ROOT)}", flush=True)
            failed += bool(error)
            if error and re.search(r"\b(401|403|429)\b|limit", error):
                stop = True  # signed out or over the plan's limit: the rest would fail too
    print(f"{len(jobs) - failed} made, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
