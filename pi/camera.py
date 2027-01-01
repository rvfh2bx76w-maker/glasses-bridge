"""Camera backends for piglass.

PiCamera   Raspberry Pi Camera Module 3 through Picamera2 (Pi OS: apt install python3-picamera2).
FakeCamera  Test pattern made with Pillow; no hardware. Used by the tests and --fake.

Every method is blocking; piglass calls them from a worker thread.
"""
import io, time


class CameraError(RuntimeError):
    pass


def _jpeg(img, quality):
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=max(1, min(100, int(quality))))
    return buf.getvalue()


class FakeCamera:
    model = "fake"
    still_size = (4608, 2592)          # same shape as Camera Module 3, so phone code sees real sizes

    def __init__(self):
        self.shots = 0
        self.ok = True

    def _pattern(self, size, label):
        from PIL import Image, ImageDraw
        w, h = size
        img = Image.new("RGB", (w, h), (40, 40, 48))
        d = ImageDraw.Draw(img)
        for i in range(0, w, max(8, w // 16)):                # stripes so a JPEG has real detail
            d.rectangle([i, 0, i + max(4, w // 32), h // 3], fill=(200, 60, 60))
        d.rectangle([0, h // 3, w, 2 * h // 3], fill=(60, 180, 90))
        d.text((10, 2 * h // 3 + 10), label, fill=(255, 255, 255))
        return img

    def photo(self, width=None, height=None, quality=90, af="auto"):
        self.shots += 1
        size = (int(width or self.still_size[0]), int(height or self.still_size[1]))
        data = _jpeg(self._pattern(size, f"fake photo {self.shots}"), quality)
        return data, size[0], size[1], True                  # jpeg, w, h, focus_ok

    def preview(self, width=640, quality=70):
        w = int(width)
        h = w * 9 // 16
        return _jpeg(self._pattern((w, h), time.strftime("%H:%M:%S")), quality), w, h

    def close(self):
        pass


class PiCamera:
    """Camera Module 3 (IMX708, PDAF). Preview runs in a 1280x720 video mode; a photo switches
    to the full still mode for one frame and back. Untested on hardware as of 2027-01-01."""
    model = "imx708"

    def __init__(self):
        try:
            from picamera2 import Picamera2
            from libcamera import controls
        except ImportError as e:
            raise CameraError("picamera2 is not installed (sudo apt install python3-picamera2)") from e
        self._controls = controls
        self.cam = Picamera2()
        self.still_size = tuple(self.cam.sensor_resolution)
        self.video_cfg = self.cam.create_video_configuration(main={"size": (1280, 720), "format": "RGB888"})
        self.still_cfg = self.cam.create_still_configuration(main={"size": self.still_size})
        self.cam.configure(self.video_cfg)
        self.cam.start()
        self._set_af("continuous")
        self.ok = True

    def _set_af(self, mode):
        m = self._controls.AfModeEnum
        self.cam.set_controls({"AfMode": {"auto": m.Auto, "continuous": m.Continuous, "off": m.Manual}[mode]})

    def photo(self, width=None, height=None, quality=90, af="auto"):
        focus_ok = True
        if af == "auto":
            self._set_af("auto")
            focus_ok = bool(self.cam.autofocus_cycle())
        self.cam.options["quality"] = max(1, min(100, int(quality)))
        buf = io.BytesIO()
        self.cam.switch_mode_and_capture_file(self.still_cfg, buf, format="jpeg")
        self._set_af("continuous")
        data = buf.getvalue()
        w, h = self.still_size
        if width or height:                                  # smaller copy on request
            from PIL import Image
            img = Image.open(io.BytesIO(data))
            img.thumbnail((int(width or w), int(height or h)))
            w, h = img.size
            data = _jpeg(img, quality)
        return data, w, h, focus_ok

    def preview(self, width=640, quality=70):
        img = self.cam.capture_image("main")
        w = int(width)
        img = img.resize((w, w * img.height // img.width))
        return _jpeg(img, quality), img.width, img.height

    def close(self):
        try:
            self.cam.stop()
            self.cam.close()
        except Exception:
            pass
