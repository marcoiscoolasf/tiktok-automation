"""The local dashboard: `python autopost.py dashboard`.

Serves one page on http://127.0.0.1:<port> that shows everything the pipeline knows:
queue, schedule, what is on TikTok, what went live, sounds, inbox, the Midjourney library,
hooks and captions, the daily task and its logs, plus live account stats and per-post
analytics from Zernio (followers are recorded locally over time). Read-only, except the
"Check what went live" button, which runs `sync` (records which scheduled posts went live).
It listens on 127.0.0.1 only, and never sends the API key to the page.
"""
import contextlib
import io
import json
import mimetypes
import re
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent


def win_time(s):
    """schtasks prints times in the Windows short date format; return ISO, or None."""
    nums = re.findall(r"\d+", s or "")
    if len(nums) < 5:
        return None
    order = "dd/mm/yyyy"
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as k:
            order = winreg.QueryValueEx(k, "sShortDate")[0].lower().strip()
    except Exception:
        pass
    a, b, c = (int(x) for x in nums[:3])
    if order.startswith("y"):
        y, m, d = a, b, c
    elif order.startswith("m"):
        m, d, y = a, b, c
    else:
        d, m, y = a, b, c
    h, mi = int(nums[3]), int(nums[4])
    sec = int(nums[5]) if len(nums) > 5 else 0
    up = s.upper()
    if "PM" in up and h < 12:
        h += 12
    elif "AM" in up and h == 12:
        h = 0
    try:
        t = datetime(y, m, d, h, mi, sec)
    except ValueError:
        return None
    return t.isoformat() if t.year >= 2000 else None  # "never run" shows as 1999


class Dashboard:
    def __init__(self, app):
        self.f = app
        self.stages = {"queue": app.QUEUE, "scheduled": app.SCHEDULED,
                       "posted": app.POSTED, "failed": app.FAILED}
        self.thumbs = app.ROOT / ".cache" / "thumbs"
        self._live = (0.0, None)
        self._lock = threading.Lock()
        self._lib = {}  # session dir -> (jobs.json mtime, jobs with full prompts)
        self.history = app.ROOT / ".cache" / "account_history.json"

    # ------------------------------------------------------------ local state
    def post_json(self, p, stage):
        d = p["_dir"].name
        video = next((f for f in p["files"] if f.endswith(".mp4")), None)
        return {
            "stage": "removed" if p.get("removed") else stage,
            "dir": d, "id": p["id"], "scheduled": p["scheduled"], "type": p["type"],
            "format": p.get("format") or p["type"], "hook": p.get("hook", ""),
            "caption": p.get("caption", ""), "hashtags": p.get("hashtags", []),
            "sound": p.get("sound"), "music": (p.get("music") or {}).get("name"),
            "files": p["files"], "sources": len(p.get("sources", [])),
            "source_names": [re.sub(r"^\d{2}_", "", x) for x in p.get("sources", [])],
            "created": p.get("created"), "restyled": p.get("restyled"),
            "upload": {k: v for k, v in (p.get("upload") or {}).items() if k in ("service", "post_id", "status", "sent")},
            "status": p.get("status"), "url": p.get("url"), "posted": p.get("posted"),
            "error": p.get("error"), "removed": p.get("removed"), "publish_now": p.get("publish_now"),
            "thumb": f"/thumb/{stage}/{d}",
            "video": f"/media/{stage}/{d}/{video}" if video else None,
            "images": [f"/media/{stage}/{d}/{f}" for f in p["files"] if f.endswith(".jpg")],
        }

    def task_status(self):
        if sys.platform != "win32":
            return {"supported": False}
        try:
            name = self.f.load_config().get("task_name") or "TikTok auto-post"
            r = subprocess.run(["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"],
                               capture_output=True, text=True, timeout=10)
        except Exception as e:
            return {"supported": True, "registered": False, "error": str(e)}
        if r.returncode != 0:
            return {"supported": True, "registered": False}
        info = {}
        for line in r.stdout.splitlines():
            k, _, v = line.partition(":")
            info.setdefault(k.strip(), v.strip())
        return {"supported": True, "registered": True, "status": info.get("Status"),
                "next_run": info.get("Next Run Time"), "last_run": info.get("Last Run Time"),
                "next_iso": win_time(info.get("Next Run Time")),
                "last_iso": win_time(info.get("Last Run Time")),
                "last_result": info.get("Last Result")}

    def sounds(self, cfg, posts):
        out = []
        for f in self.f.sound_pool(cfg):
            try:
                bpm, first, dur = self.f.beat_info(f)
                mood = self.f.sound_mood(f, cfg)
                every = self.f.beats_per_slide(60 / bpm, cfg)
            except Exception:
                bpm, dur, mood, every = None, None, None, None
            uses = [p for p in posts if p.get("sound") == f.name]
            out.append({
                "name": f.name, "url": f"/sound/{f.name}", "bpm": round(bpm) if bpm else None,
                "peaks": self.peaks(f),
                "duration": round(dur, 1) if dur else None,
                "mood": mood, "cut_every": every,
                "upcoming": sum(1 for p in uses if p["stage"] in ("queue", "scheduled")),
                "posted": sum(1 for p in uses if p["stage"] == "posted"),
            })
        return out

    def peaks(self, path, bins=72):
        """Loudness of the sound in `bins` slices (0..1), for the waveform on the Sounds tab."""
        key = (str(path), path.stat().st_mtime)
        cache = self.__dict__.setdefault("_peaks", {})
        if key not in cache:
            try:
                import numpy as np
                raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "4000", "-f", "s16le", "-"],
                                     capture_output=True, timeout=60).stdout
                a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
                chunks = np.array_split(a, bins) if a.size >= bins else []
                rms = np.array([np.sqrt(np.mean(c ** 2)) for c in chunks]) if len(chunks) else np.zeros(0)
                cache[key] = [round(float(x), 3) for x in (rms / rms.max() if rms.size and rms.max() > 0 else rms)]
            except Exception:
                cache[key] = []
        return cache[key]

    def inbox(self):
        inbox = self.f.INBOX
        out = []
        if not inbox.exists():
            return out
        for d in sorted(x for x in inbox.iterdir() if x.is_dir() and not x.name.startswith("_")):
            files = [x for x in d.iterdir() if x.is_file()]
            out.append({
                "name": d.name,
                "images": sum(1 for x in files if x.suffix.lower() in self.f.IMG_EXT),
                "videos": sum(1 for x in files if x.suffix.lower() in self.f.VID_EXT),
                "overrides": sorted(x.name for x in files if x.suffix == ".txt"),
            })
        loose = [x for x in inbox.iterdir() if x.is_file()]
        if loose:
            out.append({"name": "(loose files)", "images": sum(1 for x in loose if x.suffix.lower() in self.f.IMG_EXT),
                        "videos": sum(1 for x in loose if x.suffix.lower() in self.f.VID_EXT), "overrides": []})
        return out

    def state(self):
        f = self.f
        cfg = f.load_config()
        st = f.load_state()
        posts = []
        for stage, folder in self.stages.items():
            if folder.exists():
                posts += [self.post_json(p, stage) for p in f.posts_in(folder)]
        n, last, low = f.runway(cfg)
        log = f.LOGS / "auto.log"
        log_tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-80:] if log.exists() else []
        hooks = f.read_lines(f.HOOKS)
        captions = f.read_lines(f.CAPTIONS)
        upcoming_days = {}
        for p in posts:
            if p["stage"] in ("queue", "scheduled"):
                day = p["scheduled"][:10]
                upcoming_days[day] = upcoming_days.get(day, 0) + 1
        return {
            "now": datetime.now().isoformat(timespec="seconds"),
            "config": cfg,
            "key_set": bool(f.env_value("ZERNIO_API_KEY" if cfg["poster"] == "zernio" else "UPLOADPOST_API_KEY")),
            "runway": {"upcoming": n, "last": last.isoformat(timespec="minutes") if last else None, "low": low},
            "posts": posts,
            "sounds": self.sounds(cfg, posts),
            "inbox": self.inbox(),
            "hooks": {"pool": len(hooks), "used_recently": len(set(st.get("used_hooks", [])) & set(hooks)),
                      "list": hooks, "used": st.get("used_hooks", [])},
            "captions": {"pool": len(captions), "list": captions, "used": st.get("used_captions", [])},
            "logs": sorted((x.name for x in f.LOGS.glob("*.log")), key=lambda n: n != "auto.log") if f.LOGS.exists() else [],
            "history": self.account_history(),
            "busiest_day": max(upcoming_days.values(), default=0),
            "task": self.task_status(),
            "log": log_tail,
        }

    def account_history(self):
        try:
            return json.loads(self.history.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def record_account(self, acct):
        """Keep a local follower/likes history: Zernio only gives today's numbers."""
        if not acct or acct.get("followers") is None:
            return
        hist = self.account_history()
        snap = {"t": datetime.now().isoformat(timespec="minutes"), "followers": acct.get("followers"),
                "likes": acct.get("likes"), "videos": acct.get("videos")}
        last = hist[-1] if hist else None
        same = last and all(last.get(k) == snap[k] for k in ("followers", "likes", "videos"))
        if last and same and datetime.fromisoformat(snap["t"]) - datetime.fromisoformat(last["t"]) < timedelta(hours=6):
            return
        hist = (hist + [snap])[-5000:]
        self.history.parent.mkdir(parents=True, exist_ok=True)
        self.history.write_text(json.dumps(hist), encoding="utf-8")

    def log(self, name):
        path = self.f.LOGS / name
        if not re.fullmatch(r"[\w.\-]+\.log", name) or not path.is_file():
            return None
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-600:]

    # ------------------------------------------------------------ Midjourney library
    def _session_jobs(self, d):
        """Jobs of one export folder, with the full prompt from each first image's metadata."""
        n = d.name.split("_", 1)[1]
        jobs_file = d.parent / ("_review" if n == "1" else f"_review{n}") / "jobs.json"
        mtime = jobs_file.stat().st_mtime if jobs_file.exists() else d.stat().st_mtime
        cached = self._lib.get(d.name)
        if cached and cached[0] == mtime:
            return cached[1]
        if jobs_file.exists():
            raw = json.loads(jobs_file.read_text(encoding="utf-8"))
        else:  # no survey yet: group the files by their Midjourney job id
            groups = {}
            for x in sorted(d.glob("*.png")):
                m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", x.name)
                groups.setdefault(m.group(0) if m else x.stem, []).append({"file": x.name})
            raw = [{"prompt": "", "images": v} for v in groups.values()]
        jobs = []
        from PIL import Image
        for i, j in enumerate(raw):
            files = [im["file"] for im in j.get("images", [])]
            if not files:
                continue
            prompt = j.get("prompt", "")
            try:
                with Image.open(d / files[0]) as im:
                    desc = im.info.get("Description", "")
                if desc:
                    prompt = re.sub(r"\s*--.*$", "", desc.split(" Job ID")[0])
            except OSError:
                pass
            prompt = re.sub(r"^\d+\.\s*", "", prompt).strip()
            jobs.append({"i": i, "prompt": prompt, "files": files})
        self._lib[d.name] = (mtime, jobs)
        return jobs

    def library(self):
        f = self.f
        used = {}
        for stage, folder in self.stages.items():
            if not folder.exists():
                continue
            for p in f.posts_in(folder):
                ref = {"dir": p["_dir"].name, "stage": "removed" if p.get("removed") else stage,
                       "hook": p.get("hook", ""), "scheduled": p["scheduled"]}
                for x in p.get("sources", []):
                    used.setdefault(re.sub(r"^\d{2}_", "", x), []).append(ref)
        waiting = set()
        if f.INBOX.exists():
            for d in f.INBOX.iterdir():
                if d.is_dir() and not d.name.startswith("_"):
                    waiting |= {re.sub(r"^\d{2}_", "", x.name) for x in d.iterdir()}
        exp = f.ROOT / "midjourney_export"
        sessions = []
        dirs = sorted(exp.glob("session_*"), key=lambda x: int(re.sub(r"\D", "", x.name) or 0)) if exp.exists() else []
        for d in dirs:
            jobs = []
            for j in self._session_jobs(d):
                uses = [dict(u, file=x) for x in j["files"] for u in used.get(x, [])]
                shown = uses[0]["file"] if uses else j["files"][0]
                jobs.append({"i": j["i"], "prompt": j["prompt"], "variants": len(j["files"]),
                             "thumb": f"/libthumb/{d.name}/{shown}", "used": uses,
                             "waiting": any(x in waiting for x in j["files"])})
            sessions.append({"name": d.name, "jobs": jobs, "images": sum(j["variants"] for j in jobs),
                             "used": sum(1 for j in jobs if j["used"]), "waiting": sum(1 for j in jobs if j["waiting"] and not j["used"])})
        plans = []
        ids = {p["id"][16:]: p for st, folder in self.stages.items() if folder.exists() for p in f.posts_in(folder)}
        for pf in sorted((f.ROOT / "tools").glob("mj_plan_*.json")):
            try:
                plan = json.loads(pf.read_text(encoding="utf-8"))
            except ValueError:
                continue
            sets = []
            for n, st in enumerate(plan.get("sets", []), 1):
                base = f"{plan.get('prefix', '')}{n:02d}_{st['name']}"
                rounds = [r for r in range(1, 6) if f.slug(f"{base}-r{r}") in ids]
                sets.append({"name": st["name"], "hook": st.get("hook", ""), "caption": st.get("caption", ""),
                             "sound": st.get("sound"), "scenes": len(st.get("scenes", [])), "rounds": rounds})
            plans.append({"file": pf.name, "note": plan.get("note", ""), "sets": sets})
        return {"sessions": sessions, "plans": plans}

    def warm_library(self):
        """Make the library thumbnails in the background, so the Library tab opens fast."""
        try:
            for sess in self.library()["sessions"]:
                for j in sess["jobs"]:
                    self.lib_thumb(sess["name"], j["thumb"].rsplit("/", 1)[1])
        except Exception:
            pass

    def lib_thumb(self, session, name):
        exp = (self.f.ROOT / "midjourney_export").resolve()
        if not re.fullmatch(r"session_\d+", session) or not re.fullmatch(r"[\w.\-]+\.(png|jpg|jpeg|webp)", name, re.I):
            return None
        src = (exp / session / name).resolve()
        if src.parent.parent != exp or not src.is_file():
            return None
        cached = self.thumbs / "lib" / session / (src.stem + ".jpg")
        if not cached.exists():
            from PIL import Image
            cached.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(src) as im:
                im = im.convert("RGB")
                im.thumbnail((300, 400))
                im.save(cached, "JPEG", quality=80)
        return cached

    # ------------------------------------------------------------ Zernio (live)
    def live(self, force=False):
        with self._lock:
            at, data = self._live
            if data and not force and time.time() - at < 300:
                return data
            data = self._fetch_live()
            self._live = (time.time(), data)
            return data

    def _fetch_live(self):
        f = self.f
        cfg = f.load_config()
        out = {"fetched": datetime.now().isoformat(timespec="seconds"), "errors": [],
               "account": None, "statuses": {}, "analytics": [], "has_analytics": None}
        if cfg["poster"] != "zernio":
            out["errors"].append("Live data needs the Zernio poster.")
            return out
        try:
            z = f.get_poster(cfg)
            accounts = [a for a in z.tiktok_accounts() if a.get("isActive", True)]
        except Exception as e:
            out["errors"].append(f"Zernio: {e}")
            return out
        if accounts:
            a = accounts[0]
            extra = ((a.get("metadata") or {}).get("profileData") or {}).get("extraData") or {}
            out["account"] = {
                "username": a.get("username"), "avatar": a.get("profilePicture"),
                "url": a.get("profileUrl"), "followers": a.get("followersCount"),
                "likes": extra.get("likesCount"), "videos": extra.get("videoCount"),
                "following": extra.get("followingCount"),
                "status": a.get("platformStatus"), "needs_reconnect": a.get("needsReconnection"),
                "rate_limited_until": a.get("rateLimitedUntil"),
                "followers_updated": a.get("followersLastUpdated"),
            }
            self.record_account(out["account"])
        for p in f.posts_in(f.SCHEDULED):
            pid = (p.get("upload") or {}).get("post_id")
            if not pid:
                continue
            try:
                r = z._call("GET", f"/posts/{pid}")
                post = r.json().get("post", {}) if r.ok else {}
                leg = next((x for x in post.get("platforms", []) if x.get("platform") == "tiktok"), {})
                out["statuses"][p["_dir"].name] = {
                    "zernio": post.get("status") or f"HTTP {r.status_code}", "tiktok": leg.get("status"),
                    "error": leg.get("errorMessage"), "url": leg.get("platformPostUrl"),
                }
            except Exception as e:
                out["errors"].append(f"status of {p['id']}: {e}")
        try:
            frm = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
            r = z._call("GET", "/analytics", params={"platform": "tiktok", "limit": 100, "fromDate": frm})
            body = r.json() if r.ok else {}
            out["has_analytics"] = body.get("hasAnalyticsAccess", r.ok)
            if r.status_code == 402:
                out["errors"].append("Analytics needs a usage-based Zernio plan or the Analytics add-on.")
            for x in body.get("posts", []):
                a = x.get("analytics") or {}
                out["analytics"].append({
                    "post_id": x.get("_id") or x.get("postId"), "url": x.get("platformPostUrl"),
                    "published": x.get("publishedAt"), "external": x.get("isExternal"),
                    "thumb": x.get("thumbnailUrl"), "content": (x.get("content") or "")[:140],
                    "views": a.get("views"), "likes": a.get("likes"),
                    "comments": a.get("comments"), "shares": a.get("shares"), "saves": a.get("saves"),
                    "kind": x.get("mediaType"), "length": a.get("videoDurationSeconds") or None,
                    # Zernio names these after Instagram, but fills them for TikTok too
                    "watch": (a.get("igReelsAvgWatchTime") or 0) / 1000 or None,
                    "curve": a.get("retentionCurve") or None,  # {"2": 0.3}: 30% still watching at 2 s
                })
            ov = body.get("overview") or {}
            out["analytics_sync"] = ov.get("lastSync")
        except Exception as e:
            out["errors"].append(f"analytics: {e}")
        return out

    def sync(self):
        buf = io.StringIO()
        with self.f.run_lock() as free:
            if not free:
                return "A build or posting run is busy right now. Try again in a minute."
            with contextlib.redirect_stdout(buf):
                try:
                    self.f.cmd_sync(None)
                except Exception as e:
                    print(f"sync failed: {e}")
        with self._lock:
            self._live = (0.0, None)
        return buf.getvalue().strip() or "Nothing was due to check."

    # ------------------------------------------------------------ files
    def post_dir(self, stage, name):
        root = self.stages.get(stage)
        if not root or not re.fullmatch(r"[\w.\-]+", name or ""):
            return None
        d = (root / name).resolve()
        return d if d.parent == root.resolve() and d.is_dir() else None

    def thumb(self, stage, name):
        d = self.post_dir(stage, name)
        if not d:
            return None
        try:
            p = json.loads((d / "post.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        files = p.get("files", [])
        jpg = next((d / x for x in files if x.endswith(".jpg")), None)
        if jpg and jpg.exists():
            src, cached = jpg, self.thumbs / f"{name}.jpg"
        else:
            vid = next((d / x for x in files if x.endswith(".mp4")), None)
            if not vid or not vid.exists():
                return None
            src, cached = vid, self.thumbs / f"{name}.jpg"
        if cached.exists() and cached.stat().st_mtime >= src.stat().st_mtime:
            return cached
        self.thumbs.mkdir(parents=True, exist_ok=True)
        if src.suffix == ".jpg":
            from PIL import Image
            with Image.open(src) as im:
                im.thumbnail((360, 640))
                im.save(cached, "JPEG", quality=82)
        else:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.6", "-i", str(src), "-frames:v", "1",
                            "-vf", "scale=360:-2", "-q:v", "4", str(cached)], capture_output=True)
        return cached if cached.exists() else None


def make_handler(dash):
    class Handler(BaseHTTPRequestHandler):
        server_version = "tiktok-automation-dashboard"

        def log_message(self, *_):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
            elif isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _file(self, path, cache=False):
            if not path or not Path(path).is_file():
                return self._send(404, {"error": "not found"})
            path = Path(path)
            size = path.stat().st_size
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            start, end = 0, size - 1
            rng = self.headers.get("Range")
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng or "")
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "max-age=300" if cache else "no-cache")
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(path, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                try:
                    while left > 0:
                        chunk = fh.read(min(1 << 16, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            url = urlparse(self.path)
            parts = [unquote(x) for x in url.path.strip("/").split("/") if x]
            q = parse_qs(url.query)
            try:
                if not parts:
                    return self._file(HERE / "index.html")
                if parts == ["api", "state"]:
                    return self._send(200, dash.state())
                if parts == ["api", "live"]:
                    return self._send(200, dash.live(force="force" in q))
                if parts == ["api", "library"]:
                    return self._send(200, dash.library())
                if parts[:2] == ["api", "log"] and len(parts) == 3:
                    lines = dash.log(parts[2])
                    return self._send(200, {"lines": lines}) if lines is not None else self._send(404, {"error": "no such log"})
                if parts[0] == "libthumb" and len(parts) == 3:
                    return self._file(dash.lib_thumb(parts[1], parts[2]), cache=True)
                if parts[0] == "font" and len(parts) == 2 and re.fullmatch(r"[\w.\-]+\.ttf", parts[1]):
                    return self._file(dash.f.ROOT / "fonts" / parts[1], cache=True)
                if parts[0] == "media" and len(parts) == 4:
                    d = dash.post_dir(parts[1], parts[2])
                    if d and re.fullmatch(r"[\w.\-]+\.(mp4|jpg)", parts[3]):
                        return self._file(d / parts[3])
                    return self._send(404, {"error": "not found"})
                if parts[0] == "thumb" and len(parts) == 3:
                    return self._file(dash.thumb(parts[1], parts[2]))
                if parts[0] == "sound" and len(parts) == 2:
                    cfg = dash.f.load_config()
                    names = {x.name: x for x in dash.f.sound_pool(cfg)}
                    return self._file(names.get(parts[1]))
                return self._send(404, {"error": "not found"})
            except Exception as e:  # keep the server up; show the error on the page
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            if urlparse(self.path).path == "/api/sync":
                # only the page served from this server may trigger it
                origin = self.headers.get("Origin", "")
                host = self.headers.get("Host", "")
                if origin and urlparse(origin).netloc != host:
                    return self._send(403, {"error": "cross-origin request refused"})
                return self._send(200, {"output": dash.sync()})
            return self._send(404, {"error": "not found"})

    return Handler


def run(app, port=8765, open_browser=True):
    dash = Dashboard(app)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(dash))
    threading.Thread(target=dash.warm_library, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    print(f"Dashboard running at {url}  (Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
