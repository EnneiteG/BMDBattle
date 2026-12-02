"""Experimental deletion of one own position and its entire incident commands.

Only ordinary converted/direct render nodes are edited. Byte provenance is
copied from the immutable original; no normal, position or corner is invented.
The scratch guard is scoped to the declared packets of this resource.
"""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import struct

from .parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE


STREAMS = ('sect2_off', 'sect3_off', 'idx_off', 'data_off', 'post_off')


def require(condition, message):
    if not condition:
        raise ValueError('Vertex deletion: ' + message)


def _ranges(bmd, pools):
    """Protect all known physical reads, including non-active 3*C4 S2 lanes."""
    table_end = PAYLOAD_BASE + ENTRY_SIZE*(len(bmd.submeshes)+1)
    spans = {}
    for owner, node in enumerate(bmd.submeshes):
        offsets = tuple(getattr(node, stream) for stream in STREAMS)
        require(all(table_end <= PAYLOAD_BASE+off <= bmd.filesize and off < 2**31
                    and off % 4 == 0 for off in offsets), 'invalid stream offset or alignment')
        if owner not in pools:
            require(node.C0 == node.C4 == node.shared_verts == 0,
                    'ambiguous empty node counts')
            continue
        commands = bmd.get_commands(node)
        require(not any(c.opaque for c in commands), 'opaque command blocks the packet dependency proof')
        corners = sum(len(c.indices) for c in commands)
        for stream, size in zip(STREAMS, (node.C4*12, node.C0*4, node.C0*8, node.C0*32, corners*4)):
            start = bmd.resource_offset(getattr(node, stream), size)
            spans[owner, stream] = (start, start+size)
    return spans


def _check_packets(bmd, pools, owner, local):
    """Over-approximate residuals even if same-resource packets repeat/are omitted."""
    target = bmd.submeshes[owner]
    s, d = target.shared_verts, target.C4
    changed = set(range(s+local, s+d)) | set(range(s+3*(d-1), s+3*d))
    for index, pool in pools.items():
        node = bmd.submeshes[index]
        require(node.node_type_bone & ~0xFFF == 0x1000, 'non-ordinary geometry packet in source')
        start, end = node.shared_verts, node.shared_verts + 3*node.C4
        require(end <= 3072, 'position footprint exceeds the known scratch window')
        commands = bmd.get_commands(node)
        reads = {slot for command in commands for slot in command.indices}
        require(all(slot < len(pool) for slot in reads), 'out-of-pool command reference')
        if index == owner:
            require(all(s <= slot for slot in reads), 'mixed-owner target command')
            continue
        require(not any(o == owner and p >= local for (o, p), _ in pool[:start]),
                'deleted or shifted position belongs to a shared prefix')
        require(not any(slot in changed and not start <= slot < end for slot in reads),
                'another packet can read changed scratch slots before overwriting them')


def _check_roundtrip(original, result, pools, owner, local, kept, remapped):
    after = BMDFile.from_bytes(original.filepath, result)
    require((after.corner_encoding, after.position_count_mode) == ('i16_uv32', 'direct'),
            'encoded output changes the inferred layout')
    require(after.parent_by_index == original.parent_by_index, 'encoded hierarchy differs')

    def identity(source):
        o, p = source
        return (o, p+1) if o == owner and p >= local else source

    new_pools = dict(after.iter_position_pools())
    require(new_pools.keys() == pools.keys(), 'encoded packet set differs')
    for index, pool in pools.items():
        wanted_pool = tuple(pair for pair in pool if pair[0] != (owner, local))
        require(tuple((identity(source), point) for source, point in new_pools[index]) == wanted_pool,
                'encoded position provenance or placement differs')
        old_cmd = original.get_commands(original.submeshes[index])
        new_cmd = after.get_commands(after.submeshes[index])
        wanted_indices = remapped if index == owner else [c.raw_indices for c in old_cmd]
        require([c.raw_indices for c in new_cmd] == wanted_indices, 'encoded command records differ')
        old_order = kept if index == owner else range(len(old_cmd))
        for ci, old_ci in enumerate(old_order):
            new_sources = tuple(identity(new_pools[index][j][0]) for j in new_cmd[ci].indices)
            old_sources = tuple(pool[j][0] for j in old_cmd[old_ci].indices)
            require(new_sources == old_sources, 'encoded surviving corner provenance differs')


@dataclass(frozen=True)
class VertexDeletion:
    document: object
    payload: bytes
    source: tuple
    removed_commands: tuple
    removed_faces: frozenset

    def serialize(self):
        return self.payload

    def report(self):
        original = self.document.source_bytes
        return {
            'scope': 'Experimental ordinary converted/direct vertex deletion; not qualified in game.',
            'size': len(self.payload), 'byte_identical': False,
            'changed_bytes': len(self.payload)-len(original) + sum(a != b for a, b in zip(self.payload, original)),
            'source_sha256': self.document.source_sha256, 'output_sha256': sha256(self.payload).hexdigest(),
            'deleted_position': self.source, 'deleted_commands': self.removed_commands,
            'deleted_triangles': len(self.removed_faces),
        }

    def write_new(self, destination):
        if self.document.source_path.read_bytes() != self.document.source_bytes:
            raise ValueError('Original BMD changed before writing')
        with Path(destination).open('xb') as handle:
            handle.write(self.payload)
        return self.report()


def prepare_deletion(bmd, document, source):
    """Encode from a missing (owner, own position), independent of its numeric value."""
    raw = document.source_bytes
    require(raw == bmd.data, 'original BMD changed during export preparation')
    require((bmd.corner_encoding, bmd.position_count_mode) == ('i16_uv32', 'direct'),
            'converted/direct layout required')
    owner, local = source
    require(owner not in document.uv_index_alias_nodes(), 'aliased BMD UV/index packet cannot be rebuilt')
    pools = dict(bmd.iter_position_pools())
    require(owner in pools, 'position owner is not a geometry node')
    node = bmd.submeshes[owner]
    require(node.bone_id != 0, 'ID0 collision geometry is protected')
    require(owner != 0, 'first S2 offset fixes the node table extent')
    require(node.node_type_bone & ~0xFFF == 0x1000, 'target is not an ordinary render node')
    require(0 <= local < node.C4 and node.C4 > 1, 'position deletion would empty the own pool')

    ranges = _ranges(bmd, pools)
    _check_packets(bmd, pools, owner, local)
    commands = bmd.get_commands(node)
    removed, kept, removed_faces = [], [], set()
    removed_slot = node.shared_verts + local
    for ci, command in enumerate(commands):
        require(all(0 <= j < 32767 for j in command.raw_indices[:len(command.indices)]),
                'signed or reserved target command index')
        triangles = ((0, 1, 2), (2, 1, 3)) if command.is_quad else ((0, 1, 2),)
        require(len(set(command.indices)) == len(command.indices), 'ambiguous repeated target command corner')
        hits = [removed_slot in (command.indices[a], command.indices[b], command.indices[c])
                for a, b, c in triangles]
        require(not any(hits) or all(hits), 'a triangle of an incident quad would survive; conversion unsupported')
        if all(hits):
            removed.append(ci)
            removed_faces.update((owner, ci, ti) for ti in range(len(triangles)))
        else:
            kept.append(ci)
    require(removed and kept, 'requires an incident command and at least one surviving command')

    # Declared starts bound the original storage. Keep old inactive bytes and
    # opaque S3 tail in place; do not use them as capacity for larger streams.
    offsets = sorted({bmd.filesize} | {
        PAYLOAD_BASE+getattr(n, key) for n in bmd.submeshes for key in STREAMS})
    ends = dict(zip(offsets, offsets[1:]))
    first_color = ranges[owner, 'post_off'][0]
    rgba, color = [], first_color
    for command in commands:
        end = color+4*len(command.indices)
        rgba.append(raw[color:end])
        color = end
    for key in ('idx_off', 'data_off', 'post_off', 'sect3_off'):
        start, end = ranges[owner, key]
        require(sum(PAYLOAD_BASE+getattr(n, stream) == start
                    for n in bmd.submeshes for stream in STREAMS) == 1,
                'aliased target stream start for '+key)
        wanted = color-first_color if key == 'sect3_off' else end-start
        require(ends.get(start) == start+wanted, 'unproven target storage window for '+key)
    require((rgba[kept[0]][3] & 2) == (rgba[0][3] & 2), 'texture-load bit in first color would change')

    remapped = [tuple(j-(j > removed_slot) if k < len(commands[ci].indices) else j
                     for k, j in enumerate(commands[ci].raw_indices)) for ci in kept]
    result = bytearray(raw)
    for key, stride, payload in (
        ('idx_off', 8, b''.join(struct.pack('<4h', *row) for row in remapped)),
        ('data_off', 32, None), ('sect3_off', 4, None),
        ('post_off', None, b''.join(rgba[ci] for ci in kept)),
    ):
        start, end = ranges[owner, key]
        if payload is None:
            payload = b''.join(raw[start+ci*stride:start+(ci+1)*stride] for ci in kept)
        stop = start+len(payload)
        require(stop <= end, 'output exceeds original active storage')
        require(not any(lo < stop and start < hi for role, (lo, hi) in ranges.items() if role != (owner, key)),
                'active command storage aliases another stream or collision read')
        result[start:stop] = payload

    # Old 3*D source stays untouched: another node can read through it. Prefix
    # [0,D-1) is compacted, surplus words are exact same-slot original donors.
    pos, _ = ranges[owner, 'sect2_off']
    new_d = node.C4-1
    window = (raw[pos:pos+local*4] + raw[pos+(local+1)*4:pos+node.C4*4]
              + raw[pos+new_d*4:pos+3*new_d*4])
    result.extend(b'\0' * (-len(result) % 4))
    offset = len(result)-PAYLOAD_BASE
    require(offset+len(window) < 2**31, 'appended S2 window exceeds signed offset domain')
    result.extend(window)
    entry = PAYLOAD_BASE + ENTRY_SIZE*(owner+1)
    struct.pack_into('<I', result, 0, len(result)-PAYLOAD_BASE)
    struct.pack_into('<2I', result, entry+0x2C, len(kept), new_d)
    struct.pack_into('<I', result, entry+0x38, offset)
    payload = bytes(result)
    _check_roundtrip(bmd, payload, pools, owner, local, kept, remapped)
    return VertexDeletion(document, payload, source, tuple(removed), frozenset(removed_faces))
