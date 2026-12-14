"""screenread: read text off a screen from a short burst of glasses video.

A camera pointed at a monitor sees moiré (rainbow bands and ripples) because
its pixel grid beats against the screen's pixel grid, plus refresh banding.
The pattern changes from frame to frame as your head moves a little, but the
text does not. So this module takes about 2 seconds of video, lines every
frame up on the first one, and averages them: the text stays put while the
moiré, banding and sensor noise cancel out. Each frame is placed on a 2x
grid, so the small sub-pixel shifts between frames add real detail
("burst super-resolution", shift-and-add).

Steps:
  1. ffmpeg decodes the chosen frames (raw RGB)
  2. numpy: phase correlation on overlapping tiles (blurred, so the fine
     moiré can't fool it) gives local shifts; a least-squares fit with
     outlier rejection turns them into shift + turn + zoom against frame 1
  3. Pillow warps each frame onto the 2x grid (bicubic); frames are averaged
     in float, then sharpened
  4. a grey, contrast-stretched copy goes to Tesseract OCR -> text

Needs numpy and Pillow (already in EVO-X1's Python 3.12) plus ffmpeg;
Tesseract is optional. Use from the receiver (process()) or by hand:
  python screenread.py video.h265 --first 120 --count 60 --out out_folder
"""
import argparse, json, os, re, shutil, subprocess, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TESS_DEFAULTS = [r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                 r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"]


def find_tesseract(configured=None):
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("tesseract")
    if found:
        return found
    for p in TESS_DEFAULTS:
        if Path(p).exists():
            return p
    return None


def _run(cmd, cwd, timeout):
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                       timeout=timeout, creationflags=NOWIN)
    if r.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} failed: {r.stderr.strip()[-400:]}")
    return r


def ocr(tess, image, out_base, lang="eng", psm="6"):
    """Tesseract on one image -> text (also saved as out_base.txt).

    psm 6 (one block of text) beats the default auto layout on screen shots
    with a dark border around the screen; tested on the moiré test clip.
    """
    image, out_base = Path(image).resolve(), Path(out_base).resolve()
    _run([tess, str(image), str(out_base), "-l", lang, "--psm", psm], image.parent, 120)
    return Path(str(out_base) + ".txt").read_text(encoding="utf-8", errors="replace").strip()


def decode(ff, src, first, count):
    """Frames [first, first+count) of src as a list of HxWx3 uint8 arrays."""
    probe = subprocess.run([ff, "-hide_banner", "-i", str(src)], capture_output=True,
                           text=True, creationflags=NOWIN).stderr
    m = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", probe)
    if not m:
        raise RuntimeError("no usable video came in from the glasses; hold still and try again")
    w, h = int(m.group(1)), int(m.group(2))
    pick = f"select='between(n\\,{first}\\,{first + count - 1})'"
    r = subprocess.run([ff, "-loglevel", "error", "-i", str(src), "-vf", pick, "-fps_mode", "passthrough",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True,
                       timeout=300, creationflags=NOWIN)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg decode failed: " + r.stderr.decode(errors="replace")[-300:])
    size = w * h * 3
    n = len(r.stdout) // size
    buf = np.frombuffer(r.stdout[:n * size], np.uint8).reshape(n, h, w, 3)
    return [buf[i] for i in range(n)]


def _gray_blur(rgb, sigma):
    g = Image.fromarray(rgb).convert("L").filter(ImageFilter.GaussianBlur(sigma))
    return np.asarray(g, np.float32)


_LP = {}


def _lowpass(shape, cutoff):
    """Gaussian weight over rfft2 frequencies; keeps detail coarser than ~1/cutoff px."""
    key = (shape, cutoff)
    if key not in _LP:
        fy = np.fft.fftfreq(shape[0])[:, None]
        fx = np.fft.rfftfreq(shape[1])[None, :]
        _LP[key] = np.exp(-(fx ** 2 + fy ** 2) / (2 * cutoff ** 2)).astype(np.float32)
    return _LP[key]


def _phase_shift(a, b, win, cutoff=0.1):
    """Sub-pixel shift (dy, dx) such that b(p) ~ a(p - shift), and peak strength.

    Phase correlation, but weighted to low frequencies: the moiré pattern
    lives in the fine detail and moves far more than the screen when the head
    moves, so letting it vote would line up the moiré instead of the text.
    """
    A = np.fft.rfft2((a - a.mean()) * win)
    B = np.fft.rfft2((b - b.mean()) * win)
    R = B * np.conj(A)
    R /= np.abs(R) + 1e-6
    R *= _lowpass(a.shape, cutoff)
    c = np.fft.irfft2(R, s=a.shape)
    py, px = divmod(int(np.argmax(c)), c.shape[1])
    h, w = c.shape

    def sub(m1, c0, p1):
        d = m1 - 2 * c0 + p1
        return 0.0 if abs(d) < 1e-9 else 0.5 * (m1 - p1) / d
    dy = py + sub(c[(py - 1) % h, px], c[py, px], c[(py + 1) % h, px])
    dx = px + sub(c[py, (px - 1) % w], c[py, px], c[py, (px + 1) % w])
    if dy > h / 2:
        dy -= h
    if dx > w / 2:
        dx -= w
    return dy, dx, float(c[py, px])


class RefTiles:
    """The reference frame cut into tiles once, with their spectra, so each
    new frame only needs its own FFTs (all tiles in one numpy call)."""

    def __init__(self, ref, tile=128, step=80, cutoff=0.1):
        h, w = ref.shape
        self.tile = tile
        self.win = np.outer(np.hanning(tile), np.hanning(tile)).astype(np.float32)
        cs = [(int(cy - tile / 2), int(cx - tile / 2), cx, cy)
              for cy in np.arange(tile / 2 + 8, h - tile / 2 - 7, step)
              for cx in np.arange(tile / 2 + 8, w - tile / 2 - 7, step)]
        cs = [c for c in cs if ref[c[0]:c[0] + tile, c[1]:c[1] + tile].std() >= 4]  # flat: nothing to lock onto
        self.corners = np.array([(c[0], c[1]) for c in cs], int).reshape(-1, 2)
        self.centers = np.array([(c[2], c[3]) for c in cs], float).reshape(-1, 2)
        self.lp = _lowpass((tile, tile), cutoff)
        if len(cs):
            self.A = np.conj(np.fft.rfft2(self._cut(ref)))

    def _cut(self, img):
        t = self.tile
        a = np.stack([img[y:y + t, x:x + t] for y, x in self.corners]).astype(np.float32)
        a -= a.mean(axis=(1, 2), keepdims=True)
        return a * self.win

    def shifts(self, img):
        """Per tile (dx, dy) such that img(p) ~ ref(p - shift), and peak strength."""
        R = np.fft.rfft2(self._cut(img)) * self.A
        R /= np.abs(R) + 1e-6
        R *= self.lp
        c = np.fft.irfft2(R, s=(self.tile, self.tile))
        n, h, w = c.shape
        flat = c.reshape(n, -1).argmax(axis=1)
        py, px = np.divmod(flat, w)
        i = np.arange(n)
        c0 = c[i, py, px]

        def sub(m1, p1):
            d = m1 - 2 * c0 + p1
            return np.where(np.abs(d) < 1e-9, 0.0, 0.5 * (m1 - p1) / np.where(d == 0, 1, d))
        dy = py + sub(c[i, (py - 1) % h, px], c[i, (py + 1) % h, px])
        dx = px + sub(c[i, py, (px - 1) % w], c[i, py, (px + 1) % w])
        dy = np.where(dy > h / 2, dy - h, dy)
        dx = np.where(dx > w / 2, dx - w, dx)
        return np.c_[dx, dy], c0


def estimate(ref, img, tile=128, step=80, tiles=None):
    """Similarity transform mapping ref coords -> img coords, as a 2x3 matrix.

    [x', y'] = M @ [x, y, 1]. Returns (M, tiles used) or None.
    `tiles` is a RefTiles for ref, made once per stack.
    """
    rt = tiles or RefTiles(ref, tile, step)
    if len(rt.centers) < 3:
        return None
    S, peaks = rt.shifts(img)
    good = peaks >= 0.002
    if good.sum() < 3:
        return None
    P, S, Wt = rt.centers[good], S[good], peaks[good]
    D = P + S
    keep = np.ones(len(P), bool)
    for _ in range(4):  # fit x' = a x - b y + tx, y' = b x + a y + ty; drop outliers
        X, Y, q = P[keep], D[keep], np.sqrt(Wt[keep])
        A = np.zeros((2 * len(X), 4)); r = np.zeros(2 * len(X))
        A[0::2] = np.c_[X[:, 0], -X[:, 1], np.ones(len(X)), np.zeros(len(X))] * q[:, None]
        A[1::2] = np.c_[X[:, 1], X[:, 0], np.zeros(len(X)), np.ones(len(X))] * q[:, None]
        r[0::2], r[1::2] = Y[:, 0] * q, Y[:, 1] * q
        a, b, tx, ty = np.linalg.lstsq(A, r, rcond=None)[0]
        pred = np.c_[a * P[:, 0] - b * P[:, 1] + tx, b * P[:, 0] + a * P[:, 1] + ty]
        err = np.hypot(*(pred - D).T)
        new = err < max(1.0, 2.5 * float(np.median(err[keep])))
        if new.sum() < 3 or (new == keep).all():
            break
        keep = new
    return np.array([[a, -b, tx], [b, a, ty]]), int(keep.sum())


def _warp_chunk(frames, ref, scale, sigma, tiles=None):
    """Line up each frame on ref and sum them on the `scale`x grid (one worker's share)."""
    h, w = frames[0].shape[:2]
    acc = np.zeros((h * scale, w * scale, 3), np.float32)
    used = lost = 0
    for fr in frames:
        est = estimate(ref, _gray_blur(fr, sigma), tiles=tiles)
        if est is None:
            lost += 1
            continue
        M = est[0]
        # 2x-grid point (X, Y) -> ref point (X/s, Y/s) -> frame point via M
        coeffs = (M[0, 0] / scale, M[0, 1] / scale, M[0, 2],
                  M[1, 0] / scale, M[1, 1] / scale, M[1, 2])
        warped = Image.fromarray(fr).transform((w * scale, h * scale), Image.AFFINE,
                                               coeffs, Image.BICUBIC)
        acc += np.asarray(warped, np.float32)
        used += 1
    return acc, used, lost


def release_memory():
    """Hand freed buffers back to the system after a capture.

    Stacking briefly holds a few hundred MB across worker threads. On Linux
    glibc keeps those pages per thread, so the service would sit at its
    high-water mark between captures; malloc_trim gives them back. Elsewhere
    this does nothing.
    """
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def workers():
    """Threads for stacking. Pillow's warp and numpy's FFT let go of the GIL,
    so frames line up in parallel; each worker keeps its own sum (~20 MB)."""
    return max(1, min(12, (os.cpu_count() or 2) - 2))


def stack(frames, scale=2, sigma=2.0, threads=None):
    """Align every frame onto the first and average on a `scale`x grid."""
    ref = _gray_blur(frames[0], sigma)
    tiles = RefTiles(ref)
    n = max(1, min(threads or workers(), len(frames)))
    chunks = [frames[i::n] for i in range(n)]
    if n == 1:
        parts = [_warp_chunk(frames, ref, scale, sigma, tiles)]
    else:
        with ThreadPoolExecutor(n, thread_name_prefix="stack") as ex:
            parts = list(ex.map(lambda c: _warp_chunk(c, ref, scale, sigma, tiles), chunks))
    used = sum(p[1] for p in parts)
    lost = sum(p[2] for p in parts)
    if used == 0:
        raise RuntimeError("could not line up any frames")
    acc = parts[0][0]
    for p in parts[1:]:
        acc += p[0]
    out = Image.fromarray(np.clip(acc / used, 0, 255).astype(np.uint8))
    return out.filter(ImageFilter.UnsharpMask(radius=2, percent=90, threshold=1)), used, lost


def ocr_prep(img):
    """Grey, a light blur (removes the last faint moiré lines), contrast stretch.

    On the test clip this took Tesseract from 65% to 88% of words right.
    """
    g = img.convert("L").filter(ImageFilter.GaussianBlur(1.2))
    return ImageOps.autocontrast(g, cutoff=1)


VISION_PROMPT = ("Transcribe all readable text on the screen in this photo, exactly as written, "
                 "top to bottom, keeping line breaks. Skip anything you cannot read. No commentary.")


def vision_read(image, max_side=1600):
    """Read the text with a vision model. Models are per module in models.json
    (module "screenread", job "read"), tried in order: local first, cloud fallback.
    Returns (text, "provider model")."""
    import base64, io
    import router  # same folder; shared with the conductor
    img = image if isinstance(image, Image.Image) else Image.open(image)
    img = img.convert("RGB")
    s = min(1.0, max_side / max(img.size))
    if s < 1:
        img = img.resize((int(img.size[0] * s), int(img.size[1] * s)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    msgs = [{"role": "user", "content": [{"type": "text", "text": VISION_PROMPT},
                                         {"type": "image_url", "image_url": {"url": url}}]}]
    text, t = router.run("screenread", "read", msgs, max_tokens=1500, timeout=90)
    text = (text or "").strip()
    if not text:
        raise RuntimeError("the vision model returned no text")
    return text, f"{t['provider']} {t['model']}"


def process(ff, src, out, first, count, tess=None, scale=2, single_too=True, vision=True):
    """Stack frames [first, first+count) of src into out/stack.png (+ text).

    Returns a dict with the files made, the frame counts, timings and OCR text.
    """
    try:
        return _process(ff, src, out, first, count, tess, scale, single_too, vision)
    finally:
        release_memory()


def _process(ff, src, out, first, count, tess, scale, single_too, vision):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    frames = decode(ff, Path(src).resolve(), first, max(2, min(int(count), 300)))
    if len(frames) < 2:
        raise RuntimeError(f"only {len(frames)} frame(s) to work with")
    img, used, lost = stack(frames, scale)
    stack_s = round(time.time() - t0, 1)
    t1 = time.time()
    # Ask the vision model first and save the pictures while it reads.
    pool = ThreadPoolExecutor(1, thread_name_prefix="vision") if vision else None
    pending = pool.submit(vision_read, img) if pool else None
    img.save(out / "stack.png", compress_level=1)
    ocr_prep(img).save(out / "stack_gray.png", compress_level=1)
    files = ["stack.png", "stack_gray.png"]
    if single_too:  # one frame from the middle, upscaled the same way, to compare
        mid = frames[len(frames) // 2]
        Image.fromarray(mid).resize((mid.shape[1] * scale, mid.shape[0] * scale),
                                    Image.LANCZOS).save(out / "single.png", compress_level=1)
        files.append("single.png")
    res = {"frames": len(frames), "aligned": used, "dropped": lost, "first": first,
           "files": files, "stack_seconds": stack_s, "text": None, "ocr": None}
    if pending:
        try:
            res["text"], res["ocr"] = pending.result()
            (out / "text.txt").write_text(res["text"], encoding="utf-8")
            files.append("text.txt")
        except Exception as e:
            res["vision_error"] = str(e)
        finally:
            pool.shutdown(wait=False)
    if res["text"] is None and tess:  # last resort when no vision model answered
        try:
            res["text"] = ocr(tess, out / "stack_gray.png", out / "text")
            res["ocr"] = "tesseract"
            files.append("text.txt")
        except Exception as e:
            res["ocr_error"] = str(e)
    if res["text"] is None:
        res["ocr_error"] = res.get("ocr_error") or res.get("vision_error") or "no reader available"
    res["ocr_seconds"] = round(time.time() - t1, 1)
    (out / "result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src")
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--count", type=int, default=60)
    ap.add_argument("--out", default="screenread_out")
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg"))
    ap.add_argument("--tesseract")
    ap.add_argument("--ocr-single", action="store_true", help="also OCR the single frame")
    ap.add_argument("--no-vision", action="store_true", help="skip the vision model, Tesseract only")
    a = ap.parse_args()
    tess = find_tesseract(a.tesseract)
    res = process(a.ffmpeg, a.src, a.out, a.first, a.count, tess, vision=not a.no_vision)
    if a.ocr_single and tess:
        out = Path(a.out)
        ocr_prep(Image.open(out / "single.png")).save(out / "single_gray.png")
        res["single_text"] = ocr(tess, out / "single_gray.png", out / "single_text")
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
