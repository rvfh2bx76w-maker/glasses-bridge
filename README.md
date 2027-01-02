# glasses-bridge

Native Swift iPhone app that connects to Meta glasses through Meta's Wearables
Device Access Toolkit (DAT 1.1.1) and forwards the camera feed to a server on
EVO-X1 over Tailscale. First build: a test app that registers with Meta AI,
starts a 15 fps HEVC stream, shows frames and fps, takes a photo, and can
optionally send everything to the server (see docs/PROTOCOL.md).

## Build (no Mac needed)

GitHub Actions builds an unsigned `.ipa` on a macOS runner. It runs only when
started by hand (Actions > iOS build > Run workflow) or on a `v*` tag, to keep
macOS minutes low. The tag build also attaches the `.ipa` to a release.

## Install

iloader on Helios signs the `.ipa` with a free Apple ID over USB. A free
Apple ID signs for 7 days and iloader does not renew it by itself, so the app
watches its own expiry: the Setup tab shows the date, a notification comes the
day before, and the glasses say so after a wake once it is under 36 hours.
To renew, plug the iPhone into Helios and import the `.ipa` again. Video uses
the Bluetooth Classic path, so no paid Apple entitlements are needed.

Before the first run:

1. Meta AI app: turn on developer mode for the Wearables toolkit (needs Meta's ID check).
   The app uses `MetaAppID = 0`, which is developer mode.
   A linked build (Meta App ID, client token, Beta channel, "Hey Meta, start")
   needs an HTTPS Universal Link, so Apple's Associated Domains entitlement,
   which free Apple IDs can't sign (Apple's supported-capabilities table, checked
   2026-12-15). Developer mode stays the path on the free account.
2. iPhone: trust the developer profile, and turn on Developer Mode.
3. Open Glasses Bridge, tap Connect to Meta AI, approve, then Start video.

## Credits

Patterns adapted from MIT-licensed projects:
rodcone/flutter_meta_wearables_dat (stream setup, session start and Info.plist recipe)
and ethanpaschkes/meta-glasses-voice-bridge (registration and photo flow).

## Bridge service on EVO-X1 (server/)

One service, `server/bridge.py`, on 127.0.0.1:8796 (published on the tailnet as
`https://evo-x1.<tailnet>.ts.net:8796`). It carries the video link (`/glasses`),
the controls link (`/control`), saved jobs (`/jobs.json`), `/health`, `/logs.txt`, and the desk API for SPG's Glasses tab (`/desk/state.json`, `POST /desk/cmd`).
Install or update with one command (safe to rerun):

```
& "C:\Users\<you>\Tools\glasses-bridge\server\install.ps1" -Ref v0.4.0
```

It registers the `GlassesBridge` task (boot or logon start, checked every 2 minutes,
restarts after a crash), retires the old receiver and conductor tasks, and prints
`/health`. Logs rotate in `data/bridge.log`; old sessions are pruned after
`keep_days` (14) or past `max_data_gb` (20). Tests: `python -m pytest -q server/tests`
(CI runs them on every push); `scripts/replay.py` replays recorded sessions.

The media part, `server/receiver.py`, takes the phone's WebSocket at `/glasses`, saves each run to
`data/sessions/<time>/` (video.h265, video.mp4 when ffmpeg is present, photos,
events.jsonl) and shows a live status page at `/`. Standard library only.
It listens on 127.0.0.1:8796; `tailscale serve` publishes it on the tailnet as
`https://evo-x1.<tailnet>.ts.net:8796`, and only Tailscale logins listed in
`server/config.json` get in. In the app, set Server to `wss://evo-x1.<tailnet>.ts.net:8796/glasses`.
While the phone streams, ffmpeg decodes the video so the page at `/` shows it live;
`/live.mjpg` is the bare live picture for a browser, VLC or OBS.

### Read screen (moiré-free text capture)

Pointing a camera at a monitor gives rainbow ripples (moiré) and refresh bands
that wreck OCR. `server/screenread.py` fixes that with burst stacking: the
receiver keeps about 2 seconds of video after you trigger it, lines every frame
up on the first (phase correlation on low-pass-weighted tiles, then a
shift/turn/zoom fit), places them on a 2x grid and averages them. The text
stays put while the moiré, banding and noise average away; then a vision model reads
the stacked picture. The models are set per module in `server/models.json`
(`screenread` / `read`), tried in order: the estate gateway's local
`route:vision` model on EVO-X1 first, then Claude Sonnet through OpenRouter
(that one sends the screen picture to the cloud). Tesseract is only the last
fallback; on real monitors it gave mostly garbage. If no new frames arrive after
the tap, the receiver uses the last second of video it already had.

Which account answers: Claude goes through Anthropic's own API first, on the
monthly API credits that come with the Claude plan (vault key
`GLASSES_ANTHROPIC_API_KEY`), and falls back to OpenRouter when the key is
missing or the credits are used up. Gemini uses the `GEMINI_API_KEY`; Google AI
plan credits apply to it once they are claimed onto that key's billing account.

Trigger it hands-free: double-tap the glasses touchpad and say "read the screen" (also "read this", "what does it say"), or tell Siri "Read the screen with Glasses Bridge". The **Read screen** button in the app and on the page at `/` do the same.
Hold your head still for the 2 seconds. Results: the page (text + stacked
picture), `/screen/status.json`, `/screen/stack.png`, `/screen/text.txt`, the app,
and `data/sessions/<time>/screens/<id>/`. Needs numpy and Pillow in the
receiver's Python (only for this feature); Tesseract (path in config.json as
`"tesseract"`, or found in Program Files) is optional. `--no-vision` skips the models. By hand on any video:
`python server/screenread.py video.h265 --first 0 --count 50 --out out --ocr-single`.
