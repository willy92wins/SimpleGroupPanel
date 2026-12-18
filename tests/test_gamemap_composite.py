
"""Static raster clipping preserves nearest-neighbour origin and alpha."""
from __future__ import annotations

import random

from sgpanel.gamemap import Raster, _composite


def _check(cw, ch, tile, x, y, w, h):
    before = bytes((23, 99, 201)) * (cw * ch)
    got, expected = bytearray(before), bytearray(before)
    _composite(got, cw, ch, tile, x, y, w, h)
    for py in range(ch):
        for px in range(cw):
            u, v = px - x, py - y
            if 0 <= u < w and 0 <= v < h:
                tx, ty = u * tile.width // w, v * tile.height // h
                src = (ty * tile.width + tx) * tile.channels
                if tile.channels == 3 or tile.data[src + 3] >= 128:
                    dst = (py * cw + px) * 3
                    expected[dst:dst + 3] = tile.data[src:src + 3]
    assert got == expected


def test_composite_clips_without_moving_sample_origin():
    tile = Raster(2, 1, 4, bytes((0, 8, 2, 127, 7, 9, 38, 128)))
    for x, y, w, h in ((0, 0, 2, 1), (-1, 0, 2, 1), (0, -1, 4, 3),
                       (2, 1, 4, 3), (40, 40, 4, 3), (0, 0, 0, 3)):
        _check(3, 3, tile, x, y, w, h)


def test_composite_agrees_with_pixel_oracle():
    rng = random.Random(27488)
    for _ in range(500):
        cw, ch = rng.randrange(32), rng.randrange(32)
        tw, th, channels = rng.randrange(1, 17), rng.randrange(1, 17), rng.choice((3, 4))
        tile = Raster(tw, th, channels, bytes(rng.randrange(256) for _ in range(tw * th * channels)))
        _check(cw, ch, tile, rng.randrange(-14, 38), rng.randrange(-14, 38),
               rng.randrange(-2, 38), rng.randrange(-2, 38))
