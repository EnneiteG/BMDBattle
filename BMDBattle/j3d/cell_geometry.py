"""Split authored triangles at JON cell borders before packing local vertices."""
from math import ceil, floor


def _halfspace(points, axis, edge, sign):
    result = []
    for a, b in zip(points[-1:] + points[:-1], points):
        da, db = (a[axis] - edge) * sign, (b[axis] - edge) * sign
        if da * db < 0:
            t = da / (da - db)
            result.append(tuple(v + (w - v) * t for v, w in zip(a, b)))
        if db >= 0:
            result.append(b)
    return result


def _strips(points, axis, preferred):
    low, high = min(p[axis] for p in points), max(p[axis] for p in points)
    if low == high:
        # A wall on a boundary stays in its source cell when possible.
        origin = preferred if preferred <= low <= preferred + 256 else floor(low / 256) * 256
        yield origin, points
        return
    for index in range(floor(low / 256), ceil(high / 256)):
        base = index * 256
        part = _halfspace(points, axis, base, 1)
        part = _halfspace(part, axis, base + 256, -1)
        if len(part) >= 3:
            yield base, part


def in_cells(points, placement, rows):
    if any(not (-32512 <= x <= 33024 and -32512 <= z <= rows * 256 - 32512
                and 0 <= y <= 32767) for x, y, z in points):
        raise ValueError('Edited triangle is outside the level grid')
    for x, strip in _strips(points, 0, placement[0]):
        for z, polygon in _strips(strip, 2, placement[2]):
            yield (x, z), polygon


def height_bands(points):
    """Split only when the receiving cell lacks a band for this height."""
    yield from _strips(points, 1, floor(min(p[1] for p in points) / 256) * 256)
