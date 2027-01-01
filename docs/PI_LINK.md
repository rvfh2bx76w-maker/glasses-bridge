# Phone-to-DIY-glasses link (piglass, v1)

The DIY glasses carry a Raspberry Pi Zero 2 W running `pi/piglass.py`. It owns the glasses'
camera (Camera Module 3 on a ribbon) and the one-eye display (0.39" 1024x768 OLED on the Pi's
mini-HDMI, seen through a 45-degree half-mirror). The phone app connects to it and treats it as
one more pair of glasses: photos go to the conductor like glasses photos, preview frames go to
live vision, and readbacks show on the display.

```
Camera Module 3 --ribbon--> Pi Zero 2 W --mini-HDMI--> OLED --> half-mirror --> eye
                                 |
                     ws://<pi>:8799/link  (phone hotspot or home Wi-Fi)
                                 |
                          Glasses Bridge app (OnePlus) --Tailscale--> EVO-X1
```

## Connection

- Plain WebSocket on the local network: `ws://<pi>:8799/link`. The Pi is found by name
  (`glasses-pi.local`, mDNS, on by default in Pi OS) or by the IP the hotspot gave it.
- `GET /health` -> `{ok, service: "piglass", version, phone, camera_ok, display_ok, pairing}`.
- One phone at a time. A newer authenticated link closes the older one (close code 4000).
- The Pi pings every 15 s and drops a link that has been silent for 45 s.

## Pairing

1. With no phone paired (or in the first 10 minutes after the Pi starts), the display shows a
   6-digit pair code.
2. The phone sends `hello` with `pair_code`. The Pi answers `welcome` with a `token` once.
   The phone keeps the token; the Pi keeps only its SHA-256 in its config file.
3. Later links send `hello` with `token` (or `Authorization: Bearer <token>` on the upgrade).
4. Five wrong codes close pairing until the Pi restarts. A used code is replaced by a new one.

## Text messages

Same envelope as docs/PROTOCOL.md: `{ "v": 1, "type": "...", "id": "<uuid>", "ts": <ms>, "payload": {...} }`.
Replies carry the `id` of the request.

| type | from | payload |
|---|---|---|
| hello | phone | app, version, name, token or pair_code. Must be first |
| welcome | pi | device "piglass", version, camera {model, still [w,h], ok}, display {width, height, ok, flip}, features, preview_max_fps, token (only when just paired) |
| capture | phone | width, height (optional: smaller copy), quality 1-100 (90), af: auto (one focus sweep, default) / continuous / off |
| photo | pi | width, height, bytes, focus_ok; the JPEG follows at once as binary kind 3 |
| preview | phone | on, fps (0.2 to preview_max_fps, default 1), width (160-1280, default 640), quality (70) |
| preview.state | pi | on, fps, width, quality |
| display | phone | mode: text / card / status / clear, title, body (wrapped), lines [], ttl_ms (clear after this long; 0 = stay) |
| display.state | pi | mode, ok |
| status.get / status | phone / pi | version, uptime_s, cpu_temp_c, camera_ok, display_ok, preview {on, fps} |
| ping / pong | either | keep-alive |
| error | pi | code: hello_first, unauthorized, bad_pair_code (tries_left), bad_message, unknown_type, bad_display, camera; message |

## Binary messages (Pi to phone)

Same header as docs/PROTOCOL.md: `[kind u8][flags u8][pts µs, i64 big-endian][payload]`

| kind | payload |
|---|---|
| 3 | JPEG photo (flags bit 0 set), right after its `photo` message |
| 4 | JPEG preview frame, at the asked rate while preview is on |

A photo taken while preview runs pauses preview for that frame.

## What the phone app does with it

- Photo: forward kind 3 to the conductor on `/control` unchanged, like a photo from the Meta glasses.
- Live vision: preview at 1 fps (Gemini Live takes at most about 1 frame a second) and pass the JPEGs on.
- Readback: send `display` cards (title + up to ~9 lines; black = see-through) alongside or
  instead of speech.

## Display notes

- Cards are light text on black, because black pixels give off no light and read as clear
  through the half-mirror.
- `flip` in the Pi's config (default `h`) mirrors the picture to undo the half-mirror; use
  `v` or `hv` if the mirror sits another way.

Reference phone side: `pi/phone_sim.py` (class `PhoneLink`). Tests: `pi/tests/`.
