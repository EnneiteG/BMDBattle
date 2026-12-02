"""Bounded physical codec for triplet-count BMDs; does not qualify a game load."""

from dataclasses import dataclass
import math
from pathlib import Path
import struct

from .parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE
from .writer import _normal, packed_xyz


STREAMS = (('sect2_off', 0x38), ('sect3_off', 0x3C), ('data_off', 0x40),
           ('idx_off', 0x68), ('post_off', 0x44))


def require(condition, reason):
    if not condition:
        raise ValueError('Grouped BMD: ' + reason)


@dataclass(frozen=True)
class Command:
    indices: tuple  # three/four active signed (converted) or unsigned (compact) indices
    uv: bytes      # exact raw record, including triangle's unused fourth UV
    rgba: bytes    # physical corners; the fourth byte is not a Blender alpha


@dataclass(frozen=True)
class Packet:
    positions: tuple  # logical packed words only, including unknown high bits
    prefix: int
    commands: tuple
    s3: bytes
    rgba_tail: bytes = b''

    @property
    def c4(self):
        return (len(self.positions) + 2) // 3


def s3_word_rows(packet):
    """Recognize only discriminated corner-repeated or padded command words.

    There is no general inference from stream length alone. This helper
    refuses ambiguous all-zero sections and all undocumented layouts.
    """
    sizes = [len(c.indices) for c in packet.commands]
    require(len(packet.s3) == 4*sum(sizes), 'S3 capacity differs from corner count')
    words = tuple(w for w, in struct.iter_unpack('<I', packet.s3))
    padded = any(words[:len(sizes)]) and not any(words[len(sizes):])
    raw, pos = [], 0
    for n in sizes:
        raw.append(words[pos:pos+n])
        pos += n
    repeated = any(words) and all(len(set(row)) == 1 for row in raw)
    require(padded != repeated, 'S3 association is ambiguous or undocumented')
    return ('command_zero_tail', words[:len(sizes)]) if padded else (
        'corner_repeated', tuple(row[0] for row in raw))


def encode_s3(style, sizes, words):
    """Encode explicitly associated words; this is not a normal generator."""
    require(len(sizes) == len(words) and all(n in (3, 4) for n in sizes)
            and all(type(v) is int and 0 <= v < 2**32 for v in words), 'invalid S3 word rows')
    if style == 'command_zero_tail':
        values = tuple(words) + (0,)*(sum(sizes)-len(sizes))
    elif style == 'corner_repeated':
        values = tuple(w for n, w in zip(sizes, words) for _ in range(n))
    else:
        raise ValueError('Grouped BMD: unknown S3 layout')
    return struct.pack(f'<{len(values)}I', *values)


def _s3_physical_rows(packet):
    """Partition an S3 span by physical corner count, without interpreting it."""
    sizes = tuple(4*len(c.indices) for c in packet.commands)
    require(len(packet.s3) == sum(sizes), 'S3 capacity differs from corner count')
    rows, start = [], 0
    for size in sizes:
        rows.append(tuple(w for w, in struct.iter_unpack('<I', packet.s3[start:start+size])))
        start += size
    return tuple(rows)


def compact_corner_order(row):
    return (row[0], row[1], row[3], row[2]) if len(row) == 4 else row


def s3_compact_corner_rows(packet):
    """Recognize authored per-corner words by repeated rigid incidences.

    Mixed and repeated commands can use different words for the same slot;
    their rows are opaque and may only be copied whole. Rigid quads provide
    a discriminant for the swapped last two lanes, as in compact UVs.
    """
    rows = _s3_physical_rows(packet)
    words = tuple(w for row in rows for w in row)
    n = len(rows)
    require(any(words) and any(words[n:]) and any(len(set(row)) != 1 for row in rows),
            'S3 association is ambiguous or undocumented')
    swapped, linear, counts = {}, {}, {}
    quads = 0
    for cmd, row in zip(packet.commands, rows):
        if (len(cmd.indices) != 4 or len(set(cmd.indices)) != 4
                or any(v < packet.prefix for v in cmd.indices)):
            continue
        quads += 1
        for i, a, b in zip(cmd.indices, compact_corner_order(row), row):
            swapped.setdefault(i, set()).add(a)
            linear.setdefault(i, set()).add(b)
            counts[i] = counts.get(i, 0)+1
    require(quads >= 4 and all(len(v) == 1 for v in swapped.values())
            and sum(len(v) > 1 for v in linear.values()) >= 2,
            'S3 association is ambiguous or undocumented')
    return rows, {i: next(iter(words)) for i, words in swapped.items() if counts[i] >= 2}


def proven_compact_s3_donor(indices, row, supported):
    return len(set(indices)) == len(indices) and all(
        supported.get(i) == word for i, word in zip(indices, compact_corner_order(row)))


def compact_s3_donors(packet, rows, supported):
    """Resolve triangle copies without treating their new slots as quad incidences.

    A triangle may corroborate its three distinct words against a translated,
    oriented half of a proven quad in the *current source packet*. Other
    congruent own quad halves must agree, even if they cannot themselves prove
    a donor. Triangles cannot prove one another.
    """
    def own(indices):
        return len(set(indices)) == len(indices) and all(i >= packet.prefix for i in indices)

    def shape(indices):
        pts = tuple(packed_xyz(packet.positions[i-packet.prefix]) for i in indices)
        if any(_normal(pts)):
            return tuple(tuple(b-a for a, b in zip(pts[0], p)) for p in pts[1:])
        return None

    direct, halves = set(), {}
    for ci, (cmd, row) in enumerate(zip(packet.commands, rows)):
        if not own(cmd.indices):
            continue
        proven = proven_compact_s3_donor(cmd.indices, row, supported)
        if proven:
            direct.add(ci)
        if len(row) != 4:
            continue
        canonical = compact_corner_order(row)
        for half in ((0, 1, 2), (2, 1, 3)):
            for r in range(3):
                slots = half[r:]+half[:r]
                key = shape(tuple(cmd.indices[j] for j in slots))
                if key is not None:
                    words = tuple(canonical[j] for j in slots)
                    candidates = halves.setdefault(key, {})
                    candidates[words] = candidates.get(words, False) or proven

    for ci, (cmd, row) in enumerate(zip(packet.commands, rows)):
        if len(row) != 3 or len(set(row)) != 3 or not own(cmd.indices):
            continue
        # A contradicted incidence cannot be repaired by shape similarity.
        if any(i in supported and supported[i] != w for i, w in zip(cmd.indices, row)):
            continue
        candidates = halves.get(shape(cmd.indices), {})
        if len(candidates) == 1 and candidates.get(row):
            direct.add(ci)
    return frozenset(direct)


@dataclass(frozen=True)
class Corners:
    compact: bool

    @property
    def sentinel(self):
        return 255 if self.compact else 32767

    @property
    def index_format(self):
        return '<4B' if self.compact else '<4h'

    @property
    def uv_size(self):
        return 8 if self.compact else 32

    def encode_indices(self, indices):
        require(len(indices) in (3, 4), 'a command needs three or four corners')
        low, high = (0, 254) if self.compact else (-32766, 32766)
        require(all(type(i) is int and low <= i <= high for i in indices),
                'active index is not representable or aliases the triangle sentinel')
        return struct.pack(self.index_format, *(indices + ((self.sentinel,) if len(indices) == 3 else ())))

    def decode_uv(self, raw, corners):
        require(len(raw) == self.uv_size and corners in (3, 4), 'invalid UV record size')
        if not self.compact:
            return tuple(struct.unpack_from('<2f', raw, j*8) for j in range(corners))
        order = (0, 1, 2) if corners == 3 else (0, 1, 3, 2)
        return tuple((raw[2*j]/255, 1-raw[2*j+1]/255) for j in order)

    def encode_uv(self, values, unused_uv):
        """Author an explicit UV record; triangle padding must be supplied raw."""
        values = tuple(values)
        require(len(values) in (3, 4) and
                all(len(pair) == 2 and all(map(math.isfinite, pair)) for pair in values),
                'invalid UV coordinates')
        require(isinstance(unused_uv, bytes) and
                len(unused_uv) == (self.uv_size//4 if len(values) == 3 else 0),
                'supply raw UV padding for triangles only')
        if not self.compact:
            try:
                return b''.join(struct.pack('<2f', *pair) for pair in values) + unused_uv
            except OverflowError as error:
                raise ValueError('Grouped BMD: UV exceeds float32') from error

        def lane(x, invert):
            require(0 <= x <= 1, 'compact UV is outside [0,1]')
            q = (1-x if invert else x)*255
            near = round(q)
            # Decoded grid values must round-trip exactly, even after the V flip.
            if x == (1-near/255 if invert else near/255):
                return near
            return math.floor(q)

        order = (0, 1, 2) if len(values) == 3 else (0, 1, 3, 2)
        return bytes(lane(x, k == 1) for j in order for k, x in enumerate(values[j])) + unused_uv

    def decode(self, positions, prefix, c0, s3, uv, indices, rgba):
        stride = struct.calcsize(self.index_format)
        require(len(uv) == self.uv_size*c0 and len(indices) == stride*c0,
                'short or padded index/UV stream, command semantics unresolved')
        records, cursor = [], 0
        for j, lanes in enumerate(struct.iter_unpack(self.index_format, indices)):
            active = lanes[:3] if lanes[-1] == self.sentinel else lanes
            end = cursor + 4*len(active)
            records.append(Command(active, uv[j*self.uv_size:(j+1)*self.uv_size], rgba[cursor:end]))
            cursor = end
        packet = Packet(tuple(v for v, in struct.iter_unpack('<I', positions)),
                        prefix, tuple(records), s3, rgba[cursor:])
        self.encode(packet)  # validate ranges without normalizing source bytes
        return packet

    def encode(self, packet):
        count = len(packet.positions)
        require(type(packet.prefix) is int and 0 <= packet.prefix <= 3072
                and packet.prefix + 3*packet.c4 <= 3072, 'scratch window exceeds 3072 slots')
        require(all(type(v) is int and 0 <= v < 2**32 for v in packet.positions),
                'invalid packed position word')
        require(isinstance(packet.s3, bytes) and len(packet.s3) % 4 == 0
                and len(packet.s3) >= 4*len(packet.commands), 'short or misaligned S3')
        require(isinstance(packet.rgba_tail, bytes) and len(packet.rgba_tail) % 4 == 0,
                'misaligned RGBA tail')
        rows, uv, rgba = [], [], []
        for cmd in packet.commands:
            rows.append(self.encode_indices(cmd.indices))
            require(all(abs(v) < packet.prefix+count for v in cmd.indices), 'out-of-pool corner')
            require(isinstance(cmd.uv, bytes) and len(cmd.uv) == self.uv_size
                    and isinstance(cmd.rgba, bytes) and len(cmd.rgba) == 4*len(cmd.indices),
                    'short or misaligned command attributes')
            uv.append(cmd.uv)
            rgba.append(cmd.rgba)
        return (struct.pack(f'<{count}I', *packet.positions), packet.s3, b''.join(uv),
                b''.join(rows), b''.join(rgba)+packet.rgba_tail)


class GroupedDocument:
    """Read/rebuild the physical partition in declared offset order.

    Offsets are payload-relative. Structurally proved short packets are
    locked: their Packet contains only ordinary commands for scratch analysis,
    never as the serialization authority. Unknown stream tails are retained,
    not decoded. Relocation of other unknown bytes is not game proof.
    """

    def __init__(self, bmd):
        require(bmd.position_count_mode == 'triplet_groups', 'unrecognized grouped C4')
        self.bmd = bmd
        self.codec = Corners(bmd.corner_encoding == 'u8_uv8')
        self.table_end = ENTRY_SIZE*(len(bmd.submeshes)+1)
        self.addresses = tuple(tuple(getattr(n, role) for role, _ in STREAMS)
                               for n in bmd.submeshes)
        bounds = sorted({p for addresses in self.addresses for p in addresses} |
                        {len(bmd.data)-PAYLOAD_BASE})
        end = len(bmd.data)-PAYLOAD_BASE
        require(bounds[0] == self.table_end and bounds[-1] == end
                and all(p % 4 == 0 for p in bounds), 'unproven stream boundary')
        self.blocks = {a: bmd.data[PAYLOAD_BASE+a:PAYLOAD_BASE+z] for a, z in zip(bounds, bounds[1:])}
        self.blocks[end] = b''
        self.packets = {}
        self.locked = set()
        for i, node in enumerate(bmd.submeshes):
            if not node.C0:
                require(node.C4 == node.shared_verts == 0, f'node {i}: dormant position producers not decoded')
                continue
            blocks = tuple(self.blocks[p] for p in self.addresses[i])
            positions = blocks[0] if node.C4 else b''
            require(len(positions) % 4 == 0 and (len(positions)//4+2)//3 == node.C4,
                    f'node {i}: C4 disagrees with physical positions')
            try:
                if not self.codec.compact and len(blocks[2]) == 32*node.C0-16:
                    rows = bmd.get_commands(node)
                    if sum(c.opaque for c in rows) == 1:
                        # Ordinary neighbors still participate in dependency
                        # planning. The short record itself has no editable
                        # or decoded geometry representation here.
                        require(all(blocks), 'opaque packet needs five bounded streams')
                        short, = (j for j, c in enumerate(rows) if c.opaque)
                        pad = b'\0\0\x80\xbf'*2
                        uv_block = blocks[2]
                        require((short == 0 or uv_block[32*short+8:32*short+16] != pad)
                                and (short == node.C0-1 or uv_block[32*short+24:32*short+32] != pad),
                                'opaque UV alignment is ambiguous')
                        uv = b''.join(bmd.data[c.uv_offset:c.uv_offset+32] for c in rows if not c.opaque)
                        idx = b''.join(bmd.data[c.offset:c.offset+8] for c in rows if not c.opaque)
                        rgba = b''.join(b''.join(map(bytes, c.colors)) for c in rows if not c.opaque)
                        self.packets[i] = self.codec.decode(
                            positions, node.shared_verts, node.C0-1, blocks[1], uv, idx, rgba)
                        self.locked.add(i)
                        continue
                self.packets[i] = self.codec.decode(positions, node.shared_verts, node.C0, *blocks[1:])
            except ValueError as error:
                raise ValueError(f'node {i}: {error}') from error
        self.order = tuple(i for i in bmd.node_order() if i in self.packets)

    def serialize(self, changes, *, detach_dormant=False):
        """Return (bytes, old-to-new stream offsets); no filesystem writes.

        Expected inputs are already expressed in final runtime slots. For
        identity-safe topology edits use grouped_prefix.compile_prefixes first.
        This layer does not produce normals, new color attributes or bindings.
        Detachment retains the original physical block starts; find the edited
        packet's private starts in its new directory. EOF maps to new EOF.
        """
        require(changes.keys() <= self.packets.keys(), 'unknown edited packet')
        require(not changes.keys() & self.locked, 'opaque packet cannot be edited or remapped')
        targets = self.packets | changes
        replacements = {}
        for i, pkt in targets.items():
            if i in self.locked:
                for p in self.addresses[i]:
                    raw = self.blocks[p]
                    require(replacements.setdefault(p, raw) == raw,
                            f'node {i}: edit overlaps a locked opaque stream')
                continue
            node = self.bmd.submeshes[i]
            old = self.packets[i]
            require(pkt == old or (node.bone_id and node.node_type_bone & ~0xFFF == 0x1000),
                    f'node {i}: protected ID0 or nonordinary packet')
            require(pkt.rgba_tail == old.rgba_tail, f'node {i}: RGBA tail modified')
            if not pkt.commands:
                require(not pkt.positions and not pkt.prefix and not pkt.s3 and not pkt.rgba_tail,
                        f'node {i}: empty packet has nonempty logical fields')
                # Keep original physical spans as opaque; a dormant pointer
                # still fences adjacent tightly delimited streams.
                segments = tuple(self.blocks[p] for p in self.addresses[i])
            else:
                old_sizes = tuple(len(c.indices) for c in old.commands)
                sizes = tuple(len(c.indices) for c in pkt.commands)
                if pkt.s3 != old.s3 or sizes != old_sizes:
                    require(len(pkt.s3) == 4*sum(sizes), f'node {i}: edited S3 capacity differs')
                    try:
                        style, _ = s3_word_rows(old)
                    except ValueError:
                        require(self.codec.compact, f'node {i}: S3 association is ambiguous or undocumented')
                        authored, supported = s3_compact_corner_rows(old)
                        allowed = set(authored)
                        for ci in compact_s3_donors(old, authored, supported):
                            canonical = compact_corner_order(authored[ci])
                            for half in ((canonical[:3], (canonical[2], canonical[1], canonical[3]))
                                         if len(canonical) == 4 else (canonical,)):
                                allowed.update(half[k:]+half[:k] for k in range(3))
                        require(set(_s3_physical_rows(pkt)) <= allowed,
                                f'node {i}: compact S3 needs unchanged authored corner words')
                    else:
                        # Explicit all-zero output is legal in both known styles,
                        # but does not establish that style on a subsequent edit.
                        if any(pkt.s3):
                            require(s3_word_rows(pkt)[0] == style, f'node {i}: edited S3 layout differs')
                require((pkt.commands[0].rgba[3] ^ old.commands[0].rgba[3]) & 2 == 0
                        if len(pkt.commands[0].rgba) >= 4 else False,
                        f'node {i}: first RGBA texture-load bit changed')
                segments = self.codec.encode(pkt)
            for role, (p, encoded) in enumerate(zip(self.addresses[i], segments)):
                if role == 0 and not old.positions:
                    require(not pkt.positions, f'node {i}: prefix-only packet has no own-position interval')
                    continue
                require(encoded, f'node {i}: empty active stream would lose its physical boundary')
                if p in replacements:
                    require(encoded == replacements[p], f'node {i}: incompatible edits to aliased streams')
                replacements[p] = encoded

        detached = self._dormant_owner(targets, replacements) if detach_dormant else None
        if detached is None:
            result = bytearray(self.bmd.data[:PAYLOAD_BASE+self.table_end])
            relocation = {}
            for address, raw in self.blocks.items():
                relocation[address] = len(result)-PAYLOAD_BASE
                result.extend(replacements.get(address, raw))
        else:
            # The return map describes the original physical blocks, not a
            # logical alias. The edited node's new starts live in its directory.
            result = bytearray(self.bmd.data)
            relocation = {address: address for address in self.blocks}
            starts = []
            for address in self.addresses[detached]:
                starts.append(len(result)-PAYLOAD_BASE)
                result.extend(replacements[address])
            relocation[len(self.bmd.data)-PAYLOAD_BASE] = len(result)-PAYLOAD_BASE
        require(len(result)-PAYLOAD_BASE <= 0x7fffffff, 'payload exceeds signed offset range')
        struct.pack_into('<I', result, 0, len(result)-PAYLOAD_BASE)
        for i, addresses in enumerate(self.addresses):
            entry = PAYLOAD_BASE+ENTRY_SIZE*(i+1)
            if i in targets and i not in self.locked:
                pkt = targets[i]
                struct.pack_into('<3I', result, entry+0x2C, len(pkt.commands), pkt.c4, pkt.prefix)
            offsets = starts if i == detached else (relocation[p] for p in addresses)
            for (_, field), offset in zip(STREAMS, offsets):
                struct.pack_into('<I', result, entry+field, offset)

        encoded = bytes(result)
        # Check fixed intervals before reparsing: shifted contents might still
        # look like ordinary records, and a coincidental reparse is not proof.
        for i in sorted(self.locked):
            entry = PAYLOAD_BASE+ENTRY_SIZE*(i+1)
            require(encoded[entry:entry+ENTRY_SIZE] == self.bmd.data[entry:entry+ENTRY_SIZE],
                    f'node {i}: opaque packet directory or absolute stream offsets changed')
        reopened = GroupedDocument(BMDFile.from_bytes(self.bmd.filepath, encoded))
        require(reopened.locked == self.locked
                and reopened.order == tuple(i for i in self.order if targets[i].commands)
                and reopened.packets == {i: p for i, p in targets.items() if p.commands},
                'physical reparse differs from requested packets')
        self._check_protected(reopened)
        if detached is not None:
            self._check_detached_reads(reopened, detached)
        return encoded, relocation

    def _dormant_owner(self, targets, replacements):
        dormant = {p for i, addresses in enumerate(self.addresses) if i not in self.packets
                   for p in addresses}
        if not any(p in dormant and data != self.blocks[p] for p, data in replacements.items()):
            return None
        changed = [i for i, packet in targets.items() if packet != self.packets[i]]
        require(len(changed) == 1, 'dormant stream detachment needs one changed packet')
        owner, = changed
        addresses = self.addresses[owner]
        require(len(set(addresses)) == len(STREAMS) and all(self.blocks[p] for p in addresses)
                and all(replacements.get(p) for p in addresses),
                'dormant detachment needs five separate nonempty streams')
        for i, other in enumerate(self.addresses):
            if i != owner and not set(addresses).isdisjoint(other):
                require(other == addresses and i not in self.packets,
                        'partial or active alias of detached streams')
        end = len(self.bmd.data)-PAYLOAD_BASE
        require(not any(end in other for other in self.addresses), 'existing end anchor prevents detachment')
        return owner

    def _check_detached_reads(self, after, owner):
        def requested(doc, i):
            node = doc.bmd.submeshes[i]
            size = 12*node.C4
            start = PAYLOAD_BASE+node.sect2_off
            require(start+size <= len(doc.bmd.data), f'node {i}: incomplete physical S2 read')
            return doc.bmd.data[start:start+size]

        for i in self.packets:
            before, current = requested(self, i), requested(after, i)
            if i != owner:
                require(before == current, f'node {i}: detached neighbor S2 read changed')
                continue
            start, following = self.addresses[i][:2]
            encoded = after.blocks[after.addresses[i][0]]
            spill = len(current)-len(encoded)
            if spill:
                require(start+len(self.blocks[start]) == following and len(self.blocks[following]) >= spill,
                        'detached S2 spill has no proven adjacent S3 source')
            require(current == encoded+self.blocks[following][:spill], 'detached S2 spill bytes changed')

    def write_new(self, changes, destination, *, detach_dormant=False):
        """Preflight fully, then exclusively create and read back the output."""
        payload, offsets = self.serialize(changes, detach_dormant=detach_dormant)
        require(Path(self.bmd.filepath).read_bytes() == self.bmd.data,
                'source changed before writing')
        path = Path(destination)
        with path.open('xb') as handle:
            handle.write(payload)
        require(path.read_bytes() == payload, 'written file differs from preflight')
        return offsets

    def _check_protected(self, after):
        def pools(doc):
            return dict(doc.bmd.iter_position_pools())

        old_pools, new_pools = pools(self), pools(after)
        for i, p in self.packets.items():
            n = self.bmd.submeshes[i]
            if i in self.locked:
                require(all(self.blocks[a] == after.blocks[a] for a in self.addresses[i]),
                        f'node {i}: opaque physical span changed')
                require(old_pools[i] == new_pools[i], f'node {i}: opaque position pool changed')
                # Any preceding write overlapping the whole opaque prefix
                # must have exactly the same physical effect, even if a
                # different packet later overwrites it in this traversal.
                for producer in self.order[:self.order.index(i)+1]:
                    def writes(doc):
                        if producer not in doc.packets:
                            return ()
                        sm = doc.bmd.submeshes[producer]
                        start = sm.shared_verts
                        stop = start+3*sm.C4
                        if producer != i:
                            stop = min(stop, n.shared_verts)
                        if stop <= start:
                            return ()
                        at = doc.bmd.resource_offset(sm.sect2_off, 4*(stop-start))
                        return start, at, doc.bmd.data[at:at+4*(stop-start)]

                    require(writes(self) == writes(after),
                            f'node {i}: opaque prefix or S2 spill changed at producer {producer}')
                continue
            if n.bone_id and n.node_type_bone & ~0xFFF == 0x1000:
                continue
            new = after.bmd.submeshes[i]
            for off, size in ((0, 12*p.c4), (1, 4*len(p.commands))):
                a = PAYLOAD_BASE+self.addresses[i][off]
                b = PAYLOAD_BASE+after.addresses[i][off]
                require(self.bmd.data[a:a+size] == after.bmd.data[b:b+size],
                        f'node {i}: protected physical read changed (including S2 spill)')
            reads = {abs(v) for cmd in p.commands for v in cmd.indices}
            # Provenance is checked by the prefix planner. The physical layer
            # also checks accumulated static values for protected commands.
            require(all(old_pools[i][k][1] == new_pools[i][k][1] for k in reads),
                    f'node {i}: protected command sees changed positions')
