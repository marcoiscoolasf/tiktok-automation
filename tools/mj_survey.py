"""Survey a Midjourney export folder: group files by job, read prompts from the
filenames, check sizes, and draw contact sheets (one row per job) for review.

usage: python tools/mj_survey.py <export_dir> <sheet_dir>
Writes <sheet_dir>/jobs.json and <sheet_dir>/sheet_XX.jpg.
"""
import json
import re
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

NAME = re.compile(r"^(?P<prompt>.+?)_(?P<job>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
                  r"(?:_(?P<idx>\d+))?\.(?P<ext>\w+)$")


def clean_prompt(raw):
    text = raw.split("_--")[0]  # drop --ar / --profile flags
    return text.replace("_", " ").strip()


def video_seconds(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    try:
        return round(float(r.stdout.strip()), 1)
    except ValueError:
        return None


def main(export_dir, sheet_dir):
    export_dir, sheet_dir = Path(export_dir), Path(sheet_dir)
    sheet_dir.mkdir(parents=True, exist_ok=True)
    jobs = OrderedDict()
    unmatched = []
    for f in sorted(export_dir.iterdir()):
        if not f.is_file():
            continue
        m = NAME.match(f.name)
        if not m:
            unmatched.append(f.name)
            continue
        job = jobs.setdefault(m["job"], {"job": m["job"], "prompt": clean_prompt(m["prompt"]),
                                          "images": [], "videos": []})
        if m["ext"].lower() == "mp4":
            job["videos"].append({"file": f.name, "seconds": video_seconds(f)})
        else:
            with Image.open(f) as im:
                job["images"].append({"file": f.name, "size": im.size})
    (sheet_dir / "jobs.json").write_text(json.dumps(list(jobs.values()), indent=1), encoding="utf-8")

    n_img = sum(len(j["images"]) for j in jobs.values())
    n_vid = sum(len(j["videos"]) for j in jobs.values())
    sizes = {}
    for j in jobs.values():
        for i in j["images"]:
            sizes[tuple(i["size"])] = sizes.get(tuple(i["size"]), 0) + 1
    print(f"jobs: {len(jobs)}  images: {n_img}  videos: {n_vid}  unmatched names: {len(unmatched)}")
    print("image sizes:", {f"{w}x{h}": c for (w, h), c in sizes.items()})
    for u in unmatched[:10]:
        print("  unmatched:", u)

    # contact sheets: 10 jobs per sheet, 4 thumbs per row, job number on the left
    image_jobs = [j for j in jobs.values() if j["images"]]
    tw, th, label_w, per_sheet = 135, 240, 40, 10
    font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 20)
    for s in range(0, len(image_jobs), per_sheet):
        chunk = image_jobs[s:s + per_sheet]
        sheet = Image.new("RGB", (label_w + 4 * tw, th * len(chunk)), (20, 20, 20))
        d = ImageDraw.Draw(sheet)
        for r, j in enumerate(chunk):
            d.text((6, r * th + 8), str(s + r), fill="white", font=font)
            for c, i in enumerate(sorted(j["images"], key=lambda x: x["file"])[:4]):
                with Image.open(export_dir / i["file"]) as im:
                    sheet.paste(im.convert("RGB").resize((tw, th)), (label_w + c * tw, r * th))
        out = sheet_dir / f"sheet_{s // per_sheet:02d}.jpg"
        sheet.save(out, quality=80)
    print(f"sheets: {(len(image_jobs) + per_sheet - 1) // per_sheet} in {sheet_dir}")
    print("\nprompts:")
    for n, j in enumerate(image_jobs):
        print(f"{n:3d} [{len(j['images'])}] {j['prompt'][:90]}")
    for j in jobs.values():
        for v in j["videos"]:
            print(f"VIDEO {v['seconds']}s  {j['prompt'][:80]}  ({v['file'][-12:]})")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
