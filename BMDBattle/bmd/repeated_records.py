"""Read-only evidence for repeated-identity command halves, not mesh faces."""
from dataclasses import dataclass, asdict
import json
from math import isfinite


HALVES = ((0, 1, 2), (2, 1, 3))


@dataclass(frozen=True)
class RepeatedRecord:
    packet: int
    packet_name: str
    command: int
    halves: tuple
    raw_indices: tuple
    points: tuple
    uv: tuple
    rgba: tuple
    texture: str
    index_offset: int
    uv_offset: int
    rgba_offset: int
    s3_offset: int | None
    index_hex: str
    uv_hex: str
    rgba_hex: str
    s3_hex: str | None
    unresolved_spans: tuple


def describe(bmd, packet, ordinal, command, points, halves):
    node = bmd.submeshes[packet]
    compact = bmd.corner_encoding == 'u8_uv8'
    index_width, uv_width = (4, 8) if compact else (8, 32)
    positions = (
        ('indices', node.idx_off, command.offset, index_width),
        ('UV', node.data_off, command.uv_offset, uv_width),
        ('RGBA', node.post_off, command.color_offset, 4*len(points)),
        ('S3', node.sect3_off, node.sect3_off+4*(1+ordinal), 4),
    )

    def bounded(stored, offset, width):
        span = bmd.stream_spans.get(stored, 0)
        return stored > 0 and 4+stored <= offset and offset+width <= 4+stored+span

    unresolved = tuple(role for role, stored, offset, width in positions
                       if not bounded(stored, offset, width))
    s3 = positions[-1][2] if 'S3' not in unresolved else None
    return RepeatedRecord(
        packet, node.name, ordinal, tuple(halves), command.raw_indices, points,
        tuple(tuple(v if isfinite(v) else None for v in row) for row in command.uvs),
        command.colors, node.texture, command.offset, command.uv_offset, command.color_offset, s3,
        bmd.data[command.offset:command.offset+index_width].hex(),
        bmd.data[command.uv_offset:command.uv_offset+uv_width].hex(),
        bmd.data[command.color_offset:command.color_offset+4*len(points)].hex(),
        bmd.data[s3:s3+4].hex() if s3 is not None else None, unresolved,
    )


def snapshot(records):
    return json.dumps({'version': 1, 'records': [asdict(record) for record in records]},
                      ensure_ascii=True, allow_nan=False, separators=(',', ':'))


def point_locks(records):
    return {point: (r.packet, r.command) for r in records for point in r.points}


def hidden_corners(records):
    return {(r.packet, r.command, slot) for r in records for half in r.halves for slot in HALVES[half]}


def locked_point_message(source, command):
    return (f'Repeated BMD command {command[0]}:{command[1]} uses source point '
            f'{source[0]}:{source[1]}; it cannot be moved or removed')
