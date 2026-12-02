"""Build a one-packet PC model without reading an existing resource."""

from dataclasses import dataclass
from hashlib import sha256
import math
import struct

from .normals import normal_word
from .parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE
from .rebuild import (ORDINARY, STREAMS, Packet, _packet, packed_position,
                      packet_streams, triangle_record)
from .writer import packed_xyz


ROOT_NAME = b'pelvis'
MAX_POINTS = 3072 // 3
MAX_COMMANDS = 0x7fff  # The native loader also consumes counts as signed 16-bit.
# Stock opaque PC texture used by the AMP bonus. Reference its name only:
# the game supplies the image; the export needs no asset files.
DEFAULT_PC_TEXTURE = 'power_up_64k.bmp'
# Select the ordinary texture-load argument (bit 1 clear) and the observed
# static, opaque color lane. Authored color is RGB; this is not Blender alpha.
OPAQUE_COLOR_LANE = bytes((0x3c,))


@dataclass(frozen=True)
class AuthoredBMD:
    payload: bytes
    origin: object = None
    quantization: tuple = ()

    def serialize(self):
        return self.payload

    def report(self):
        source = self.origin
        previous = source.source_bytes if source else b''
        return dict(size=len(self.payload), byte_identical=self.payload == previous,
                    changed_bytes=sum(a != b for a, b in zip(previous, self.payload))
                    + abs(len(self.payload)-len(previous)),
                    source_sha256=source.source_sha256 if source else None,
                    output_sha256=sha256(self.payload).hexdigest())


def _texture_bytes(texture):
    try:
        name = texture.encode('ascii')
    except UnicodeEncodeError:
        raise ValueError('BMD texture filenames must use ASCII') from None
    if len(name) > 31 or any(not 32 <= c < 127 or c in b'/\\:' for c in name):
        raise ValueError('BMD texture binding must be a filename of at most 31 ASCII characters')
    return name


def _serialize(packet, texture):
    count = len(packet.window) // 3
    payload = bytearray(2 * ENTRY_SIZE)
    entry = ENTRY_SIZE
    struct.pack_into('<32sI', payload, entry, ROOT_NAME, ORDINARY)
    struct.pack_into('<3I', payload, entry+0x2c, len(packet.records), count, 0)
    struct.pack_into('<32s', payload, entry+0x48, _texture_bytes(texture))
    for (role, field), stream in zip(STREAMS, packet_streams(packet), strict=True):
        struct.pack_into('<I', payload, entry+field, len(payload))
        payload.extend(stream)
        if role == 'sect2_off':
            # PC direct files can reserve 4*C4 words. The reader distinguishes
            # this from triplet-group storage, while both native 3*C4 reads
            # stay entirely within this generated, neutral position window.
            payload.extend(bytes(4 * count))
    return struct.pack('<I', len(payload)) + payload


def _triangle(points, tri, ordinal):
    indices = tri.points
    if len(set(indices)) != 3 or any(not 0 <= i < len(points) for i in indices):
        raise ValueError(f'Triangle {ordinal}: invalid point reference')
    uv = tuple(struct.pack('<2f', *value) for value in tri.uvs)
    rgba = tuple(bytes(value) + OPAQUE_COLOR_LANE for value in tri.rgb)
    try:
        word = normal_word(tuple(points[i] for i in indices))
    except ValueError as exc:
        raise ValueError(f'Triangle {ordinal} collapses on the BMD position grid') from exc
    return triangle_record(indices, uv, rgba, word)


def build(points, triangles, texture, *, origin=None, quantization=()):
    texture = texture or DEFAULT_PC_TEXTURE
    if not 3 <= len(points) <= MAX_POINTS or not 1 <= len(triangles) <= MAX_COMMANDS:
        raise ValueError(f'Static BMD requires 3–{MAX_POINTS} vertices and 1–{MAX_COMMANDS} triangles')
    used = {i for tri in triangles for i in tri.points}
    if used != set(range(len(points))):
        raise ValueError('Static BMD requires a face for every vertex; remove loose geometry')
    packet = Packet(tuple(packed_position(xyz) for xyz in points) + (0,) * (2 * len(points)),
                    tuple(_triangle(points, tri, i+1) for i, tri in enumerate(triangles)))
    output = bytes(_serialize(packet, texture))
    decoded = BMDFile.from_bytes('authored.bmd', output)
    node, = decoded.submeshes
    if (decoded.position_count_mode != 'direct' or decoded.corner_encoding != 'i16_uv32'
            or node.texture != texture or _packet(decoded, node) != packet):
        raise ValueError('Generated BMD failed internal packet readback')
    return AuthoredBMD(output, origin, tuple(quantization))


def is_authored(bmd):
    """Re-edit only files whose entire envelope is reproducible by this writer.

    A root name, imported Blender attribute, or an opaque marker alone cannot
    authorize discarding original topology, hierarchy or unknown data.
    """
    if (len(bmd.submeshes) != 1 or bmd.position_count_mode != 'direct'
            or bmd.corner_encoding != 'i16_uv32'):
        return False
    node, = bmd.submeshes
    if (node.name != ROOT_NAME.decode() or node.node_type_bone != ORDINARY
            or node.child_count or node.shared_verts or not 3 <= node.C4 <= MAX_POINTS
            or not 1 <= node.C0 <= MAX_COMMANDS or bmd.stream_spans.get(node.sect2_off) != 16*node.C4):
        return False
    try:
        packet = _packet(bmd, node)
        vertices = packet.window[:node.C4]
        if any(v & 0xC0000000 for v in vertices) or any(packet.window[node.C4:]):
            return False
        points = tuple(map(packed_xyz, vertices))
        used = set()
        for record in packet.records:
            indices = record.indices[:3]
            if (record.indices[3] != 32767 or any(not 0 <= i < node.C4 for i in indices)
                    or record.rgba[3::4] != OPAQUE_COLOR_LANE * 3 or record.uv[24:] != record.uv[16:24]
                    or not all(map(math.isfinite, struct.unpack('<8f', record.uv)))
                    or record.s3 != normal_word(tuple(points[i] for i in indices))):
                return False
            used.update(indices)
        return used == set(range(node.C4)) and _serialize(packet, node.texture) == bmd.data
    except (ValueError, struct.error):
        return False
