"""Read BMD resources relative to the payload after the four-byte size field.

Corner numbers are physical stream positions, not the old speculative A/B/C/D
labels. See docs/FORMAT_SPEC.md for the evidence and remaining limitations.
"""

from dataclasses import dataclass
from pathlib import Path
import struct

PAYLOAD_BASE = 4
ENTRY_SIZE = 0x90


def read_cstring(data, offset, maxlen=32):
    return data[offset:offset + maxlen].split(b"\0", 1)[0].decode("ascii", errors="replace")


def decode_position_10_10_10_2(packed):
    # Retain the historical display unit; absolute game-unit scale is separate.
    values = [(packed >> shift) & 1023 for shift in (0, 10, 20)]
    return tuple((value - 1024 if value >= 512 else value) / 511.0 for value in values)


def resolve_index(value, max_idx):
    if value == 0x7FFF:
        return -1
    resolved = abs(value - 0x10000 if value >= 0x8000 else value)
    return resolved if resolved < max_idx else -1


@dataclass(frozen=True)
class FaceCommand:
    offset: int
    raw_indices: tuple[int, int, int, int]
    indices: tuple[int, ...]
    uvs: tuple[tuple[float, float], ...]
    colors: tuple[tuple[int, int, int, int], ...]
    uv_offset: int
    color_offset: int
    opaque: bool = False

    @property
    def is_quad(self):
        return len(self.indices) == 4


class BMDSubmesh:
    def __init__(self, data, entry_offset):
        self.entry_offset = entry_offset
        self.name = read_cstring(data, entry_offset)
        self.node_type_bone = struct.unpack_from("<I", data, entry_offset + 0x20)[0]
        self.node_type = (self.node_type_bone >> 12) & 15
        self.bone_id = self.node_type_bone & 4095
        self.bone_pos = struct.unpack_from("<3h", data, entry_offset + 0x24)
        (self.C0, self.C4, self.shared_verts, self.sect2_off, self.sect3_off,
         self.data_off, self.post_off) = struct.unpack_from("<7I", data, entry_offset + 0x2C)
        self.position_count = self.C4
        self.texture = read_cstring(data, entry_offset + 0x48)
        self.idx_off, self.child_count = struct.unpack_from("<2I", data, entry_offset + 0x68)
        if self.child_count > 8:
            raise ValueError("Unsupported child count in " + self.name)
        self.children = list(struct.unpack_from("<8I", data, entry_offset + 0x70))

    def has_geometry(self):
        # A render packet may consume only inherited slots.
        return self.C0 > 0


class BMDFile:
    def __init__(self, filepath):
        self._parse(filepath, Path(filepath).read_bytes())

    @classmethod
    def from_bytes(cls, filepath, data):
        """Reparse an in-memory output without creating a temporary resource."""
        result = cls.__new__(cls)
        result._parse(filepath, bytes(data))
        return result

    @classmethod
    def read_hierarchy(cls, filepath):
        """Read the fixed node table without loading the surface streams."""
        path = Path(filepath)
        with path.open('rb') as stream:
            stream.seek(0, 2)
            filesize = stream.tell()
            stream.seek(0)
            start = stream.read(PAYLOAD_BASE + 2 * ENTRY_SIZE)
            count = cls._node_count(start, filesize)
            remaining = (count - 1) * ENTRY_SIZE
            tail = stream.read(remaining)
            if len(tail) != remaining:
                raise ValueError('Truncated BMD node table')
        result = cls.__new__(cls)
        result.filepath = str(path)
        result.data = start + tail
        result._parse_hierarchy(count)
        return result

    def _parse(self, filepath, data):
        self.filepath = str(filepath)
        self.filename = Path(filepath).name
        self.data = data
        self.filesize = len(self.data)
        count = self._node_count(data, self.filesize)
        self.header_size_field = self.filesize - PAYLOAD_BASE
        self._parse_hierarchy(count)
        self._select_layout()
        self._commands = {}

    @staticmethod
    def _node_count(data, filesize):
        if len(data) < PAYLOAD_BASE + 2 * ENTRY_SIZE:
            raise ValueError("Truncated BMD node table")
        if struct.unpack_from("<I", data)[0] != filesize - PAYLOAD_BASE:
            raise ValueError("BMD payload size does not match file size")
        first_positions = struct.unpack_from("<I", data, 0x94 + 0x38)[0]
        if first_positions % ENTRY_SIZE or first_positions < 2 * ENTRY_SIZE:
            raise ValueError("Invalid BMD node table extent")
        if PAYLOAD_BASE + first_positions > filesize:
            raise ValueError("BMD node table exceeds file size")
        return first_positions // ENTRY_SIZE - 1

    def _parse_hierarchy(self, count):
        self.submeshes = [BMDSubmesh(self.data, 0x94 + i * ENTRY_SIZE) for i in range(count)]
        self.parent_by_index = {}
        for parent, sm in enumerate(self.submeshes):
            for child in sm.children[:sm.child_count]:
                child -= 1
                if child < 0 or child >= count or child in self.parent_by_index:
                    raise ValueError("Invalid or multiply-parented BMD node")
                self.parent_by_index[child] = parent
        # Validate hierarchy now, including disconnected cycles.
        for i in range(count):
            self.get_bone_offset(i)

    def _select_layout(self):
        """Recognize the tightly delimited compact / triplet-count families.

        Do not infer ordinary counts from gaps: converted files can reserve
        four times their packed-position storage. Triplet counts require a
        consistent whole-file layout, corroborated by paired original assets.
        The original C4 field is always retained for diagnostics.
        """
        bounds = sorted({self.filesize - PAYLOAD_BASE} | {
            getattr(s, field) for s in self.submeshes
            for field in ('sect2_off', 'sect3_off', 'data_off', 'idx_off', 'post_off')
            if 0 < getattr(s, field) < self.filesize - PAYLOAD_BASE})
        spans = {offset: end - offset for offset, end in zip(bounds, bounds[1:])}
        self.stream_spans = spans
        geometry = [s for s in self.submeshes if s.has_geometry()]
        compact = bool(geometry) and all(
            spans.get(s.idx_off) == s.C0 * 4 and spans.get(s.data_off) == s.C0 * 8
            for s in geometry)
        self.corner_encoding = 'u8_uv8' if compact else 'i16_uv32'
        own = [s for s in geometry if s.C4]
        grouped = bool(own) and all(
            spans.get(s.sect2_off, 0) > 0 and spans[s.sect2_off] % 4 == 0 and
            (spans[s.sect2_off] // 4 + 2) // 3 == s.C4 for s in own)
        grouped = grouped and any(spans[s.sect2_off] // 4 > s.C4 for s in own)
        self.position_count_mode = 'triplet_groups' if grouped else 'direct'
        self.layout_notes = []
        if grouped:
            for s in own:
                s.position_count = spans[s.sect2_off] // 4
            self.layout_notes.append('C4 counts triplet groups; physical position counts recovered from consistent stream bounds. No runtime capture for this variant.')
        if compact:
            self.layout_notes.append('Compact byte indices/UVs; UV precision is quantized, colors retain physical order without independent capture validation.')

    def _check_range(self, offset, size):
        if offset < 0 or size < 0 or offset + size > self.filesize:
            raise ValueError("BMD read outside file: offset=0x%X size=%d" % (offset, size))

    def resource_offset(self, stored_offset, size=0):
        absolute = PAYLOAD_BASE + stored_offset
        self._check_range(absolute, size)
        return absolute

    def node_order(self):
        def visit(i):
            yield i
            for child in self.submeshes[i].children[:self.submeshes[i].child_count]:
                yield from visit(child - 1)
        for i in range(len(self.submeshes)):
            if i not in self.parent_by_index:
                yield from visit(i)

    def get_bone_offset(self, submesh_index, accumulate=True):
        result = [0.0, 0.0, 0.0]
        seen = set()
        while submesh_index is not None:
            if submesh_index in seen:
                raise ValueError("Cyclic BMD hierarchy")
            seen.add(submesh_index)
            for axis, value in enumerate(self.submeshes[submesh_index].bone_pos):
                result[axis] += value / 511.0
            if not accumulate:
                break
            submesh_index = self.parent_by_index.get(submesh_index)
        return tuple(result)

    def get_own_positions(self, submesh):
        start = self.resource_offset(submesh.sect2_off, submesh.position_count * 4)
        return [decode_position_10_10_10_2(struct.unpack_from("<I", self.data, start + i * 4)[0])
                for i in range(submesh.position_count)]

    def iter_position_pools(self, use_hierarchy=True):
        """Retain the prefix in runtime slots; overwrite own slots for each node.

        Each value carries its original owner so shared vertices retain the
        owner's transform and connectivity. This is not a tail-of-file copy.
        """
        pool = []
        for i in self.node_order():
            sm = self.submeshes[i]
            if not sm.has_geometry():
                continue
            if sm.shared_verts > len(pool):
                raise ValueError("Unavailable shared position prefix in " + sm.name)
            pool = pool[:sm.shared_verts]
            offset = self.get_bone_offset(i, accumulate=use_hierarchy)
            for local, pos in enumerate(self.get_own_positions(sm)):
                pool.append(((i, local), tuple(x + y for x, y in zip(pos, offset))))
            yield i, tuple(pool)

    def get_positions(self, submesh, prev_submesh=None):
        """Diagnostic positions in accumulated static model space."""
        for i, pool in self.iter_position_pools():
            if self.submeshes[i] is submesh:
                return [position for _source, position in pool]
        return []

    def get_commands(self, submesh):
        key = self.submeshes.index(submesh)
        if key in self._commands:
            return self._commands[key]
        compact = self.corner_encoding == 'u8_uv8'
        index_stride, uv_stride = (4, 8) if compact else (8, 32)
        idx = self.resource_offset(submesh.idx_off, submesh.C0 * index_stride)
        uv = self.resource_offset(submesh.data_off)
        color = self.resource_offset(submesh.post_off)
        rows = tuple(struct.unpack_from('<4B' if compact else '<4h', self.data, idx + i * index_stride)
                     for i in range(submesh.C0))
        short = self._short_opaque_command(submesh, rows) if not compact else None
        commands = []
        for i, raw in enumerate(rows):
            n = 3 if raw[3] == (255 if compact else 32767) else 4
            if i == short:
                commands.append(FaceCommand(idx+i*index_stride, raw, (), (), (), uv, color, True))
                uv += 16
                color += 8
                continue
            self._check_range(uv, uv_stride)
            values = struct.unpack_from('<8B' if compact else '<8f', self.data, uv)
            if compact:
                # Original compact quads store UVs in perimeter order. Paired
                # bd_kadu/kadu records establish swap(2,3), V flip and /255.
                order = (0, 1, 2) if n == 3 else (0, 1, 3, 2)
                uvs = tuple((values[j * 2] / 255.0, 1 - values[j * 2 + 1] / 255.0) for j in order)
            else:
                uvs = tuple((values[j * 2], values[j * 2 + 1]) for j in range(n))
            self._check_range(color, n * 4)
            colors = tuple(struct.unpack_from("<4B", self.data, color + j * 4) for j in range(n))
            commands.append(FaceCommand(idx + i * index_stride, raw, tuple(abs(v) for v in raw[:n]),
                                        uvs, colors, uv, color))
            color += n * 4
            uv += uv_stride
        self._commands[key] = tuple(commands)
        return self._commands[key]

    def _short_opaque_command(self, sm, rows):
        # A measured physical exception, not a decoder for its semantics.
        # The lane marker alone is insufficient; require both independent
        # spans and confirm the expected padding in every ordinary record.
        n = len(rows)
        if (n < 2
                or self.stream_spans.get(sm.idx_off) != 8*n
                or self.stream_spans.get(sm.data_off) != 32*n-16
                or self.stream_spans.get(sm.post_off) != 12*n-4
                or any(row[3] != 32767 for row in rows)):
            return None
        pool_end = sm.shared_verts+sm.position_count
        unknown = [i for i, row in enumerate(rows) if any(abs(v) >= pool_end for v in row[:3])]
        if len(unknown) != 1:
            return None
        i, = unknown
        marker, u, v, _ = rows[i]
        if marker < sm.shared_verts+3*sm.C4 or not (0 <= u < pool_end and 0 <= v < pool_end):
            return None
        start = self.resource_offset(sm.data_off, 32*n-16)
        pad = b'\0\0\x80\xbf'*2
        if all(self.data[p:p+8] == pad for j in range(n) if j != i
               for p in (start+32*j+24-(16 if j > i else 0),)):
            return i
        return None

    # Compatibility for older diagnostics: C,D,A[,B] label physical corners.
    def get_faces(self, submesh, remap_table=None):
        if remap_table:
            raise ValueError("Historical remaps are incompatible with payload-relative decoding")
        result = []
        for command in self.get_commands(submesh):
            if command.opaque:
                result.append((-1, -1, -1, -1, False, False))
                continue
            c, d, a = command.indices[:3]
            b = command.indices[3] if command.is_quad else -1
            valid = all(index < submesh.shared_verts + submesh.position_count for index in command.indices)
            result.append((a, b, c, d, command.is_quad, valid))
        return result

    def get_uvs(self, submesh, face_idx, is_quad):
        command = self.get_commands(submesh)[face_idx]
        if command.opaque:
            raise ValueError('No decoded UVs for a physically short opaque BMD command')
        uv = command.uvs
        return uv[0], uv[1], uv[2], uv[3] if len(uv) == 4 else None

    def get_colors(self, submesh):
        return [command.colors for command in self.get_commands(submesh)]
