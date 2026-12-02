"""Physical direct-packet adapter for the identity-based shared prefix writer."""

from struct import pack, pack_into

from .grouped_codec import Command, Corners, Packet, require
from .grouped_prefix import source_bindings
from .parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE
from .rebuild import DIRECT_LOCKED_TYPES, ORDINARY, STREAMS, _packet
from .writer import BMDDocument


class DirectPacket(Packet):
    @property
    def c4(self):
        return len(self.positions)


class DirectDocument:
    codec = Corners(compact=False)
    locked = frozenset()

    def __init__(self, bmd):
        require((bmd.position_count_mode, bmd.corner_encoding) == ('direct', 'i16_uv32'),
                'direct shared positions require converted index records')
        self.bmd = bmd
        self.packets, self.windows = {}, {}
        self.protected = set()
        end = PAYLOAD_BASE + ENTRY_SIZE*(len(bmd.submeshes)+1)
        for i, node in enumerate(bmd.submeshes):
            require(all(end <= PAYLOAD_BASE+getattr(node, role) <= len(bmd.data)
                        and getattr(node, role) % 4 == 0 for role, _ in STREAMS),
                    'direct shared positions require bounded stream starts')
            if not node.C0:
                require(not (node.C4 or node.shared_verts), 'unresolved dormant direct packet')
                continue
            if node.node_type_bone & ~0xfff != ORDINARY:
                require(node.node_type_bone & ~0xfff in DIRECT_LOCKED_TYPES,
                        "unresolved nonordinary direct reader")
                self.protected.add(i)
            raw = _packet(bmd, node)
            commands = tuple(Command(r.indices[:3] if r.indices[3] == self.codec.sentinel
                                     else r.indices, r.uv, r.rgba) for r in raw.records)
            packet = DirectPacket(raw.window[:node.C4], node.shared_verts, commands,
                                  b''.join(pack('<I', r.s3) for r in raw.records))
            self.codec.encode(packet)
            self.windows[i] = raw.window
            self.packets[i] = packet
        self.order = tuple(i for i in bmd.node_order() if i in self.packets)

    def serialize(self, changes, *, detach_dormant=False, command_s3_padding=False):
        before = self.bmd
        payload = bytearray(before.data)
        windows = dict(self.windows)
        require(not self.protected & changes.keys(),
                "protected direct packet bytes would change")
        for i, new in changes.items():
            node = before.submeshes[i]
            old = self.packets[i]
            require(node.bone_id and new.commands and new.c4 >= old.c4,
                    'direct shared cut cannot edit ID0 or shrink/remove packets')
            require(len(new.s3) == 4*len(new.commands), 'direct S3 is not one word per command')
            entry = PAYLOAD_BASE + ENTRY_SIZE*(i+1)
            pack_into('<3I', payload, entry+44, len(new.commands), new.c4, new.prefix)
            original_window = self.windows[i]
            # Logical writes and the unmapped scratch tail have different
            # identities. Keep the old tail relative to the logical interval;
            # new tail lanes repeat the final existing residual word.
            tail = original_window[old.c4:]
            growth = 2*(new.c4-old.c4)
            require(not growth or tail, 'direct shared cut lacks a residual donor')
            windows[i] = new.positions + tail + tail[-1:]*growth
            require(len(windows[i]) == 3*new.c4, 'direct scratch write length differs')
            _, s3, uv, idx, rgba = self.codec.encode(new)
            _, old_s3, old_uv, old_idx, old_rgba = self.codec.encode(old)
            s2 = pack(f'<{3*new.c4}I', *windows[i])
            old_s2 = pack(f'<{3*old.c4}I', *original_window)
            prior = (old_s2, old_idx, old_uv, old_rgba, old_s3)
            for (_, field), data, previous in zip(STREAMS, (s2, idx, uv, rgba, s3), prior, strict=True):
                if field == 60 and command_s3_padding:
                    data += bytes(len(rgba)-len(s3))
                    previous += bytes(len(old_rgba)-len(old_s3))
                if data == previous:
                    continue
                require(i != 0 or field != 56, 'first S2 anchors the direct node table')
                offset = len(payload)-PAYLOAD_BASE
                require(offset+len(data) <= 0x7fffffff and offset % 4 == 0,
                        'unrepresentable direct stream offset')
                pack_into('<I', payload, entry+field, offset)
                payload.extend(data)
        require(not any(PAYLOAD_BASE+getattr(n, role) == len(before.data)
                        for n in before.submeshes for role, _ in STREAMS),
                'end-of-file anchor would acquire appended bytes')
        pack_into('<I', payload, 0, len(payload)-PAYLOAD_BASE)
        rebuilt = BMDFile.from_bytes(before.filepath, payload)
        BMDDocument(rebuilt)
        observed = DirectDocument(rebuilt)
        require(observed.order == self.order and observed.packets == self.packets | changes
                and observed.windows == windows and rebuilt.parent_by_index == before.parent_by_index,
                'direct shared position reparse differs')
        source_bindings(observed)
        return bytes(payload), {}
