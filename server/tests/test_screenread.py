"""Screen stacking: parallel workers must give the same picture as one worker."""
import shutil

import numpy as np
import pytest

import screenread
import testkit

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def test_parallel_stack_matches_single_worker(tmp_path):
    clip = testkit.make_screen_clip(seconds=1, folder=tmp_path)
    frames = screenread.decode("ffmpeg", clip, 0, 15)
    one, used1, lost1 = screenread.stack(frames, threads=1)
    many, used4, lost4 = screenread.stack(frames, threads=4)
    assert (used1, lost1) == (used4, lost4) and used1 >= 12
    diff = np.abs(np.asarray(one, np.int16) - np.asarray(many, np.int16))
    assert diff.max() <= 1


def test_process_saves_pictures_without_a_vision_model(tmp_path):
    (tmp_path / "clip").mkdir()
    clip = testkit.make_screen_clip(seconds=1, folder=tmp_path / "clip")
    res = screenread.process("ffmpeg", clip, tmp_path / "out", 0, 15, tess=None, vision=False)
    assert res["aligned"] >= 12
    for name in ("stack.png", "stack_gray.png", "single.png", "result.json"):
        assert (tmp_path / "out" / name).exists()
    assert res["text"] is None and res["ocr_error"]
