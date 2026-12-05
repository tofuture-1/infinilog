#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""低层解析自测：不启动 GUI，只验证 JustFloat / FireWater。"""
from __future__ import annotations

import os
import random
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from infinilog import FireWaterParser, JF_TAIL, JustFloatParser  # noqa: E402


def test_justfloat_random_chunks() -> None:
    random.seed(1)
    rng = np.random.default_rng(42)
    frames = [rng.normal(size=18).astype("<f4") for _ in range(80)]
    stream = b"".join(f.tobytes() + JF_TAIL for f in frames)

    parser = JustFloatParser()
    out = []
    i = 0
    while i < len(stream):
        n = random.randint(1, 23)
        out.extend(parser.feed(stream[i : i + n]))
        i += n

    assert len(out) >= len(frames) - 1, (len(out), len(frames))
    for expected, actual in zip(frames[-len(out):], out):
        assert np.allclose(expected, actual), (expected, actual)
    assert parser.channels == 18
    print(f"JustFloat: {len(out)} frames, {parser.channels} channels, resync={parser.resyncs}")


def test_justfloat_known_screenshot_frame() -> None:
    # 截图里最后三路 Roll/Yaw/I17 的字节
    tail = bytes.fromhex("83 ED 39 3F C8 D2 8D C2 55 CA 04 BF") + JF_TAIL
    parser = JustFloatParser()
    parser.feed(tail)  # 第一帧用于稳定通道数
    out = parser.feed(tail)
    assert len(out) == 1
    assert np.allclose(out[0], [0.726283, -70.911682, -0.518712], atol=1e-4)
    print("JustFloat known frame:", out[0])


def test_firewater() -> None:
    parser = FireWaterParser()
    text = b"1,2,3\n4 5 6\n7;8;9\nname:10,value:11\n"
    out = []
    for i in range(0, len(text), 3):
        out.extend(parser.feed(text[i : i + 3]))
    assert len(out) == 4, len(out)
    assert np.allclose(out[0], [1, 2, 3])
    assert np.allclose(out[1], [4, 5, 6])
    assert np.allclose(out[2], [7, 8, 9])
    assert np.allclose(out[3], [10, 11])
    print(f"FireWater: {len(out)} frames, max channels={parser.channels}")


if __name__ == "__main__":
    test_justfloat_random_chunks()
    test_justfloat_known_screenshot_frame()
    test_firewater()
    print("all parser tests passed")
