"""Copy-on-write reconstruction of edited static JON cell entries.

Original cell lists, parts and descriptors may all be shared. Append their
replacements before the packed tables; retarget only the edited grid cells.
"""
from collections import defaultdict
from math import ceil, hypot
from struct import pack, pack_into, unpack_from

from . import collision
from .cell_geometry import height_bands, in_cells
from .container import chunks


def world_triangle(instance, triangle):
    return tuple(tuple(a + b for a, b in zip(p, instance.placement)) for p in triangle.vertices)


def _extras(source, triangles):
    """Keep the original polygon record when Blender only added faces beside it."""
    rest = list(triangles)
    for tri in source.triangles:
        original = world_triangle(source, tri)
        match = next((i for i, (points, flags) in enumerate(rest)
                      if flags == tri.flags and any(points[n:] + points[:n] == original
                                                    for n in range(3))), None)
        if match is None:
            return None
        rest.pop(match)
    return rest


def _target(groups, choices, own, polygon, grid):
    low, high = min(p[1] for p in polygon), max(p[1] for p in polygon)
    candidates = []
    for key in choices:
        inst = groups[key][0]
        base = inst.placement[1]
        if (grid.word(inst.part_offset) & 0x20000000 or grid.word(inst.entry_offset) >> 30
                or not base <= low <= high <= base + inst.height_units * 256):
            continue
        # Prefer the source entry, then a band that already covers this height.
        candidates.append((key != own, high > base + inst.cell_top, abs(base-own[0][1]), key))
    return min(candidates)[-1] if candidates else None


class _Writer:
    def __init__(self, data, grid):
        self.data = data
        self.g = grid
        self.records = bytearray()
        self.vertices = bytearray()
        self.descriptors = {}
        self.tag_edits = {}

    def append(self, raw, bits):
        index = (self.g.vertices - self.g.base + len(self.records)) // 4
        if index >= 1 << bits:
            raise ValueError(f'Level exceeds the {bits}-bit JON record address limit')
        self.records.extend(raw)
        return index

    def descriptor(self, source, flags, points):
        normal = collision._cross(points)
        if not any(normal):
            raise ValueError('Edited triangle collapses on the J3D vertex grid')
        sign = collision._dot(collision._cross(source.triangles[0].vertices), source.normal)
        if not sign:
            raise ValueError('Cannot infer the normal orientation of the source surface')
        scale = (511 if sign > 0 else -511) / hypot(*normal)
        direction = tuple(round(v * scale) for v in normal)
        offset = source.descriptor_id
        if direction == source.normal and flags == source.triangles[0].flags:
            return (offset - self.g.base) // 4
        bits = self.g.word(offset + 4) & 0xc0000000
        bits |= sum((n & 1023) << (10*i) for i, n in enumerate(direction))
        return self.surface_record(offset, flags, bits)

    def surface_record(self, offset, flags, bits):
        if flags == self.g.word(offset) and bits == self.g.word(offset + 4):
            return (offset - self.g.base) // 4
        key = offset, flags, bits
        if key not in self.descriptors:
            self.descriptors[key] = self.append(pack('<II', flags, bits), 17)
        return self.descriptors[key]

    def original_faces(self, group, removed):
        for inst in group:
            if inst.instance_id in removed:
                continue
            a, b = unpack_from('<II', self.data, inst.face_offset)
            tags = self.tag_edits.get(inst.instance_id)
            if tags is None:
                yield a, b
                continue
            offset = inst.descriptor_id
            normal = self.g.word(offset + 4)
            if len(set(tags)) == 1:
                yield (a & ~0x1ffff) | self.surface_record(offset, tags[0], normal), b
            else:
                # Only split a quad if its two Blender triangles now differ.
                # Keep the exact original indices, normal and query bits.
                ids = [(b >> (5*n)) & 31 for n in range(4)]
                for flags, (x, y, z) in zip(tags, ((0, 1, 2), (3, 2, 1))):
                    desc = self.surface_record(offset, flags, normal)
                    yield (a & ~0x1ffff) | desc, ((b & 0xffe00000) | 0x100000 |
                                                   ids[x] | (ids[y] << 5) | (ids[z] << 10))

    def part(self, group, removed, added, new_band=False):
        first = group[0]
        offset = first.part_offset
        header, settings = unpack_from('<II', self.data, offset)
        if header & 0x20000000 or self.g.word(first.entry_offset) >> 30:
            raise ValueError('Cannot rebuild an event-linked J3D part')
        count = 0 if new_band else (header >> 16) & 31
        if new_band:
            header &= ~0x1fffff
            settings &= ~(15 << 15)
        start = self.g.vertices + 2 * (header & 65535)
        words = list(unpack_from(f'<{count}H', self.data, start))
        faces = [] if new_band else list(self.original_faces(group, removed))
        units = 1 if new_band else first.height_units
        implicit = {(x, y, z): i for i, (x, y, z) in enumerate(
            (x, y, z) for y in (0, units * 256) for z in (0, 256) for x in (256, 0))}
        for source, flags, corners in added:
            ids = []
            for point in corners:
                if point in implicit:
                    ids.append(implicit[point])
                    continue
                value = collision._vertex_word(point, units)
                if value not in words:
                    words.append(value)
                ids.append(8 + words.index(value))
            desc = self.descriptor(source, flags, corners)
            a, b = unpack_from('<II', self.data, source.face_offset)
            if max(ids) > 31:
                raise ValueError('Edited part exceeds the 32 indexed vertices available in J3D')
            faces.append(((a & 0x3ffe0000) | desc, (b & 0xffe00000) | 0x100000 |
                          ids[0] | ids[1] << 5 | ids[2] << 10))
        if not faces:
            return None
        if len(words) != count:
            index = (self.g.colors - self.g.vertices + len(self.vertices)) // 2
            if index > 65535:
                raise ValueError('J3D packed vertex table is full')
            self.vertices.extend(pack(f'<{len(words)}H', *words))
            header = (header & ~0x1fffff) | (len(words) << 16) | index
        raw = bytearray(pack('<II', header, settings))
        for n, (a, b) in enumerate(faces):
            end = self.g.word(group[-1].face_offset) & 0xc0000000 if n == len(faces)-1 else 0
            raw.extend(pack('<II', a & 0x3fffffff | end, b))
        return self.append(raw, 16)

    def finish(self, cells, new_bands):
        g = self.g
        head = bytearray(self.data[:g.vertices])
        for (x, z), replacements in cells.items():
            index = (0x8000 - x) // 256 + ((z + 0x7f00) // 256) * 256
            pointer = g.base + 4 * index
            word = g.word(pointer)
            cube = g.base + 4 * (word & 0x1ffff)
            bands = []
            environments = {}
            while True:
                header = g.word(cube)
                count = (header >> 26) & 15
                end = cube + 4 * (1 + count)
                body = bytearray(self.data[cube+4:min(cube+8, end)])
                top = (header >> 2) & 0xfe0
                entry = cube + 8
                while entry < end:
                    value = g.word(entry)
                    following = entry + 4 * (1 + (value >> 30))
                    environments[entry] = (header, g.word(cube + 4), value)
                    if entry not in replacements:
                        body.extend(self.data[entry:following])
                    else:
                        part, needed = replacements[entry]
                        if part is not None:
                            body.extend(pack('<I', value & 0xffff0000 | part))
                            top = max(top, needed)
                    entry = following
                if count:
                    if top > 0xfe0:
                        raise ValueError('Edited geometry exceeds the J3D band height limit')
                    header = header & ~(0xfe0 << 2) | top << 2
                bands.append((header & ~(15 << 26) | len(body)//4 << 26, body))
                if header & 0x40000000:
                    break
                cube = end
            for base, template, part, top in new_bands.get((x, z), ()):
                hdr, environment, reference = environments[template]
                hdr = (hdr & ~((15 << 26) | (0xfe0 << 2) | 127)) | 2 << 26 | top << 2 | base//256
                bands.append((hdr, pack('<II', environment, reference & 0xffff0000 | part)))
            if new_bands.get((x, z)):
                bands.sort(key=lambda band: band[0] & 127)
            chain = bytearray()
            for n, (header, body) in enumerate(bands):
                last = 0x40000000 if n == len(bands)-1 else 0
                chain.extend(pack('<I', header & ~0x40000000 | last))
                chain.extend(body)
            new = self.append(chain, 17)
            pack_into('<I', head, pointer, word & ~0x1ffff | new)
        self.vertices.extend(b'\0' * (-len(self.vertices) % 4))
        extra = len(self.vertices) + len(self.records)
        chunk = next(c for c in chunks(self.data) if c.tag == 'JONCHUNK')
        if chunk.size != chunk.count:
            raise ValueError('Unknown JONCHUNK count encoding')
        pack_into('<II', head, chunk.offset + 8, chunk.size + extra, chunk.size + extra)
        direct, colors, grid, verts = unpack_from('<4I', head, g.base-16)
        new_direct = direct + (extra//4 << 11)
        if new_direct > 0xffffffff:
            raise ValueError('Rebuilt direct table exceeds the J3D address space')
        pack_into('<4I', head, g.base-16, new_direct, colors + extra,
                  grid, verts + len(self.records))
        return bytes(head + self.records + self.data[g.vertices:g.colors] +
                     self.vertices + self.data[g.colors:])


def rebuild(data, instances, replacements):
    """Map placed polygon IDs to complete lists of (world triangle, flags)."""
    if not replacements:
        return data
    grid = collision._Grid(data)
    writer = _Writer(data, grid)
    groups = defaultdict(list)
    by_cell = defaultdict(list)
    removed = set()
    for inst in instances:
        if inst.part_offset is None:
            if inst.instance_id in replacements:
                raise ValueError('Rebuilding direct world quads is not supported')
            continue
        key = inst.placement, inst.entry_offset
        if not groups[key]:
            by_cell[inst.placement[0], inst.placement[2]].append(key)
        groups[key].append(inst)
    additions = defaultdict(list)
    extra_bands = defaultdict(list)
    touched = set()
    for index, triangles in replacements.items():
        src = instances[index]
        own = src.placement, src.entry_offset
        if any(not 0 <= flags <= 0x7fffffff for _, flags in triangles):
            raise ValueError('Invalid surface flags')
        if len(triangles) == len(src.triangles) and all(
                world_triangle(src, t) in (p, p[1:] + p[:1], p[2:] + p[:2])
                for (p, _), t in zip(triangles, src.triangles)):
            writer.tag_edits[index] = [flags for _, flags in triangles]
            touched.add(own)
            continue
        extra = _extras(src, triangles)
        if extra is None:
            removed.add(index)
            touched.add(own)
        else:
            triangles = extra
        for points, flags in triangles:
            for cell, polygon in in_cells(points, src.placement, grid.rows):
                key = _target(groups, by_cell[cell], own, polygon, grid)
                if key is not None:
                    _triangulate(additions[key], polygon, key[0], groups[key][0].height_units, src, flags)
                    touched.add(key)
                    continue
                templates = [k for k in by_cell[cell] if not grid.word(k[1]) >> 30
                             and not grid.word(groups[k][0].part_offset) & 0x20000000]
                if not templates:
                    raise ValueError(f'No static cell at game X/Z {cell} to inherit camera and trigger data')
                for base, section in height_bands(polygon):
                    template = min(templates, key=lambda k: (abs(k[0][1] - base), k != own))
                    placement = (cell[0], base, cell[1])
                    _triangulate(extra_bands[placement, template], section, placement, 1, src, flags)
    cells = defaultdict(dict)
    for key in sorted(touched):
        placement, entry = key
        added = additions[key]
        top = max((p[1] for _, _, tri in added for p in tri), default=0)
        cells[placement[0], placement[2]][entry] = writer.part(groups[key], removed, added), ceil(top/32)*32
    new_bands = defaultdict(list)
    for (placement, template), added in extra_bands.items():
        cell = placement[0], placement[2]
        part = writer.part(groups[template], removed, added, new_band=True)
        top = max(p[1] for _, _, tri in added for p in tri)
        new_bands[cell].append((placement[1], template[1], part, ceil(top/32)*32))
        cells.setdefault(cell, {})
    return writer.finish(cells, new_bands)


def _triangulate(destination, polygon, placement, units, source, flags):
    step = collision.vertex_steps(units)
    local = [tuple(round((v-b)/s)*s for v,b,s in zip(p, placement, step)) for p in polygon]
    count = len(destination)
    for a, b in zip(local[1:], local[2:]):
        triangle = (local[0], a, b)
        if any(collision._cross(triangle)):
            destination.append((source, flags, triangle))
    if len(destination) == count:
        raise ValueError('Clipped face is too small for the J3D grid')
