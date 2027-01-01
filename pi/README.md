# piglass: software for the DIY glasses' Pi Zero 2 W

What it does: gives the phone app the glasses' camera and one-eye display over one WebSocket.
Protocol: [docs/PI_LINK.md](../docs/PI_LINK.md).

## Try it with no hardware

```
python3 pi/piglass.py --fake --config /tmp/pg.json --port 8799 --frames /tmp/pg-frames
# prints the pair code, then in another shell:
python3 pi/phone_sim.py ws://127.0.0.1:8799/link --pair <code> photo out.jpg
python3 pi/phone_sim.py ws://127.0.0.1:8799/link say "Print started" "Bambu X1C, 12 min"
python3 pi/phone_sim.py ws://127.0.0.1:8799/link preview 3 --fps 1
python3 -m pytest -q pi/tests
```

Display frames land in `--frames` as PNGs (mirrored on purpose, see `flip`).

## On the Pi (not yet tried on hardware)

1. Raspberry Pi OS Lite (64-bit, Bookworm or newer) on the microSD, hostname `glasses-pi`,
   Wi-Fi set to the phone's hotspot in Raspberry Pi Imager.
2. Copy this folder to the Pi and run `sudo ./install.sh` (installs python3-picamera2 and
   python3-pil, the systemd service, and sets HDMI to 1024x768).
3. Reboot. The pair code shows in the glasses; enter it in the Glasses Bridge app.

Files: `piglass.py` (server), `camera.py` (Camera Module 3 / fake), `display.py` (cards,
framebuffer), `wsproto.py` (copy of `server/wsproto.py`; a test keeps them the same),
`phone_sim.py` (reference phone side), `piglass.service`, `install.sh`.

Open items: the Android app side of the link; checking Picamera2 full-resolution stills fit in
the Zero 2 W's 512 MB; the OLED board's exact HDMI mode.
