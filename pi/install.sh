#!/bin/sh
# Install piglass on a Raspberry Pi Zero 2 W (Pi OS Lite). Run from this folder: sudo ./install.sh
# Not yet tried on hardware.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }
RUN_USER="${SUDO_USER:-pi}"

apt-get update
apt-get install -y python3-picamera2 python3-pil fonts-dejavu-core

install -d -o root -g root /opt/piglass
install -m 0644 piglass.py camera.py display.py wsproto.py /opt/piglass/

# 1024x768 on the mini-HDMI for the 0.39" OLED board (appended once to the kernel line).
CMDLINE=/boot/firmware/cmdline.txt
[ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
if ! grep -q "video=HDMI-A-1:" "$CMDLINE"; then
    cp "$CMDLINE" "$CMDLINE.piglass.bak"
    sed -i '1 s/$/ video=HDMI-A-1:1024x768@60 vt.global_cursor_default=0/' "$CMDLINE"
fi
# The glasses show only piglass's cards: no login prompt on the HDMI console.
systemctl disable getty@tty1.service || true

sed "s/^User=pi$/User=$RUN_USER/" piglass.service > /etc/systemd/system/piglass.service
usermod -aG video "$RUN_USER"
systemctl daemon-reload
systemctl enable piglass.service
echo "Installed. Reboot, then read the pair code in the glasses."
