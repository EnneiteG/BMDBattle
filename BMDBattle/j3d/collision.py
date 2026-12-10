"""JPB remaster JONCHUNK collision grid. Offsets are bytes in the full J3D.

Coordinates here are game integers, Y up. Add Instance.placement to a
Triangle vertex for world coordinates. Quads share one plane and attribute
word; their encoded vertex order is a strip, not a perimeter.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from math import hypot
from struct import unpack_from, pack_into

from .container import chunks


@dataclass(frozen=True, slots=True)
class Triangle:
    index: int
    vertices: tuple
    flags: int
    descriptor_id: int
    vertex_offsets: tuple  # byte offsets; None for implicit or direct vertices


@dataclass(frozen=True, slots=True)
class Instance:
    instance_id: int
    descriptor_id: int
    placement: tuple
    triangles: tuple
    normal: tuple
    face_offset: int
    part_offset: int | None
    entry_offset: int
    height_units: int
    cell_top: int  # local Y ceiling tested by WorldBlocking before the faces


def _triangulate(points, offsets, flags, descriptor):
    indices = [(0, 1, 2)]
    if len(points) == 4:
        indices.append((3, 2, 1))
    return tuple(Triangle(i, tuple(points[k] for k in corners), flags, descriptor,
                          tuple(offsets[k] for k in corners))
                 for i, corners in enumerate(indices))


class _Grid:
    def __init__(self, data):
        chunk = next(c for c in chunks(data) if c.tag == 'JONCHUNK')
        self.data = data
        self.base = chunk.payload + 32
        self.end = chunk.payload + chunk.size
        if chunk.size < 32 or chunk.size % 4:
            raise ValueError('Invalid JONCHUNK size')
        direct, colors, grid, verts = unpack_from('<4I', data, self.base - 16)
        self.rows = grid >> 10
        self.vertices = self.base + verts
        self.colors = self.base + colors
        self.direct = self.base + 4 * (direct >> 11)
        if (grid % 4 or verts % 4 or colors % 4 or not self.rows
                or not grid <= verts <= colors <= self.direct - self.base
                or self.direct + 36 * (direct & 511) != self.end):
            raise ValueError('Invalid JONCHUNK table offsets')
        self.parts = {}
        self.protected = set()
        self.alternates = set()
        self.instances = []

    def word(self, offset):
        if offset < self.base or offset + 4 > self.end:
            raise ValueError(f'JONCHUNK reference out of bounds: {offset:#x}')
        return unpack_from('<I', self.data, offset)[0]

    def surface(self, face):
        descriptor = self.base + 4 * (self.word(face) & 0x1ffff)
        if descriptor + 8 > self.vertices:
            raise ValueError(f'Invalid surface descriptor at {face:#x}')
        flags = self.word(descriptor)
        packed = self.word(descriptor + 4)
        normal = tuple(((packed >> shift & 1023) ^ 512) - 512 for shift in (0, 10, 20))
        return descriptor, flags, normal

    def part(self, offset):
        if offset in self.parts:
            return self.parts[offset]
        header = self.word(offset)
        units = ((self.word(offset + 4) >> 15) & 15) + 1
        if header & 0x20000000:
            self.protected.add(offset - 4)
            self.alternates.add(self.base + 4 * (self.word(offset - 4) & 65535))
        points = [(x, y, z) for y in (0, units * 256)
                  for z in (0, 256) for x in (256, 0)]
        offsets = [None] * 8
        start = self.vertices + 2 * (header & 65535)
        for i in range((header >> 16) & 31):
            address = start + 2 * i
            if address + 2 > self.colors:
                raise ValueError(f'Invalid packed vertex at {address:#x}')
            packed, = unpack_from('<H', self.data, address)
            points.append((256 - 16 * (packed & 31), (packed >> 10) * 8 * units,
                           16 * ((packed >> 5) & 31)))
            offsets.append(address)
        faces = []
        face = offset + 8
        while face + 8 <= self.vertices:
            first = self.word(face)
            indices = self.word(face + 4)
            shifts = (0, 5, 10) if indices & 0x100000 else (0, 5, 10, 15)
            corners = [indices >> s & 31 for s in shifts]
            if max(corners) >= len(points):
                raise ValueError(f'Invalid vertex index at {face:#x}')
            descriptor, flags, normal = self.surface(face)
            triangles = _triangulate([points[i] for i in corners],
                                     [offsets[i] for i in corners], flags, descriptor)
            faces.append((face, descriptor, normal, triangles))
            face += 8
            if first >> 30:
                break
        else:
            raise ValueError(f'Unterminated part at {offset:#x}')
        self.protected.update(range(offset, face, 4))
        self.parts[offset] = units, faces
        return units, faces

    def add(self, placement, triangles, descriptor, normal, face, part, entry, units, cell_top):
        i = len(self.instances)
        if i >= 500_000:
            raise ValueError('Collision grid exceeds supported placement count')
        self.instances.append(Instance(i, descriptor, placement, triangles, normal,
                                       face, part, entry, units, cell_top))

    def scan(self):
        direct_seen = set()
        for cell in range(256 * self.rows):
            pointer = self.base + 4 * cell
            value = self.word(pointer)
            if not value & 0x80000000:
                continue
            self.protected.add(pointer)
            cube = self.base + 4 * (value & 0x1ffff)
            while True:
                header = self.word(cube)
                count = header >> 26 & 15
                following = cube + 4 * (count + 1)
                if following > self.vertices:
                    raise ValueError(f'Invalid cell list at {cube:#x}')
                self.protected.update(range(cube, following, 4))
                if count:
                    placement = (0x8000 - 256 * (cell % 256), 256 * (header & 127),
                                 256 * (cell // 256) - 0x7f00)
                    entry = cube + 8
                    while entry < following:
                        reference = self.word(entry)
                        part = self.base + 4 * (reference & 65535)
                        units, faces = self.part(part)
                        for face, desc, normal, tris in faces:
                            self.add(placement, tris, desc, normal, face, part, entry,
                                     units, (header >> 2) & 0xfe0)
                        entry += 4 * (1 + (reference >> 30))
                    if entry != following:
                        raise ValueError(f'Invalid entry length at {cube:#x}')
                else:
                    face = self.direct + 36 * (header >> 14 & 255)
                    if face not in direct_seen:
                        if face + 36 > self.end:
                            raise ValueError(f'Invalid direct quad at {face:#x}')
                        direct_seen.add(face)
                        desc, flags, normal = self.surface(face)
                        heights = unpack_from('<4h', self.data, face + 12)
                        xz = unpack_from('<8H', self.data, face + 20)
                        points = [(0x8100 - xz[2*i], y, xz[2*i+1] - 0x7f00)
                                  for i, y in enumerate(heights)]
                        tris = _triangulate(points, (None,) * 4, flags, desc)
                        self.add((0, 0, 0), tris, desc, normal, face, None, cube, 0, 0)
                if header & 0x40000000:
                    break
                cube = following
        return tuple(self.instances)

    def protect_events(self):
        # A breakable entry can select another part after load. That hidden
        # placement has no editable Blender face to authorize a shared write.
        seen = set()
        while self.alternates - seen:
            for offset in self.alternates - seen:
                seen.add(offset)
                _, faces = self.part(offset)
                for _, descriptor, _, triangles in faces:
                    self.protected.update((descriptor, descriptor + 4))
                    for tri in triangles:
                        self.protected.update(p for p in tri.vertex_offsets if p is not None)


def decode(data):
    """Return all placed library faces and each distinct direct world quad."""
    return _Grid(data).scan()


def _cross(points):
    a, b, c = points
    x, y, z = (b[i] - a[i] for i in range(3))
    u, v, w = (c[i] - a[i] for i in range(3))
    return y*w - z*v, z*u - x*w, x*v - y*u


def _dot(a, b):
    return sum(i*j for i, j in zip(a, b))


def _normal(instance, triangles):
    before = _cross(instance.triangles[0].vertices)
    after = _cross(triangles[0])
    if _dot(before, after) <= 0 or not _dot(before, instance.normal):
        raise ValueError('Degenerate, inverted or unsupported collision plane')
    if len(triangles) == 2:
        other = _cross(triangles[1])
        if _dot(after, other) <= 0 or _dot(after, after)*_dot(other, other) != _dot(after, other)**2:
            raise ValueError('Both triangles of the collision quad must form one oriented plane')
    if _dot(before, after)**2 == _dot(before, before)*_dot(after, after):
        return instance.normal
    scale = (511 if _dot(before, instance.normal) > 0 else -511) / hypot(*after)
    return tuple(round(x * scale) for x in after)


def vertex_steps(units):
    return 16, 8 * units, 16


def _vertex_word(point, units):
    x, y, z = point
    if not (0 <= x <= 256 and 0 <= z <= 256 and 0 <= y <= 256 * units):
        raise ValueError('Vertex leaves its source collision cell')
    if any(v % step for v, step in zip(point, vertex_steps(units))):
        raise ValueError(f'Vertex must lie on the encoded grid (16, {8 * units}, 16)')
    return ((256-x)//16) | ((z//16) << 5) | ((y//(8*units)) << 10)


def _points(value):
    try:
        points = tuple(tuple(p) for p in value)
    except TypeError as exc:
        raise ValueError('Expected three XYZ vertices') from exc
    if len(points) != 3 or any(len(p) != 3 or any(type(c) is not int for c in p) for p in points):
        raise ValueError('Expected three integer XYZ vertices with original corner order')
    return points


def encode(data, edits):
    """Apply {(instance_id, triangle_index): {'vertices': ..., 'flags': ...}}.

    Either field may be omitted. Changes are exact (no snapping), in-place
    in layout, and must agree across all occurrences of shared storage.
    Raises ValueError before returning any output for an unsupported edit.
    """
    grid = _Grid(data)
    instances = grid.scan()
    if not isinstance(edits, Mapping):
        raise ValueError('Expected a mapping of triangle edits')
    if not edits:
        return bytes(data)
    remaining = set(edits)
    requests = {}

    def request(offset, fmt, value):
        key = offset, fmt
        if requests.setdefault(key, value) != value:
            raise ValueError(f'Conflicting edits to shared collision data at {offset:#x}; '
                             'all triangles and placements sharing the field must agree')

    for instance in instances:
        triangles = []
        changed = False
        for tri in instance.triangles:
            key = instance.instance_id, tri.index
            edit = edits.get(key, {})
            remaining.discard(key)
            if not isinstance(edit, Mapping) or set(edit) - {'vertices', 'flags'}:
                raise ValueError(f'Unsupported collision edit fields for triangle {key}')
            flags = edit.get('flags', tri.flags)
            if type(flags) is not int or not 0 <= flags <= 0x7fffffff:
                raise ValueError('Invalid collision attributes (bit 31 is reserved for grid pointers)')
            request(instance.descriptor_id, '<I', flags)
            points = _points(edit['vertices']) if 'vertices' in edit else tri.vertices
            triangles.append(points)
            for point, old, offset in zip(points, tri.vertices, tri.vertex_offsets):
                if point != old:
                    if offset is None:
                        raise ValueError('Implicit cell corners and direct quad vertices are read-only')
                    if point[1] > instance.cell_top:
                        raise ValueError('Vertex exceeds the collision cell height bound')
                    value = _vertex_word(point, instance.height_units)
                    changed = True
                elif offset is not None:
                    value, = unpack_from('<H', data, offset)
                else:
                    continue
                request(offset, '<H', value)
        normal = _normal(instance, triangles) if changed else instance.normal
        offset = instance.descriptor_id + 4
        packed = grid.word(offset) & 0xc0000000
        for i, component in enumerate(normal):
            packed |= (component & 1023) << (10*i)
        request(offset, '<I', packed)
    if remaining:
        raise ValueError(f'Unknown collision triangle: {next(iter(remaining))!r}')
    grid.protect_events()
    result = bytearray(data)
    for (offset, fmt), value in requests.items():
        if unpack_from(fmt, data, offset)[0] != value:
            if offset in grid.protected:
                raise ValueError(f'Edit at {offset:#x} also affects structure or an event replacement')
            pack_into(fmt, result, offset, value)
    return bytes(result)
