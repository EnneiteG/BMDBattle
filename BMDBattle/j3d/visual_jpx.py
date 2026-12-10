"""Legacy visual fallback: bounded JPX material table and 16-byte strip vertices."""
from pathlib import PureWindowsPath
from struct import Struct, unpack_from

import numpy as np

from .visual_fbx import VisualMesh, positions


_VERTEX = Struct('<hhfhh4B')


def read_jpx(path, level):
    data = path.read_bytes()
    if len(data) < 6:
        raise ValueError('Truncated JPX header')
    count, world, first = unpack_from('<3H', data)
    if not 6 + 4 * count <= world <= len(data) or first < 4:
        raise ValueError('Invalid JPX world offset')
    materials = {}
    for i in range(count):
        offset, = unpack_from('<H', data, 6 + 4*i)
        name = ''
        if offset:
            end = data.find(b'\0', offset, world)
            if offset < 6 + 4*count or end < 0:
                raise ValueError('Invalid JPX material name')
            name = PureWindowsPath(data[offset:end].decode('ascii', 'replace')).name
        materials[i] = (name, name)
    points, uv, colors, indices, slots, strips = [], [], [], [], [], []
    cursor = world + first
    while True:
        if cursor + 4 > len(data):
            raise ValueError('Missing JPX strip terminator')
        stride, = unpack_from('<I', data, cursor)
        if not stride:
            break
        if stride < 16 or cursor + stride > len(data):
            raise ValueError('Invalid JPX strip span')
        n, = unpack_from('<H', data, cursor - 2)
        material, = unpack_from('<I', data, cursor + 4)
        if material >= count or stride - 16 - n * 16 not in (4, 8, 28):
            raise ValueError('Invalid JPX strip metadata')
        base = len(points)
        for i in range(n):
            x, z, y, u, v, *rgba = _VERTEX.unpack_from(data, cursor + 16 * (1+i))
            points.append((x/128, z/128, y))
            uv.append((u/4096, 1-v/4096))
            colors.append(rgba)
            if i < 2 or len(set(points[-3:])) != 3:
                continue
            k = base + i
            indices.extend((k-1, k-2, k) if i % 2 else (k-2, k-1, k))
            slots.append(material)
            strips.append(cursor)
        cursor += stride
    if not indices:
        raise ValueError('No JPX strip triangles')
    indices = np.asarray(indices, dtype='i')
    mesh = VisualMesh(level + ' JPX', 'jpx:world', positions(points, level), indices,
                      np.arange(2, len(indices), 3), np.asarray(uv, dtype='f')[indices],
                      np.asarray(colors, dtype='f')[indices] / 255, list(materials),
                      np.asarray(slots, dtype='i'), np.asarray(strips, dtype='i'))
    return materials, [mesh]
