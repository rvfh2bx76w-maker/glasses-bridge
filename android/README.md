# Glasses Bridge for Android

A second phone app beside the iPhone one. It changes nothing on the server.

| Button | What it does | Needs |
|---|---|---|
| Collect for an AI | Say "photo", talk, "next item", "done". Then Share to AI sends the photos and a timestamped transcript to any AI app. | Just the phone |
| Run my apps | Drives the existing bridge modules by voice (List it, List a pile, Make a part, Concierge) over `/control`. | Tailscale on the phone, and the bridge running |

Glasses are optional. Without them it uses the phone's camera and mic.
Set it as the phone's digital assistant (Settings > Apps > Default apps) and the
assistant button starts a capture.

Concierge can send email or cancel things after it reads the plan back and hears "yes",
same as on the iPhone. The bridge does not check whose voice said it.

## Install
Actions > Android build > newest run > `glasses-bridge-apk`. Unzip on the phone
and open the APK (allow installs from the browser or Files app). It does not expire.

## Glasses
1. Meta AI app: turn on Developer Mode.
2. In this app: Connect glasses, Allow glasses camera, Allow glasses mic, tick Use Meta glasses.

## Not there yet
- Tried on an emulator with Meta's simulated glasses only, not on real hardware.
- No live video, so "read the screen" doesn't work from this app.
- No glasses buttons or "Hey Meta, start".
- It keeps a transcript, not an audio recording.
