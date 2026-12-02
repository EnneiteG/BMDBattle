"""Closed J4 writer: only the verified original FED door and its two lock fans.

No Blender APIs, game assets, research tools or reference files are needed.
The pinned output hashes are fail-closed postconditions, not payload sources.
SPDX-License-Identifier: GPL-3.0-or-later
"""
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import struct
 
from .normals import normal_word as _normal_word
from .parser import ENTRY_SIZE, PAYLOAD_BASE

SOURCE_SHA = 'cd17d484de9bbd386e1ead419f7c1a47b25d8d361c44d32e5609e71bb5517e28'
OWNER, COMMAND = 8, 2
PREFIX = ((3, 0), (3, 1), (3, 2), (7, 0), (7, 1), (7, 2))
RING = (4, 0, 2, 6, 4)
FAN = tuple(zip(RING, RING[1:]))
FLAT, INWARD = (-34, 6, 11), (-34, 6, 12)
OUTPUT_SHA = {
    FLAT: '67f733caf4de50a23a929b623f42732bcb2d127c6db7a5fae6fd3faf139256cb',
    INWARD: 'bc5ec819b9bac0807c70eda038b88030f77880855a237f6442390ae251c82c23',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def signed_xyz(word):
    return tuple(((word >> shift) + 512) % 1024 - 512 for shift in (0, 10, 20))


def _area(a, b, c):
    return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])


class LockSource:
    def __init__(self, bmd):
        raw = bmd.data
        require(len(raw) == 8868 and sha256(raw).hexdigest() == SOURCE_SHA,
                'J4: exact original fed_door.bmd required')
        node = bmd.submeshes[OWNER]
        pool = dict(bmd.iter_position_pools())[OWNER]
        require((node.name, node.texture, node.C0, node.C4, node.shared_verts,
                 bmd.corner_encoding, bmd.position_count_mode) ==
                ('lock', 'fed_door.bmp', 5, 8, 6, 'i16_uv32', 'direct')
                and tuple(key for key, _ in pool[:6]) == PREFIX, 'J4: incompatible source layout')
        self.raw = raw
        self.pivot = bmd.get_bone_offset(OWNER)
        start = bmd.resource_offset(node.sect2_off, 96)
        self.window = raw[start:start+96]
        self.own = tuple(signed_xyz(v) for v in struct.unpack_from('<8I', self.window))
        self.commands = bmd.get_commands(node)
        cmd = self.commands[COMMAND]
        self.donors = tuple(pool[i][0][1] for i in cmd.indices)
        require(tuple(pool[i][0] for i in cmd.indices) == ((8, 4), (8, 0), (8, 6), (8, 2)),
                'J4: incompatible quad donors')
        self.uv_offset = bmd.resource_offset(node.data_off, node.C0*32)
        self.s3_offset = bmd.resource_offset(node.sect3_off, node.C0*4)
        color = bmd.resource_offset(node.post_off)
        self.records = []
        for i, command in enumerate(self.commands):
            uv, normal = self.uv_offset+32*i, self.s3_offset+4*i
            count = len(command.indices)*4
            self.records.append((raw[command.offset:command.offset+8], raw[uv:uv+32],
                                 raw[color:color+count], raw[normal:normal+4]))
            color += count
        self.corners = {local: (self.records[COMMAND][1][i*8:i*8+8], bytes(cmd.colors[i]))
                        for i, local in enumerate(self.donors)}

    def center_corner(self, xyz):
        a, b, c = (self.own[p] for p in self.donors[:3])
        det = _area(a, b, c)
        weights = (Fraction(_area(xyz, b, c), det), Fraction(_area(a, xyz, c), det),
                   Fraction(_area(a, b, xyz), det))
        require(min(weights) > 0 and sum(weights) == 1, 'J4: center outside reference triangle')
        cmd = self.commands[COMMAND]
        uv = tuple(sum(w*Fraction(value) for w, value in zip(weights, axis))
                   for axis in zip(*cmd.uvs[:3]))
        rgb = tuple(int(sum(w*value for w, value in zip(weights, channel)) + Fraction(1, 2))
                    for channel in list(zip(*cmd.colors[:3]))[:3])
        # The two admitted centers have the same XY. Verify the exact float32
        # rounding (including the opaque fourth byte) through the final hash.
        return struct.pack('<2f', *uv), bytes((*rgb, cmd.colors[0][3]))

    def build(self, xyz, fan):
        require(type(xyz) is tuple and all(type(q) is int for q in xyz) and xyz in OUTPUT_SHA
                and fan == FAN, 'J4: only the validated FED lock fan and centers are supported')
        center_word = sum((q & 1023) << (10*i) for i, q in enumerate(xyz))
        # 3D position words, D=9: original 0..7, new center, old 9..23,
        # three explicit copies of source word 0 (never active positions).
        positions = self.window[:32] + struct.pack('<I', center_word) + self.window[36:] + self.window[:4]*3
        records = [self.records[i] for i in (0, 1, 3, 4)]
        center_uv, center_rgba = self.center_corner(xyz)
        for a, b in fan:
            uv_a, rgba_a = self.corners[a]
            uv_b, rgba_b = self.corners[b]
            records.append((struct.pack('<4h', 6+a, 6+b, 14, 32767), uv_a+uv_b+center_uv*2,
                            rgba_a+rgba_b+center_rgba,
                            struct.pack('<I', _normal_word((self.own[a], self.own[b], xyz)))))
        indices, uv, rgba, s3 = (b''.join(stream) for stream in zip(*records))
        result = bytearray(self.raw)
        entry = PAYLOAD_BASE + ENTRY_SIZE*(OWNER+1)
        for offset, payload in ((0x38, positions), (0x68, indices), (0x40, uv),
                                (0x44, rgba), (0x3C, s3)):
            result.extend(b'\0' * (-len(result) % 4))
            struct.pack_into('<I', result, entry+offset, len(result)-PAYLOAD_BASE)
            result.extend(payload)
        struct.pack_into('<2I', result, entry+0x2C, len(records), 9)
        struct.pack_into('<I', result, 0, len(result)-PAYLOAD_BASE)
        require(len(result) == 9440 and sha256(result).hexdigest() == OUTPUT_SHA[xyz],
                'J4: reconstructed bytes differ from the validated encoding')
        return bytes(result)


@dataclass(frozen=True)
class LockExport:
    document: object
    payload: bytes
    center: tuple

    def serialize(self):
        return self.payload

    def report(self):
        return {'size': len(self.payload), 'byte_identical': False,
                'changed_bytes': len(self.payload)-len(self.document.source_bytes)
                                 + sum(a != b for a, b in zip(self.payload, self.document.source_bytes)),
                'source_sha256': self.document.source_sha256, 'output_sha256': sha256(self.payload).hexdigest(),
                'subdivision': 'FED lock J4', 'center_signed10': self.center}
