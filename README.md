<p align="center">
  <img src="docs/banner.png" alt="TikTok Automation: folders of images in, beat-synced TikTok slideshows out, posted on a schedule" width="100%">
</p>

<p align="center">
  <b>Turn folders of images into beat-synced TikTok slideshow videos, and post them on a schedule automatically.</b><br>
  Your images, your sounds, your hooks. It renders, uploads and posts, and a local dashboard shows you everything.
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-6d56e2?style=flat-square&logo=python&logoColor=white">
  <img alt="Needs ffmpeg" src="https://img.shields.io/badge/needs-ffmpeg-6d56e2?style=flat-square&logo=ffmpeg&logoColor=white">
  <img alt="Windows, macOS, Linux" src="https://img.shields.io/badge/runs%20on-Windows%20%7C%20macOS%20%7C%20Linux-6d56e2?style=flat-square">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-6d56e2?style=flat-square"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> &nbsp;·&nbsp;
  <a href="#how-it-works">How it works</a> &nbsp;·&nbsp;
  <a href="#the-dashboard">Dashboard</a> &nbsp;·&nbsp;
  <a href="#commands">Commands</a> &nbsp;·&nbsp;
  <a href="#settings">Settings</a> &nbsp;·&nbsp;
  <a href="#faq">FAQ</a>
</p>

<br>

<p align="center">
  <img src="docs/demo.gif" alt="Three videos it made: a hook on the first slide, images changing on the beat, a gentle zoom" width="712">
  <br>
  <sub>Three videos it made from Midjourney images. On TikTok they play with their sound: every cut lands on a strong beat.</sub>
</p>

## What you get

<table>
  <tr>
    <td width="33%" valign="top">
      <h3>Edited to the music</h3>
      Bring your own sounds. It finds each one's tempo and hardest-hitting beats, and cuts every 2 or 4 beats on them, with a slow, smooth zoom in between.
    </td>
    <td width="33%" valign="top">
      <h3>Words and sound that fit</h3>
      A hook on the first slide, centred, in TikTok Sans. Leave it out and it picks a hook, caption and sound that match what's in the images.
    </td>
    <td width="33%" valign="top">
      <h3>Posts while you sleep</h3>
      Videos are uploaded a few days ahead with their time, so they go out even when your computer is off.
    </td>
  </tr>
  <tr>
    <td width="33%" valign="top">
      <h3>A schedule that thinks</h3>
      Holiday and weekday hooks land on their day. A missed slot moves to the next free one instead of posting late.
    </td>
    <td width="33%" valign="top">
      <h3>A dashboard for all of it</h3>
      Views, watch time and the second people leave, for every video. Plus the calendar, your images and the logs.
    </td>
    <td width="33%" valign="top">
      <h3>Only speaks up when needed</h3>
      A Windows notification when a run crashes, a video is refused, or your videos are about to run out.
    </td>
  </tr>
</table>

## How it works

<p align="center">
  <img src="docs/how-it-works.svg" alt="1 Drop images in inbox. 2 Render on the beat. 3 Upload to Zernio a few days ahead. 4 Zernio posts it on TikTok on time." width="100%">
</p>

Posting goes through [Zernio](https://zernio.com), a posting service TikTok has approved. It's free
for your first 2 accounts. [Upload-Post](https://www.upload-post.com) (paid) works too.

## Quick start

You need Python 3.10+, [ffmpeg](https://ffmpeg.org/download.html) on your PATH, a TikTok account
and a free Zernio account. The automatic runs use Windows Task Scheduler; on macOS or Linux, run
`python autopost.py auto` from cron instead.

**1. Install**

```bash
git clone https://github.com/marcoiscoolasf/tiktok-automation.git
cd tiktok-automation
pip install -r requirements.txt
```

**2. Connect TikTok.** Sign up at zernio.com, connect your TikTok account there and create an API
key. Copy `.env.example` to `.env` and paste the key after `ZERNIO_API_KEY=`.

> [!IMPORTANT]
> Keep `.env` private: anyone with the key can post to your account. It's in `.gitignore`, so git
> never picks it up.

**3. Make it yours.** Copy `config.example.json` to `config.json` and set your posting times and
hashtags (set `is_aigc` to `false` if your images aren't AI-made). Optionally copy
`hooks.example.txt` and `captions.example.txt` to `hooks.txt` and `captions.txt` and write your own.
Put a few sounds (mp3, m4a or wav) in `sounds/`.

**4. Check everything.** Nothing gets posted:

```bash
python autopost.py check
```

It shows the connected account, the privacy levels TikTok allows it, and Zernio's verdict on the
next video (`"canPublish": true` means it's good to go).

**5. Turn on autopilot.** A Windows task runs at 09:00 and 21:00, or as soon as the computer is on
if it was off then:

```powershell
powershell -ExecutionPolicy Bypass -File setup_daily_task.ps1
```

> [!TIP]
> The example config starts with `"privacy_level": "SELF_ONLY"`, so only you can see what gets
> posted. Post one video with `python autopost.py push --now <id>`, check it in the TikTok app, then
> set the privacy to `"PUBLIC_TO_EVERYONE"`.

## Day to day: fill the inbox

Put a folder of images, video clips or both in `inbox/`. Each folder becomes one video, cut to the
beat in file name order. (Loose images are grouped 5 at a time, and a loose clip or a folder with just
one clip becomes a post of its own.) Inside a folder you can add:

| File | What it does |
|---|---|
| `hook.txt` | the text on the first image. An empty file means no text. Without it, one from `hooks.txt` that fits the images. |
| `caption.txt` | the caption. Without it, one from `captions.txt` that fits the images. |
| `sound.txt` | the file name of a sound in `sounds/`. Without it, one whose mood fits the images. |

**How it fits words and sound to the images.** Midjourney names each file after its prompt, so the
file names (and the folder's name) say what a set shows: a hook about rain goes on a set of rainy
scenes, and a hook about the night never goes on a sunny one. Dark or blue images, or night and storm
scenes, count as a moody set and get a sound in a minor key; the rest get one in a major key. Each
sound's key is worked out from the audio (set `sound_moods` if it hears one wrong), and sounds of
the same mood take turns.

Each automatic run then:

1. **Makes videos.** Every folder in `inbox/` is rendered into `queue/`.
2. **Uploads** the videos due in the next 5 days (`push_ahead_days`) to Zernio with their time, and
   moves them to `scheduled/`. Videos further out stay on your computer, so you can still change or
   delete them.
3. **Checks** which videos went live, saves their TikTok links and moves them to `posted/`. A refused
   video goes to `failed/` with the reason.

Zernio posts each video at its time (`post_times`, 12:00 and 19:00 by default). Two runs never
happen at once, and each run writes to `logs/auto.log`.

## The dashboard

```bash
python autopost.py dashboard
```

It opens at http://127.0.0.1:8765, runs on your computer only and never shows your API key.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard.png">
  <img alt="The dashboard's home page: views, watch time, how many viewers are left at each second, and every video's numbers" src="docs/dashboard-light.png">
</picture>

<table>
  <tr>
    <td width="50%"><a href="docs/screens/schedule.png"><img src="docs/screens/schedule.png" alt="Schedule: a calendar of every video"></a><p align="center"><b>Schedule</b>: every video on a calendar, holidays marked</p></td>
    <td width="50%"><a href="docs/screens/videos.png"><img src="docs/screens/videos.png" alt="Videos: every video as a cover"></a><p align="center"><b>Videos</b>: every cover with its status and views</p></td>
  </tr>
  <tr>
    <td width="50%"><a href="docs/screens/stats.png"><img src="docs/screens/stats.png" alt="One video: its numbers and how long people kept watching"></a><p align="center"><b>One video</b>: its numbers, and where people left</p></td>
    <td width="50%"><a href="docs/screens/sounds.png"><img src="docs/screens/sounds.png" alt="Sounds: each sound with its tempo and waveform"></a><p align="center"><b>Sounds</b>: tempo, waveform and how each one did</p></td>
  </tr>
</table>

More pages show your **images** (which ones a video used and which are still free), the **hooks and
captions** on every video, and **how it runs** (the task, its logs and every setting in plain words).
**Ctrl+K** jumps to any page or video, the sun button switches to light, and **Check what went live**
runs the same check as an automatic run.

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

Everything lives in `config.json`; anything you leave out uses its default. The dashboard's **How it
runs** page lists every setting with a plain description.

<details>
<summary><b>All the main settings</b></summary>
<br>

| Setting | Default | What it does |
|---|---|---|
| `post_times` | `["12:00", "19:00"]` | times a video goes out each day |
| `push_ahead_days` | `5` | how many days before its time a video is uploaded |
| `slide_seconds` | `2.2` | about how long each image stays up: a new one comes every 2, 4 or 8 beats, whichever is closest |
| `hook_seconds` | `1.2` | the first image, with the hook, stays until the first beat after this |
| `video_seconds` | `15` | about how long a video gets; images or clips past it are left out (`0` = use them all) |
| `slide_zoom` | `0.03` | how far each image zooms in or out (3%) |
| `sound_moods` | `{}` | your say on a sound's mood if its key was heard wrong, e.g. `{"rain.mp3": "moody"}` |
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
`slideshow_format` can also be `"photo"` for swipeable TikTok photo posts; those can only use music
from TikTok's own library, chosen with `music.txt` in the folder (`<clip id> | <name>`).

</details>

<details>
<summary><b>Making videos from a Midjourney export</b></summary>
<br>

1. Unzip an export into `midjourney_export/session_N/`.
2. Survey it. This groups the 4 versions of each prompt and draws contact sheets:
   ```bash
   python tools/mj_survey.py midjourney_export/session_N midjourney_export/_reviewN
   ```
3. Write a plan: themed sets of scenes, each with a hook and caption that fit its images, and a
   sound (leave `"sound"` out to have one picked by the set's mood). Copy
   [`tools/mj_plan.example.json`](tools/mj_plan.example.json) to start. A plan can draw from several
   exports at once: name each under `"sources"` and write scenes as `"s3:12"`.
4. Make the inbox folders:
   ```bash
   python tools/mj_curate.py tools/mj_plan_mine.json --round 1
   ```
   Round 1 uses the best version of each scene (brightest and clearest). Round 2 uses the next best,
   so the same plan gives a second batch of videos later.
5. The next run turns them into videos, or run `python autopost.py build` yourself.

Run `python autopost.py reschedule` to rearrange the schedule afterwards. Holiday hooks (Christmas
Eve, Christmas morning, New Year's Eve, New Year's Day, Valentine's Day, Halloween) go on that date,
and weekday hooks ("a Monday morning") go on that weekday.

</details>

<details>
<summary><b>Making new images in the same style with GPT Image</b></summary>
<br>

[`tools/gpt_images.py`](tools/gpt_images.py) makes whole sets with
[gptimage](https://github.com/Connected-Mate/gptimage), which uses your ChatGPT plan (install it in
`~/gptimage` and sign in first). That isn't an official API, so keep it to modest batches.

1. Put 3 or 4 images that show your look in `references/<style>/`. They are sent along as style examples.
2. Describe that look under the same name in `STYLES` at the top of the script. `pixel` (cozy 16-bit
   pixel art) is there to start from.
3. Copy [`tools/gpt_plan.example.json`](tools/gpt_plan.example.json) and write your scenes. Only say what
   happens in each one; the look is added for you. Scene names become file names, which is how hooks,
   captions and sounds get matched.
4. Make the images, look through `gpt_images/`, and delete any you don't like (running it again remakes
   only those):
   ```bash
   python tools/gpt_images.py tools/gpt_plan_mine.json
   ```
5. Send the good sets to the inbox:
   ```bash
   python tools/gpt_images.py tools/gpt_plan_mine.json --add my-set
   ```

</details>

## FAQ

<details>
<summary><b>Does my computer need to be on when a video posts?</b></summary>
<br>
No. Videos are uploaded to Zernio a few days ahead with their time, and Zernio posts them. Your
computer only needs to be on now and then so a run can make and upload the next batch. If it was off
at 09:00 or 21:00, the run happens as soon as it's back on.
</details>

<details>
<summary><b>How much can I post?</b></summary>
<br>

| Limit | Amount | If you go over |
|---|---|---|
| TikTok, per account per day | 15 videos and 15 photo posts | Zernio holds the post and publishes it later |
| Zernio, per account per hour | 25 posts | held, published later |
| Zernio free plan | unlimited posts, 2 accounts | $6 a month for each extra account |

For a new account, 1 to 3 posts a day is the usual sweet spot. More rarely helps and can look spammy.
</details>

<details>
<summary><b>Can I use any music?</b></summary>
<br>
Use sounds you're allowed to use. TikTok can mute a video if it recognises a copyrighted song.
`sounds/` is never committed.
</details>

<details>
<summary><b>Can I delete a video once it's posted?</b></summary>
<br>
Not through the API: delete it in the TikTok app. Videos still waiting on your computer (`queue/`)
can be changed or deleted freely.
</details>

<details>
<summary><b>Anything to watch out for with AI images?</b></summary>
<br>
Look at your images before they go out. Image generators sometimes draw well-known characters from a
plain prompt, and those can get a video taken down. Keep `is_aigc` on so TikTok labels AI content.
</details>

<details>
<summary><b>What stays private?</b></summary>
<br>
Your key, images, videos, settings, words, sounds, logs and run data (`.env`, `inbox/`, `queue/`,
`scheduled/`, `posted/`, `failed/`, `logs/`, `config.json`, `hooks.txt`, `captions.txt`, `sounds/`,
`midjourney_export/`) are all in `.gitignore`.
</details>

<details>
<summary><b>How do I turn the automatic runs off?</b></summary>
<br>

```powershell
Unregister-ScheduledTask -TaskName 'TikTok auto-post' -Confirm:$false
```
</details>

## Tests

```bash
python -m unittest discover tests -v
```

They check the beat timing against click tracks of known tempo (cuts every 1, 2, 4 or 8 beats, on
the loud ones, never past the end of the sound), the hook, caption and sound matching, render a real video, and cover the
holiday dates, the run lock and the notifications. The video tests need ffmpeg.

## License

MIT, see [LICENSE](LICENSE). TikTok Sans is under the SIL Open Font License, see
[fonts/OFL.txt](fonts/OFL.txt). This project isn't made by or affiliated with TikTok.
