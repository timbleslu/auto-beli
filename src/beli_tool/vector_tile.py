"""Just enough of the Mapbox Vector Tile format to draw streets and buildings."""
from __future__ import annotations

from collections.abc import Iterator


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = buf[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, i
        shift += 7


def _fields(buf: bytes) -> Iterator[tuple[int, object]]:
    """(number, value) of each field in a protobuf message."""
    i, end = 0, len(buf)
    while i < end:
        key, i = _varint(buf, i)
        kind = key & 7
        if kind == 0:
            value, i = _varint(buf, i)
        elif kind == 2:
            size, i = _varint(buf, i)
            value = buf[i:i + size]
            i += size
        else:  # fixed 64 or 32 bit: numbers this has no use for
            size = 8 if kind == 1 else 4
            value = None
            i += size
        yield key >> 3, value


def _packed(buf: bytes) -> list[int]:
    out, i = [], 0
    while i < len(buf):
        value, i = _varint(buf, i)
        out.append(value)
    return out


def _lines(commands: list[int]) -> list[list[tuple[int, int]]]:
    lines, x, y, i = [], 0, 0, 0
    while i < len(commands):
        command, count = commands[i] & 7, commands[i] >> 3
        i += 1
        if command == 7:  # close the ring
            lines[-1].append(lines[-1][0])
            continue
        for _ in range(count):
            dx, dy = commands[i], commands[i + 1]
            i += 2
            x += (dx >> 1) ^ -(dx & 1)
            y += (dy >> 1) ^ -(dy & 1)
            if command == 1:
                lines.append([(x, y)])
            else:
                lines[-1].append((x, y))
    return lines


def features(tile: bytes, layer: str, wanted: tuple[str, ...]) -> Iterator[tuple[dict, list]]:
    """({property: text}, lines) for each feature of a layer, with the wanted
    properties only. Coordinates run from 0 to 4096 across the tile."""
    for number, body in _fields(tile):
        if number != 3:
            continue
        parts = list(_fields(body))
        if next(v for n, v in parts if n == 1).decode() != layer:
            continue
        keys = [v.decode() for n, v in parts if n == 3]
        values = [next((t.decode() for n, t in _fields(v) if n == 1), None) for m, v in parts if m == 4]
        for n, feature in parts:
            if n != 2:
                continue
            fields = dict(_fields(feature))
            tags = _packed(fields.get(2, b""))
            props = {keys[k]: values[v] for k, v in zip(tags[::2], tags[1::2]) if keys[k] in wanted}
            yield props, _lines(_packed(fields.get(4, b"")))
