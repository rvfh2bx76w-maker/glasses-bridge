# Phone-to-server protocol (v1)

One secure WebSocket (`wss://`) over Tailscale. The phone sends
`Authorization: Bearer <device token>` when it connects.

## Text messages

JSON envelope: `{ "v": 1, "type": "...", "id": "<uuid>", "ts": <ms>, "payload": {...} }`

| type | from | payload |
|---|---|---|
| hello | phone | app, version, video { codec: "hvc1", fps } |
| stats | phone | frames, fps, bytesPerSecond (once a second while streaming) |
| screen.capture | phone | seconds (default 2): keep the next few seconds of video and read the screen in it |
| screen.result | server | id, state ("done" or "failed"), text (OCR), error |
| job.submit / job.readback / job.decision / job.status | either | the hub contract (later build) |

## Binary messages

`[kind u8][flags u8][pts µs, i64 big-endian][payload]`

| kind | payload |
|---|---|
| 1 | one HEVC access unit, 4-byte length-prefixed NAL units, as the glasses sent it |
| 2 | HEVC parameter sets (VPS, SPS, PPS), same length-prefixed form; sent before each keyframe |
| 3 | JPEG photo from the glasses |

`flags` bit 0 = keyframe. When the link falls behind, the phone drops frames
until the next keyframe rather than queueing them.
