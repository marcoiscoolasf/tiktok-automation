"""Turn a surveyed Midjourney export into themed slideshow folders in inbox/.

usage: python tools/mj_curate.py <plan.json> --round N [--dry-run]

Each set in the plan becomes inbox/<prefix><NN>_<name>-r<N>/ with hook.txt (and caption.txt,
sound.txt, labels.txt, music.txt if given). A set is assembled in a hidden inbox/_incoming
folder and moved into place only when complete, so the daily task never builds half a set. For every scene, round 1 copies its best variation (brightest and most contrasty,
so murky ones sink), round 2 the second best, and so on. Files are copied, so the export
stays intact for later rounds.

A plan names one export ("export" + "jobs_file", scenes are numbers) or several under
"sources": {"s3": {"export": ..., "jobs_file": ...}, ...}, with scenes written "s3:12".
"""
import argparse
import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent


def score(path):
    with Image.open(path) as im:
        g = np.asarray(im.convert("L").resize((96, 172)), dtype=np.float32)
    mean, std = g.mean(), g.std()
    return std + 0.6 * mean - (40 if mean < 30 else 0)  # very dark frames lose


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan")
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", help="make just this set (by name), e.g. to redo one slideshow")
    args = ap.parse_args()

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    sources = dict(plan.get("sources", {}))
    if "export" in plan:
        sources[None] = {"export": plan["export"], "jobs_file": plan["jobs_file"]}
    for src in sources.values():
        src["dir"] = ROOT / src["export"]
        src["jobs"] = [j for j in json.loads((ROOT / src["jobs_file"]).read_text(encoding="utf-8")) if j["images"]]

    def scene(ref):
        """(export folder, job) for a scene number, or "s3:12" when the plan has several sources."""
        key, _, idx = str(ref).rpartition(":")
        src = sources.get(key or None)
        if src is None:
            raise SystemExit(f"scene {ref!r}: no source {key!r} in the plan")
        return src["dir"], src["jobs"][int(idx)]

    excluded = {str(x) for x in plan.get("excluded", {}).get("scenes", [])}
    inbox = ROOT / "inbox"
    prefix = plan.get("prefix", "")
    sounds = {f.name for f in (ROOT / "sounds").glob("*")} if (ROOT / "sounds").exists() else set()
    total = 0
    for n, s in enumerate(plan["sets"], 1):
        if args.only and s["name"] != args.only:
            continue
        folder = inbox / f"{prefix}{n:02d}_{s['name']}-r{args.round}"
        if folder.exists() or (inbox / "_used" / folder.name).exists():
            print(f"{folder.name:<28} already made, skipping")
            continue
        if s.get("labels") and len(s["labels"]) != len(s["scenes"]):
            raise SystemExit(f"set {s['name']}: {len(s['labels'])} labels for {len(s['scenes'])} scenes")
        if s.get("music") and s["music"] not in plan.get("music", {}):
            raise SystemExit(f"set {s['name']}: unknown music {s['music']!r}")
        if s.get("sound") and s["sound"] not in sounds:
            raise SystemExit(f"set {s['name']}: sound {s['sound']!r} is not in sounds/")
        picks = []
        for ref in s["scenes"]:
            if str(ref) in excluded:
                raise SystemExit(f"set {s['name']} uses excluded scene {ref}")
            export, job = scene(ref)
            files = sorted((export / i["file"] for i in job["images"]), key=lambda f: -score(f))
            picks.append(files[(args.round - 1) % len(files)])
        total += len(picks)
        print(f"{folder.name:<28} {len(picks)} slides  hook: {s['hook']}")
        if args.dry_run:
            continue
        tmp = inbox / "_incoming" / folder.name
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        for k, f in enumerate(picks, 1):
            shutil.copy2(f, tmp / f"{k:02d}_{f.name}")
        (tmp / "hook.txt").write_text(s["hook"], encoding="utf-8")
        if s.get("caption"):
            (tmp / "caption.txt").write_text(s["caption"], encoding="utf-8")
        if s.get("sound"):
            (tmp / "sound.txt").write_text(s["sound"], encoding="utf-8")
        if s.get("labels"):
            (tmp / "labels.txt").write_text("\n".join(s["labels"]), encoding="utf-8")
        if s.get("music"):
            track = plan["music"][s["music"]]
            (tmp / "music.txt").write_text(f"{track['id']} | {track['name']}", encoding="utf-8")
        tmp.rename(folder)  # one step: the set appears in inbox/ complete
    print(f"\n{len(plan['sets'])} slideshows, {total} images, round {args.round}")


if __name__ == "__main__":
    main()
