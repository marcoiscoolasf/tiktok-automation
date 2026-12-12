<p align="center"><img src="docs/banner.png" alt="TikTok Automation"></p>

# <img src="docs/logo.svg" width="34" align="top" alt=""> TikTok Automation

TikTok Automation turns folders of images into TikTok slideshow videos and **posts them on a schedule,
automatically**. Drop in your images, add a few of your own sounds, and it does the rest: it
renders the videos, uploads them a few days ahead, and records what went live.

It suits any slideshow-style account: AI art, photography, travel, aesthetics, quotes, moods.

What each video gets:

- a hook on the first image only ("how it feels during a 3am walk >>"), centred, in TikTok Sans;
- one of your own sounds, with the images changing **on the beat**;
- a gentle zoom that goes in on one image and out on the next, and a fade to black at the end;
- a caption, hashtags and, if you want it, TikTok's AI-generated label.

Posting goes through [Zernio](https://zernio.com), a posting service TikTok has approved. It's
free for your first 2 accounts. Videos are uploaded a few days ahead with their time, so they go
out on time even when your computer is off. [Upload-Post](https://www.upload-post.com) (paid)
works too.

A local dashboard shows what's coming up, what went live, views per video, your images, your
sounds and the run logs:

![The dashboard's Today page](docs/dashboard.png)

## What you need

- Windows for the automatic runs. The code itself also runs on macOS and Linux; use cron
  for the automatic runs there.
- Python 3.10 or newer.
- [ffmpeg](https://ffmpeg.org/download.html) (with `ffprobe`) on your PATH.
- A TikTok account and a free Zernio account.

```
git clone https://github.com/marcoiscoolasf/tiktok-automation.git
cd tiktok-automation
pip install -r requirements.txt
```

## Setup (once)

1. Sign up at zernio.com and connect your TikTok account there.
2. Create an API key in Zernio. Copy `.env.example` to `.env` and paste the key after
   `ZERNIO_API_KEY=`. Keep `.env` private: anyone with the key can post to your account.
   It is listed in `.gitignore`, so git never picks it up.
3. Copy `config.example.json` to `config.json` and set your posting times and hashtags. Set
   `is_aigc` to `false` if your images aren't AI-made.
4. Optional: copy `hooks.example.txt` to `hooks.txt` and `captions.example.txt` to
   `captions.txt`, and write your own. They're used for folders that don't bring their own words.
5. Put a few sounds (mp3, m4a or wav) in `sounds/`.
6. Check the key and account. Nothing gets posted:
   ```
   python autopost.py check
   ```
   It shows the connected account, the privacy levels TikTok allows it, and Zernio's
   verdict on the next video (`"canPublish": true` means it's good to go).
7. Turn on the automatic runs (a Windows task at 09:00 and 21:00, or as soon as the computer
   is on if it was off then):
   ```
   powershell -ExecutionPolicy Bypass -File setup_daily_task.ps1
   ```

**First test:** the example config starts with `"privacy_level": "SELF_ONLY"`, so only you can
see what gets posted. Post one video with `python autopost.py push --now <id>`, check it in the
TikTok app, then set the privacy to `"PUBLIC_TO_EVERYONE"`.

## Day to day: fill the inbox

Put a folder of images in `inbox/`. Each folder becomes one video. (Loose images are grouped
5 at a time, and a video clip becomes a post of its own.) Inside a folder you can add:

| File | What it does |
|---|---|
| `hook.txt` | the text on the first image. An empty file means no text. Without it, one is picked from `hooks.txt`. |
| `caption.txt` | the caption. Without it, one is picked from `captions.txt`. |
| `sound.txt` | the file name of a sound in `sounds/`. Without it, sounds rotate so the same one never plays twice in a row. |

Each automatic run then does four things:

1. **Make videos.** Every folder in `inbox/` is rendered into `queue/`.
2. **Upload.** Videos due in the next 5 days (`push_ahead_days`) are uploaded to Zernio with their
   time and moved to `scheduled/`. Videos further out stay on your computer, so you can still change
   or delete them.
3. **Zernio posts them** at their time (`post_times`, 12:00 and 19:00 by default).
4. **Check.** The run asks Zernio which videos went live, saves their TikTok links and moves them
   to `posted/`. A refused video goes to `failed/` with the reason.

Two runs never happen at the same time: a run that finds another one busy skips and tries next time.
If the computer was off when a queued video's time passed, the video moves to the next free time
instead of going out late. Each run writes to `logs/auto.log`.

You only hear from it when something needs you. A Windows notification pops up when a run
crashes, when TikTok or Zernio refuses a video, and once a day when your videos run out within
7 days (`low_stock_days`), so there's time to make new ones. Set `"notify": false` to turn
the notifications off.

## The dashboard

```
python autopost.py dashboard
```

Opens http://127.0.0.1:8765. It runs on your computer only and never shows your API key. It has a
light and a dark mode: the switch is at the bottom of the sidebar, and until you use it the page
follows your system setting.

| Page | What's on it |
|---|---|
| Today | the next video, how many are uploaded and waiting, how long they last, anything that needs you, and recent views |
| Schedule | a calendar of every video, with holidays marked |
| Videos | every video as a cover, with filters; click one to watch it and see its details |
| Stats | views per video, followers over time, and average views by sound, by day and by hour |
| Images | every Midjourney prompt you have, which ones a video used and which are still unused |
| Sounds | each sound with a player, its waveform, its tempo and how its videos did |
| Hooks & captions | the words on every video, and the spare hooks and captions |
| How it runs | the automatic task, its logs, and every setting in plain words |

The **Check what went live** button runs the same check as step 4 above.

![The dashboard's Schedule page](docs/schedule.png)

## Making videos from a Midjourney export (optional)

1. Unzip an export into `midjourney_export/session_N/`.
2. Survey it. This groups the 4 versions of each prompt and draws contact sheets:
   ```
   python tools/mj_survey.py midjourney_export/session_N midjourney_export/_reviewN
   ```
3. Write a plan: themed sets of scenes, each with a hook, caption and sound. Copy
   [`tools/mj_plan.example.json`](tools/mj_plan.example.json) to start. A plan can draw from
   several exports at once: name each under `"sources"` and write scenes as `"s3:12"`.
4. Make the inbox folders:
   ```
   python tools/mj_curate.py tools/mj_plan_mine.json --round 1
   ```
   Round 1 uses the best version of each scene (brightest and clearest). Round 2 uses the next
   best, so the same plan gives a second batch of videos later.
5. The next run turns them into videos, or run `python autopost.py build` yourself.

To rearrange the schedule afterwards, run `python autopost.py reschedule`. Hooks that name a day
land on it:

- Holiday hooks (Christmas Eve, Christmas morning, New Year's Eve, New Year's Day, Valentine's Day,
  Halloween) go on that date, at night or in the morning if the hook says so.
- Weekday hooks ("a Monday morning", "a Thursday game night") go on that weekday.

## Commands

All commands are `python autopost.py <command>`.

| Command | What it does |
|---|---|
| `build` | inbox → queue (`--dry-run` to see what would be made) |
| `restyle` | redoes queued videos after you change how they look; keeps their times and captions (`--sound audio2.mp3` puts that sound on them) |
| `reschedule` | re-packs queued videos into the next free times, with holiday and weekday hooks on their day |
| `push` | queue → Zernio (`--dry-run` prints the requests; `--now <id>` posts that video right away) |
| `sync` | records which uploaded videos went live or failed |
| `auto` | build, push and sync: what the automatic task runs |
| `check` | checks the Zernio key and account, and has Zernio test the next video |
| `list` | upcoming videos and how long they last |
| `dashboard` | the local dashboard (`--port`, `--no-open`) |
| `next` / `done` | manual mode: open a video and copy its caption to upload it yourself |

## Settings

Everything is in `config.json`; anything you leave out uses its default. The **How it runs** page
of the dashboard lists every setting with a plain description. The main ones:

| Setting | Default | What it does |
|---|---|---|
| `post_times` | `["12:00", "19:00"]` | times a video goes out each day |
| `push_ahead_days` | `5` | how many days before its time a video is uploaded |
| `slide_seconds` | `2.2` | seconds each image stays on screen (moved to the nearest beat) |
| `hook_seconds` | `2.0` | the first image, with the hook, stays at least this long |
| `slide_zoom` | `0.03` | how far each image zooms in or out (3%) |
| `fade_out` | `1.2` | seconds of fade to black at the end |
| `fill` | `"crop"` | `"crop"` fills the screen; `"blur"` shows the whole image over blurred bands |
| `hook_y` | `0.5` | where the hook sits (0 top, 0.5 middle, 1 bottom) |
| `font` | `fonts/TikTokSans.ttf` | TikTok Sans, bundled under the SIL Open Font License; any .ttf works |
| `always_hashtags`, `extra_hashtags` | `["#fyp"]`, `[]` | hashtags on every video, plus a few picked at random |
| `privacy_level` | `"PUBLIC_TO_EVERYONE"` | who can see new videos |
| `is_aigc`, `ai_hashtag` | `true`, `"#aiart"` | TikTok's AI-generated label, and a hashtag that says the same |
| `poster` | `"zernio"` | or `"uploadpost"`, with `uploadpost_user` and `UPLOADPOST_API_KEY` in `.env` |
| `zernio_account_id` | `""` | which account to post to when Zernio has several |
| `low_stock_days` | `7` | warn when fewer days of videos than this are left |
| `notify` | `true` | Windows notifications when a run needs you |
| `task_name` | `"TikTok auto-post"` | the name of the Windows task |

After changing how videos look, run `python autopost.py restyle` to redo the ones not uploaded yet.

`slideshow_format` can also be `"photo"` for swipeable TikTok photo posts. Those can only use
music from TikTok's own library, chosen with `music.txt` in the folder (`<clip id> | <name>`).

## How much can I post?

| Limit | Amount | If you go over |
|---|---|---|
| TikTok, per account per day | 15 videos and 15 photo posts | Zernio holds the post and publishes it later |
| Zernio, per account per hour | 25 posts | held, published later |
| Zernio free plan | unlimited posts, 2 accounts | $6 a month for each extra account |

For a new account, 1 to 3 posts a day is the usual sweet spot. More rarely helps and can look spammy.

## Things to know

- Use sounds you're allowed to use. TikTok can mute a video if it recognises a copyrighted song,
  so `sounds/` is never committed.
- Look at your images before they go out. Image generators sometimes draw well-known characters
  from a plain prompt, and those can get a video taken down.
- TikTok videos can't be deleted through the API. Delete them in the TikTok app.
- Your images, videos, settings, words, logs and run data (`inbox/`, `queue/`, `scheduled/`,
  `posted/`, `failed/`, `logs/`, `config.json`, `hooks.txt`, `captions.txt`,
  `midjourney_export/`) are all in `.gitignore`.
- To remove the automatic task:
  ```
  Unregister-ScheduledTask -TaskName 'TikTok auto-post' -Confirm:$false
  ```

## Tests

```
python -m unittest discover tests -v
```

They check the beat timing against click tracks of known tempo, render a real video, and cover
the holiday dates, the run lock and the notifications. The video tests need ffmpeg.

## License

MIT, see [LICENSE](LICENSE). TikTok Sans is under the SIL Open Font License, see
[fonts/OFL.txt](fonts/OFL.txt). This project isn't made by or affiliated with TikTok.
