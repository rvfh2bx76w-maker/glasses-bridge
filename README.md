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

Sideloadly on Helios signs the `.ipa` with a free Apple ID and re-signs it
every 7 days with its auto-refresh. Video uses the Bluetooth Classic path, so
no paid Apple entitlements are needed.

Before the first run:

1. Meta AI app: turn on developer mode for the Wearables toolkit (needs Meta's ID check).
   The app uses `MetaAppID = 0`, which is developer mode.
2. iPhone: trust the developer profile, and turn on Developer Mode.
3. Open Glasses Bridge, tap Connect to Meta AI, approve, then Start video.

## Credits

Patterns adapted from MIT-licensed projects:
rodcone/flutter_meta_wearables_dat (stream setup, session start and Info.plist recipe)
and ethanpaschkes/meta-glasses-voice-bridge (registration and photo flow).

## Receiver on EVO-X1 (server/)

`server/receiver.py` takes the phone's WebSocket at `/glasses`, saves each run to
`data/sessions/<time>/` (video.h265, video.mp4 when ffmpeg is present, photos,
events.jsonl) and shows a live status page at `/`. Standard library only.
It listens on 127.0.0.1:8796; `tailscale serve` publishes it on the tailnet as
`https://evo-x1.<tailnet>.ts.net:8796`, and only Tailscale logins listed in
`server/config.json` get in. `server/install_evo.ps1` sets up the logon task and
the serve rule. In the app, set Server to `wss://evo-x1.<tailnet>.ts.net:8796/glasses`.
While the phone streams, ffmpeg decodes the video so the page at `/` shows it live;
`/live.mjpg` is the bare live picture for a browser, VLC or OBS.
