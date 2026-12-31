# Glasses Bridge for Android

Native Android app for Meta Ray-Ban glasses (Gen 2), built on Meta's Wearables Device Access
Toolkit (DAT) 1.2.0. It replaces the iOS app in `App/` and talks to the same server on EVO-X1
(`server/`, unchanged) over Tailscale. Target phone: OnePlus 7 Pro, LineageOS 24 (Android 17).

## Screens

**Main screen**
- **Status strip**: Glasses (connected, battery), Server (EVO-X1 link), Meta AI (registered).
  Tap any of them to open Setup.
- **Live**: talk to Gemini Live about what the glasses see. Your voice comes in through the
  glasses mic over the Bluetooth headset link, Gemini's voice plays back in the glasses, and about
  one camera still per second goes along. The running transcript and tool calls show under the
  tiles. Start: tap the tile or say "go live". Stop: tap again, say "stop live", hold the capture
  button, or use End Live in the notification.
- **Read screen**: starts the glasses video, asks EVO-X1 to read the text in front of you
  (`screen.capture`), then shows the text and says it.
- **List it**, **Make a part**: start the server module. The panel shows the step, photo count,
  what it heard, its question and what it said. Repeat / Status / Cancel buttons only; approving
  is by voice only ("go", then "yes"). No button can approve anything.
- A banner says what is missing (with a button to Setup) and shows problems in plain words.

**Setup**: a checklist with one button per fix: Bluetooth permission, Meta AI app, connect to
Meta AI (registration), glasses connected, glasses camera and microphone (Meta AI asks once),
phone microphone, notifications, server reachable. Plus the server address (default
`wss://evo-x1.taild0def2.ts.net:8796`), an optional device token, the hands-free switch, "Restart
glasses link" (for video that won't start after a phone restart) and Start/Stop.

## How it runs

One foreground service (`connectedDevice` + `microphone`) owns the DAT session, the `/control`
and `/glasses` sockets, Live (`/live`) and audio, so it keeps working with the screen off and after
the app is closed. It reconnects on its own (1 s up to 30 s) and when the network comes back; the
server keeps jobs, so a dropped link resumes where you were. The notification has Stop (and End
Live while Live is on).

- Video: DAT HEVC (504x896, 24 fps) goes to `/glasses` as length-prefixed NALs with parameter sets
  before every keyframe. It only runs while something needs it (Live, Read screen, a photo, or
  the server asking) and drops to the next keyframe if the link falls behind.
- Live stills: the same HEVC is decoded on the phone and one JPEG per second (long side 768 px,
  quality 70) goes to `/live`.
- Voice commands while idle: DAT Speech on the glasses; glasses buttons: DAT Inputs. Both are sent
  to the server's conductor, which decides what happens. While the phone speaks or chimes (and
  0.7 s after), nothing it hears is used, so it never answers itself.

## Install

The APK is built by GitHub Actions (workflow "Android build", artifact `GlassesBridge-apk`).

```
adb install -r app-debug.apk
```

Or build it yourself: `cd android && ./gradlew assembleDebug` (JDK 17+, Android SDK platform 37),
then `adb install -r app/build/outputs/apk/debug/app-debug.apk`.

## What you do yourself (once)

1. Install **Meta AI** from the Play Store and sign in with your Meta account.
2. Move the glasses from the iPhone to this phone: in Meta AI on the iPhone remove the glasses,
   then pair them in Meta AI on this phone.
3. Turn on **Developer Mode** in Meta AI (Settings, App info, tap the version number five times,
   then switch on Developer Mode). This build uses the Developer Mode IDs (0/0).
4. Install **Tailscale**, sign in with the login EVO-X1 allows, and leave it on.
5. Open Glasses Bridge and tap each button in Setup until everything is green: Bluetooth,
   Connect (Meta AI opens; approve), glasses camera and microphone (Meta AI asks once),
   microphone, notifications.

## Tests

`./gradlew testDebugUnitTest` runs the JVM tests for the pure logic in `core/`: `/glasses`
frame headers and HEVC packing, `/live` message parsing, backoff, the Setup checklist, JPEG
sizing, the server address and the "go live" / "stop live" phrases.
