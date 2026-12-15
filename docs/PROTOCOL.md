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

## One service, one port (0.4.0)

Everything is on port 8796: `/glasses` (video), `/control` (controls), plus:

| path | what |
|---|---|
| `/health` | `{ok, service, version}` for anyone; logged-in callers also get uptime, phone links, video, modules, phase, checks |
| `/jobs.json?limit=50` | saved jobs, newest first (`id, module, title, status, started, updated, steps[], result`) |
| `/jobs/<id>/<file>` | a job's photos and stacked screen pictures |
| `/logs.txt` | the end of `data/bridge.log` |
| `/desk/state.json` | for the SPG Glasses tab: phone link, video, phase, readback, live module, Read screen, the live job id (`current`), jobs waiting on Mike (`waiting`), newest 20 jobs |
| `POST /desk/cmd` | one action on the live job, the same path as a voice command: `{"action":"cmd","name":"go"}` (go, stop, later, cancel, repeat, status, done, undo, photo, wake), `{"action":"answer","text":"Use mine"}`, `{"action":"module","name":"list-it"}`, `{"action":"say","text":"…"}`, `{"action":"read-screen"}`. Browsers may call `/desk/*` only from `desk_origins` in config.json (default: SPG on EVO-X1); a POST with any other Origin gets 403. |

`data/desk_summary.json` (written every few seconds while the bridge runs, `at` = epoch seconds): phone links, phase, live module and `waiting` jobs. SPG's Home reads it on EVO-X1 for "Needs you" and the Glasses tile.

Status of a job: listening, capturing, describing, working, waiting, done, failed, stopped.
Step kinds: heard, answer, photo, readback, asked, working, result, error, info.

Extra messages on `/control`:

| type | from | payload |
|---|---|---|
| welcome | server | reply to hello: server_version, modules [{id, title, ready}], features |
| job | server | one job as in `/jobs.json`, sent on every change |
| cmd `read-screen` | phone | Read screen hands-free: the server asks for video (`stream {on:true}`), says "Hold still.", reads and speaks the result. Saying "read the screen" after a wake does the same |

`screen.result` gains `spoken: true` when the server already said it in the glasses, so the
app does not say it twice. A capture always answers within its length plus a second,
even when the video stops.

## Controls link (`/control`)

A second WebSocket from the phone to `server/conductor.py`. Same envelope, same
binary photo frame (kind 3). The phone is only ears, mouth and buttons; every
decision is made by `server/flow.py`. Commands and the cheat sheet: docs/CONTROLS.md.

| type | from | payload |
|---|---|---|
| hello | phone | app, version, capabilities { inputs, speech: glasses\|phone\|none, voice_invocation, tts }. Sent again on the same link = capabilities update |
| input | phone | kind: capture\|select\|back\|nav\|button, press: shortPress\|hold\|doublePress, direction |
| speech | phone | text, final, seq (one number per utterance), source |
| cmd | phone | name: wake, module (arg = module id), photo, done, cancel, undo, go, yes, no, stop, repeat, status, help, later |
| ping / pong | either | keep-alive |
| say | conductor | text, interrupt |
| chime | conductor | name: wake, start, listen, shutter, done, ok, attention, error, end, sleep |
| listen | conductor | mode: off\|command\|dictation, endpoint_ms |
| capture | conductor | action: photo |
| stream | conductor | on |
| state | conductor | phase, module, module_title, photos, min_photos, max_photos, transcript, job_id, question, options, status, speech, hint, parked |
| notify | conductor | title, body, only_if_background |

The conductor calls modules over HTTP with the hub contract (`job.submit` ->
`job.readback`, `job.decision` -> `job.status`/`job.readback`). Module endpoints are
in `server/modules.json`; models for free-form speech are in `server/models.json`.

Module options beyond the endpoint: `auth: {"bearer_vault": NAME}` sends
`Authorization: Bearer <vault secret NAME>` (from secrets-vault-client, cached 10 minutes,
never logged); `photos.max: 0` makes a voice-only module (no camera, straight to describe);
`edits: "free_text"` sends whatever he says at the readback as `{"answer": text}`;
`start_say` and `stop_say` replace the spoken start and stop lines. The concierge module
(SPG `/api/v1/concierge/hub`) uses all of them.
