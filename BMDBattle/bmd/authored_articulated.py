"""Author a converted PC hierarchy with rigid node-owned position slots."""
from dataclasses import dataclass
import struct

from .authored_static import (AuthoredBMD, DEFAULT_PC_TEXTURE, MAX_COMMANDS,
                              _texture_bytes, _triangle)
from .parser import BMDFile, ENTRY_SIZE
from .rebuild import ORDINARY, STREAMS, Packet, Triangle, _packet, packed_position, packet_streams


@dataclass(frozen=True)
class Joint:
    name: str
    word: int
    parent: int | None
    offset: tuple


@dataclass(frozen=True)
class Part:
    shared: int
    count: int
    texture: str
    packet: Packet


def _serialize(joints, parts):
    head = (len(joints) + 1) * ENTRY_SIZE
    payload = bytearray(head)
    children = [[] for _ in joints]
    for i, joint in enumerate(joints):
        if joint.parent is not None:
            children[joint.parent].append(i + 1)
    for i, (joint, part) in enumerate(zip(joints, parts, strict=True)):
        entry = (i + 1) * ENTRY_SIZE
        struct.pack_into('<32sI3h', payload, entry, _texture_bytes(joint.name),
                         joint.word, *joint.offset)
        if len(children[i]) > 8:
            raise ValueError(f'{joint.name}: BMD allows at most eight direct children')
        struct.pack_into('<I', payload, entry+0x6c, len(children[i]))
        struct.pack_into(f'<{len(children[i])}I', payload, entry+0x70, *children[i])
        if part is None:
            if i == 0:
                # The reader uses entry zero's first stream pointer to recover
                # the table extent, including when that entry has no geometry.
                struct.pack_into('<I', payload, entry+0x38, head)
            continue
        struct.pack_into('<3I', payload, entry+0x2c, len(part.packet.records),
                         part.count, part.shared)
        struct.pack_into('<32s', payload, entry+0x48, _texture_bytes(part.texture))
        for (role, field), stream in zip(STREAMS, packet_streams(part.packet), strict=True):
            struct.pack_into('<I', payload, entry+field, len(payload))
            payload.extend(stream)
            if role == 'sect2_off':
                payload.extend(bytes(part.count * 4))
    return struct.pack('<I', len(payload)) + payload


def _read(bmd):
    joints, parts = [], []
    for i, node in enumerate(bmd.submeshes):
        joints.append(Joint(node.name, node.node_type_bone, bmd.parent_by_index.get(i), node.bone_pos))
        parts.append(Part(node.shared_verts, node.C4, node.texture, _packet(bmd, node))
                     if node.has_geometry() else None)
    return tuple(joints), tuple(parts)


def is_authored(bmd):
    """Admit full rewrites only for this writer's reproducible envelope."""
    if (len(bmd.submeshes) < 2 or bmd.position_count_mode != 'direct'
            or bmd.corner_encoding != 'i16_uv32'
            or any(bmd.stream_spans.get(node.sect2_off) != 16*node.C4
                   for node in bmd.submeshes if node.has_geometry())):
        return False
    try:
        joints, parts = _read(bmd)
        return (_serialize(joints, parts) == bmd.data
                and all(part is None or
                        (part.count and not any(part.packet.window[part.count:])
                         and not any(word & 0xC0000000 for word in part.packet.window)
                         and all(row.indices[3] == 32767 and min(row.indices[:3]) >= 0
                                 for row in part.packet.records))
                        for part in parts))
    except (ValueError, struct.error):
        return False


def build(joints, points, owners, triangles, textures, *, origin=None, quantization=()):
    """Positions are rest-grid coordinates; allocate shared slots by last use."""
    if len(joints) < 2 or len(joints) > 4096:
        raise ValueError('An articulated BMD requires 2–4096 bones')
    if joints[0].word != ORDINARY or joints[0].parent is not None:
        raise ValueError('The root must be the ordinary native ID0')
    previous = {0}
    for i, joint in enumerate(joints[1:], 1):
        if (joint.parent not in previous or joint.word & 0xf000 not in (0x1000, 0x2000, 0x8000)
                or not joint.word & 0xfff):
            raise ValueError(f'{joint.name}: unsupported hierarchy or joint type')
        previous.add(i)
    if set(range(len(points))) != {v for tri in triangles for v in tri.points}:
        raise ValueError('Articulated BMD requires a face for every vertex; remove loose geometry')

    pivots, owned, pending, last_use = [], [[] for _ in joints], [[] for _ in joints], {}
    for joint in joints:
        parent = pivots[joint.parent] if joint.parent is not None else (0, 0, 0)
        # ID0's header translation is preserved, but ignored by the native transform.
        pivots.append(tuple(a+b for a, b in zip(parent, joint.offset, strict=True))
                      if joint.word & 0xfff else parent)
    for v, owner in enumerate(owners):
        owned[owner].append(v)
    for face, (tri, texture) in enumerate(zip(triangles, textures, strict=True)):
        owner = max(owners[v] for v in tri.points)
        pending[owner].append((face, tri, texture))
        for v in tri.points:
            last_use[v] = max(owner, last_use.get(v, owner))

    parts, pool = [], []
    for i, joint in enumerate(joints):
        if not pending[i]:
            if owned[i]:
                raise ValueError(f'{joint.name}: needs a surface of its own to supply shared positions')
            parts.append(None)
            continue
        materials = {material or DEFAULT_PC_TEXTURE for _, _, material in pending[i]}
        if len(materials) != 1:
            raise ValueError(f'{joint.name}: a BMD node can use only one texture')
        if not owned[i] or len(pending[i]) > MAX_COMMANDS:
            raise ValueError(f'{joint.name}: invalid position or command count')
        live = max((index + 1 for index, v in enumerate(pool) if last_use[v] >= i), default=0)
        # A retained prefix cannot be compacted by a later producer. Put the
        # longest-lived new points first so trailing dead slots can be reused.
        local = sorted(owned[i], key=lambda v: -last_use[v])
        pool = pool[:live] + local
        count = len(local)
        if live + 3*count > 3072:
            raise ValueError(f'{joint.name}: exceeds the native BMD position scratch space')
        positions = []
        for v in local:
            xyz = tuple(a-b for a, b in zip(points[v], pivots[i], strict=True))
            if any(not -512 <= value <= 511 for value in xyz):
                raise ValueError(f'{joint.name}: point {v} exceeds the local signed10 position grid')
            positions.append(packed_position(xyz))
        slots = {v: slot for slot, v in enumerate(pool)}
        pool_points = [points[v] for v in pool]
        records = []
        for face, tri, _material in pending[i]:
            try:
                indexed = Triangle(tuple(slots[v] for v in tri.points), tri.uvs, tri.rgb)
            except KeyError as error:
                raise ValueError(f'{joint.name}: shared point was lost before use') from error
            records.append(_triangle(pool_points, indexed, face+1))
        parts.append(Part(live, count, materials.pop(),
                          Packet(tuple(positions) + (0,) * (2 * count), tuple(records))))
    data = bytes(_serialize(joints, parts))
    readback = BMDFile.from_bytes('authored-articulated.bmd', data)
    if tuple(readback.node_order()) != tuple(range(len(joints))) or _read(readback) != (joints, tuple(parts)):
        raise ValueError('Generated articulated BMD failed internal hierarchy/packet readback')
    return AuthoredBMD(data, origin, tuple(quantization))
