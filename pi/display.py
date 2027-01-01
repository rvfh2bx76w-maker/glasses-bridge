"""What the wearer sees: cards drawn for the 0.39" OLED behind a 45-degree half-mirror.

Black pixels give off no light, so on the half-mirror black reads as "see-through". Cards are
light text on black. The mirror flips the picture, so the card is flipped to match (flip).

Backends
  FramebufferDisplay  /dev/fb0 (Pi OS Lite, HDMI); 16 or 32 bits per pixel
  ImageDisplay        writes PNGs to a folder (tests, --fake)
  NullDisplay         draws nothing
"""
import os
from pathlib import Path

FONT_PATHS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]


def _font(size, bold=False):
    from PIL import ImageFont
    path = FONT_PATHS[1 if bold else 0]
    if os.path.exists(path):
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def _wrap(draw, text, font, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = f"{cur} {w}".strip()
        if draw.textlength(t, font=font) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def render(card, size=(1024, 768), flip="h", margin=48, color=(235, 255, 235)):
    """card: {mode: text|card|status|clear, title, body, lines[]} -> PIL image."""
    from PIL import Image, ImageDraw, ImageOps
    w, h = size
    img = Image.new("RGB", size, (0, 0, 0))
    mode = card.get("mode", "text")
    if mode != "clear":
        d = ImageDraw.Draw(img)
        y = margin
        inner = w - 2 * margin
        title = str(card.get("title") or "").strip()
        if title:
            f = _font(56, bold=True)
            for ln in _wrap(d, title, f, inner)[:2]:
                d.text((margin, y), ln, font=f, fill=color)
                y += 68
            y += 12
        f = _font(44 if mode != "status" else 34)
        lines = [str(x) for x in (card.get("lines") or [])]
        body = str(card.get("body") or "").strip()
        if body:
            lines = _wrap(d, body, f, inner) + lines
        for ln in lines:
            if y + 52 > h - margin:
                d.text((margin, y), "...", font=f, fill=color)
                break
            d.text((margin, y), ln, font=f, fill=color)
            y += 54
    if "h" in flip:
        img = ImageOps.mirror(img)
    if "v" in flip:
        img = ImageOps.flip(img)
    return img


def to_rgb565(img):
    """PIL RGB image -> little-endian RGB565 bytes (the usual 16-bit Linux framebuffer)."""
    from PIL import Image, ImageChops
    r, g, b = img.convert("RGB").split()
    hi = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
    lo = ImageChops.add(g.point(lambda v: (v & 0x1C) << 3), b.point(lambda v: v >> 3))
    return Image.merge("LA", (lo, hi)).tobytes()


class NullDisplay:
    size = (1024, 768)
    ok = True

    def show(self, img):
        pass


class ImageDisplay:
    """Saves every frame as NNNN.png in a folder (tests and desk runs)."""
    ok = True

    def __init__(self, folder, size=(1024, 768)):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.size = size
        self.count = 0
        self.last = None

    def show(self, img):
        self.count += 1
        self.last = img
        img.save(self.folder / f"{self.count:04d}.png")


class FramebufferDisplay:
    def __init__(self, dev="/dev/fb0", sysfs=None):
        name = Path(dev).name
        sysfs = Path(sysfs or f"/sys/class/graphics/{name}")
        self.dev = dev
        w, h = (int(x) for x in (sysfs / "virtual_size").read_text().strip().split(","))
        self.bpp = int((sysfs / "bits_per_pixel").read_text().strip())
        stride_file = sysfs / "stride"
        self.stride = int(stride_file.read_text().strip()) if stride_file.exists() else w * self.bpp // 8
        if self.bpp not in (16, 32):
            raise RuntimeError(f"framebuffer is {self.bpp} bpp; piglass handles 16 or 32")
        self.size = (w, h)
        self.ok = True

    def encode(self, img):
        img = img.convert("RGB")
        if img.size != self.size:
            img = img.resize(self.size)
        row = self.size[0] * self.bpp // 8
        raw = to_rgb565(img) if self.bpp == 16 else img.convert("RGBA").tobytes("raw", "BGRA")
        if self.stride == row:
            return raw
        pad = b"\x00" * (self.stride - row)
        return b"".join(raw[i:i + row] + pad for i in range(0, len(raw), row))

    def show(self, img):
        with open(self.dev, "r+b", buffering=0) as f:
            f.write(self.encode(img))
