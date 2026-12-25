import gzip
import re

import pyarrow.fs as pafs
import pytest
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

from beli_tool.street_map import StreetMap, _project
from beli_tool.vector_tile import features

HERE = (40.7175, -73.9524)


def _varint(n):
    out = b""
    while n > 0x7F:
        out += bytes([n & 0x7F | 0x80])
        n >>= 7
    return out + bytes([n])


def _field(number, value):
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    return _varint(number << 3 | 2) + _varint(len(value)) + value


def _tile(layer, items):
    """A vector tile with one line per (properties, points)."""
    keys, values, body = [], [], _field(1, layer.encode())
    for props, points in items:
        tags = []
        for k, v in props.items():
            keys.append(k)
            values.append(v)
            tags += [len(keys) - 1, len(values) - 1]
        moves = [(b[0] - a[0], b[1] - a[1]) for a, b in zip([(0, 0), *points], points)]
        flat = [n << 1 if n >= 0 else (-n << 1) - 1 for move in moves for n in move]
        commands = [1 | 1 << 3, *flat[:2], 2 | (len(points) - 1) << 3, *flat[2:]]
        packed = [b"".join(map(_varint, x)) for x in (tags, commands)]
        body += _field(2, _field(2, packed[0]) + _field(4, packed[1]))
    body += b"".join(_field(3, k.encode()) for k in keys)
    body += b"".join(_field(4, _field(1, v.encode())) for v in values)
    return _field(3, body)


@pytest.fixture
def world(tmp_path):
    x, y = _project(*HERE)
    tx, ty = int(x // 4096), int(y // 4096)
    px, py = round(x % 4096), round(y % 4096)
    folder = tmp_path / "tiles" / "2026-12-16.0"
    folder.mkdir(parents=True)
    contents = {
        "transportation": _tile("segment", [
            ({"class": "residential", "@name": "Union <Ave>"}, [(px - 300, py + 60), (px + 300, py + 60)]),
            ({"class": "footway", "@name": "Shortcut"}, [(px - 300, py - 60), (px + 300, py - 60)]),
        ]),
        "buildings": _tile("building", [({}, [(px, py), (px + 20, py), (px + 20, py + 20), (px, py)])]),
    }
    for theme, tile in contents.items():
        with open(folder / f"{theme}.pmtiles", "wb") as f:
            w = Writer(f)
            w.write_tile(zxy_to_tileid(14, tx, ty), gzip.compress(tile))
            w.finalize({"tile_type": TileType.MVT, "tile_compression": Compression.GZIP}, {})
    return tmp_path


def _map(world):
    return StreetMap(world / "maps", filesystem=pafs.LocalFileSystem(), root=str(world / "tiles"))


def test_reads_properties_and_lines_from_a_tile():
    tile = _tile("segment", [({"class": "primary", "junk": "x"}, [(5, 9), (2, 3)])])
    assert list(features(tile, "segment", ("class",))) == [({"class": "primary"}, [[(5, 9), (2, 3)]])]
    assert list(features(tile, "building", ())) == []


def test_draws_streets_the_visit_and_the_place(world):
    svg = _map(world).svg(HERE, [(40.71752, -73.95235, "Joe & Pat")])
    assert "Union &lt;Ave&gt;" in svg  # names come from map data anyone can edit
    assert "Joe &amp; Pat" in svg
    assert "Shortcut" not in svg
    assert svg.count('class="here"') == 1 and 'class="rough"' not in svg
    assert 'class="rough"' in _map(world).svg(HERE, [], rough=True)


def test_an_area_is_downloaded_once(world):
    first = _map(world).svg(HERE, [])
    for f in (world / "tiles" / "2026-12-16.0").iterdir():
        f.unlink()
    assert _map(world).svg(HERE, []) == first


def test_still_draws_the_pins_when_offline(world, monkeypatch):
    m = _map(world / "nothing-here")
    tries = []
    original = StreetMap._read
    monkeypatch.setattr(StreetMap, "_read", lambda self, *a: tries.append(a) or original(self, *a))
    for _ in range(3):
        svg = m.svg(HERE, [(40.7176, -73.9525, "Lilia")])
        assert "Lilia" in svg and 'class="here"' in svg
    assert len(tries) == 1  # and doesn't make every card wait for it


def test_numbered_pins_at_one_address_stay_apart(world):
    svg = _map(world).svg(HERE, [(*HERE, str(i)) for i in range(1, 9)])
    spots = [tuple(map(float, s)) for s in re.findall(r'<circle cx="([\d.]+)" cy="([\d.]+)" r="9"', svg)]
    assert len(spots) == 8
    assert all(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 > 18 for a in spots for b in spots if a != b)
