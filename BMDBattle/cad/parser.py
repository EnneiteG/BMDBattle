#!/usr/bin/env python3
"""Inspect Jedi Power Battles CAD metadata and bounded raw/delta frames.

Static engine-derived decoding; no runtime capture or rotation-order conversion.
All offsets printed as integers are absolute file offsets unless named relative.

Independent game.exe/PDB evidence (RVAs, image base 0x140000000):
* loader_LoadJediCAD 0xBCDB0 returns resource + 4 (instruction 0xBCE9A).
* unpack_initcontext 0x1038D0 resolves payload+0 and +4 against that base;
  reads u16 payload+0x10 and +0x0C into context+0x34 and +0x36.
* anim_CreateObject 0x17910 resolves payload+8 into object+0x18.
* anim_GetSeqFrameRange 0x198D0 indexes 32-byte records; signed i16 +4/+6
  are start/end frame indices. anim_GetAnimFrame 0x17FF0 reads i16 +8,
  adds one, and decodes that many 8-byte vectors (root followed by parts).
* unpack_seekcontext 0x103930 seeks stream+(record.offset >> 2)*4.
* unpack_grabsvectors_raw 0x103460 reads LSB-first: flag1, x11, y11, z11,
  optional metadata16. Root x/z are sign-extended 11-bit, root y likewise
  then doubled; other components are unsigned 11-bit doubled. This tool
   retains that initial raw frame separately from integrated compressed frames.
* model_MakeNode 0xD9D90 copies BMD entry+0x20 to runtime node+0.
* render_RenderModel 0x1295E0 uses frame vector 0 for model translation.
* render_RenderNode 0x129960 (0x129A12..0x129AA8) skips rotation reads for
  node bits 0x2000/0x8000, otherwise reads frame+8+8*(node_word & 0xFFF).
  Subsequent runtime overrides exist; this is the CAD input mapping only.

Observed across 79 original res/animation CADs: 20-byte payload header,
32-byte sequence records, and 100-byte Motion records after the stream;
header u16 file+0x12 equals sum(end-start+1). Tail field semantics remain
partially identified through PDB types and consumers. Header part_count is NOT guaranteed to be a maximum.
The tuskenr sample has unaligned sequence offsets; initial-vector inspection
rejects those instead of silently inventing an interpretation.

Shared with the Blender pose importer; CLI: tools/analyze_cad.py.
Consumer: python -B tools/analyze_cad.py data/animation_samples/destroye.cad
          --bmd data/bmd_samples/destroye.bmd --initial-vectors --json
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import struct
import sys


ROOT = Path(__file__).resolve().parents[2]
HEADER = struct.Struct('<4I4H')
SEQUENCE = struct.Struct('<IhhhH5i')
HUFFMAN_DIR = ROOT / 'data/animation_samples'


class CADError(ValueError):
    """A requested CAD region is invalid or outside the supported layout."""


def _signed(value: int, width: int) -> int:
    sign = 1 << (width - 1)
    return ((value + sign) & ((1 << width) - 1)) - sign


class HuffmanTables:
    """Shared animation resources loaded by anim_GlobalInit (RVA 0x184F0).

    opt: 256 pairs of u32; val: u16 runs; tab: pairs of u16 tree edges.
    No executable loading or game execution is involved.
    """

    def __init__(self, opt: bytes, val: bytes, tab: bytes):
        if len(opt) != 2048 or len(val) % 2 or len(tab) % 4:
            raise CADError('invalid Huffman table sizes')
        self.opt = list(struct.iter_unpack('<II', opt))
        self.val = [row[0] for row in struct.iter_unpack('<H', val)]
        self.tab = list(struct.iter_unpack('<HH', tab))
        referenced = {edge for pair in self.tab for edge in pair if not edge & 0x8000}
        roots = set(range(len(self.tab))) - referenced
        self.root = roots.pop() if len(roots) == 1 else None
        self.sha256 = {name: hashlib.sha256(data).hexdigest()
                       for name, data in [('opt', opt), ('val', val), ('tab', tab)]}

    @classmethod
    def read(cls, directory: Path = HUFFMAN_DIR) -> HuffmanTables:
        return cls(*( (directory / f'huffman.{name}').read_bytes()
                     for name in ('opt', 'val', 'tab')))


class _Huffman:
    """Logical bit consumption of huffgetword 0x103310, without read-ahead."""

    def __init__(self, reader: _Bits, tables: HuffmanTables):
        self.reader, self.tables = reader, tables
        self.pending = []

    def word(self) -> int:
        if self.pending:
            return self.pending.pop(0)
        reader, tables = self.reader, self.tables
        # The engine peeks 8 bits through a 32-bit reservoir. Zero extension
        # here never authorizes consumption beyond the physical interval.
        remaining = (reader.end - reader.start) * 8 - reader.position
        if remaining < 8 and tables.root is not None:
            # The optimized entry can batch several complete symbols. Close to
            # the boundary, decode just one from the tree instead of requiring
            # all eight look-ahead bits (or inventing zero padding).
            return self.tree_word(tables.root)
        count = min(8, remaining)
        position = reader.position
        prefix = reader.read(count)
        reader.position = position
        first, second = tables.opt[prefix]
        if not first & 0x80000000:
            reader.read((7 - ((second >> 28) & 7)) or 8)
            offset, length = first & 0x7fff, (first >> 28) + 1
            if offset + length > len(tables.val):
                raise CADError('Huffman value run outside table')
            self.pending = tables.val[offset:offset + length]
            return self.pending.pop(0)
        reader.read(8)
        node = second & 0x7fff
        return self.tree_word(node)

    def tree_word(self, node: int) -> int:
        reader, tables = self.reader, self.tables
        for _ in range(len(tables.tab) + 1):
            if node >= len(tables.tab):
                raise CADError('Huffman tree edge outside table')
            node = tables.tab[node][reader.read(1)]
            if node & 0x8000:
                return node & 0x7fff
        raise CADError('cyclic Huffman tree')

    def vectors(self, count: int) -> list[dict]:
        vectors = []
        for index in range(count):
            x = self.word()
            metadata = 0
            if x == 0xfff:
                metadata, x = self.word(), self.word()
            raw = [x, self.word(), self.word()]
            values = ([_signed(v, 11) * (2 if axis == 1 else 1)
                       for axis, v in enumerate(raw)] if index == 0 else
                      [_signed(v * 2, 16) for v in raw])
            vectors.append({'vector_index': index, 'values': values,
                            'metadata_u16': metadata})
        return vectors


@dataclass(frozen=True)
class CADSequence:
    index: int
    record_offset: int
    stream_relative_offset: int
    start_frame: int
    end_frame: int
    part_count: int
    unknown_u16: int
    unknown_i32: tuple[int, ...]
    stream_offset: int
    stream_end: int


class CADFile:
    """Bounds-checked metadata inspection, retaining uninterpreted fields."""

    def __init__(self, data: bytes):
        if len(data) < HEADER.size:
            raise CADError('truncated CAD header')
        self.data = data
        (self.payload_size, stream, table, tail, self.part_count,
         self.frame_count, self.sequence_count, self.unknown_u16) = HEADER.unpack_from(data)
        if self.payload_size != len(data) - 4:
            raise CADError('payload size does not equal file size minus four')
        self.stream_offset, self.table_offset, self.tail_offset = stream + 4, table + 4, tail + 4
        table_end = self.table_offset + SEQUENCE.size * self.sequence_count
        if not (HEADER.size <= self.table_offset <= table_end <= self.stream_offset
                <= self.tail_offset <= len(data)):
            raise CADError('invalid section bounds or overlapping sequence table')
        records = [SEQUENCE.unpack_from(data, self.table_offset + i * SEQUENCE.size)
                   for i in range(self.sequence_count)]
        offsets = [self.stream_offset + row[0] for row in records]
        if any(not self.stream_offset <= offset < self.tail_offset for offset in offsets):
            raise CADError('sequence stream offset outside stream section')
        boundaries = sorted(set(offsets + [self.tail_offset]))
        ends = dict(zip(boundaries, boundaries[1:]))
        self.sequences = []
        for i, row in enumerate(records):
            relative, start, end, parts, unknown, *remaining = row
            if start < 0 or end < start or parts < 0:
                raise CADError(f'invalid frame range or part count in sequence {i}')
            self.sequences.append(CADSequence(
                i, self.table_offset + i * SEQUENCE.size, relative, start, end,
                parts, unknown, tuple(remaining), offsets[i], ends[offsets[i]]))

    @classmethod
    def read(cls, path: Path) -> CADFile:
        return cls(path.read_bytes())

    def initial_vectors(self, sequence_index: int) -> dict:
        """Decode only the first raw vector block according to 0x103460.

        This is a static inspection of encoded values, not a posed mesh. A
        sequence beginning after frame zero would require the delta decoder.
        """
        if not 0 <= sequence_index < len(self.sequences):
            raise CADError('sequence index out of range')
        sequence = self.sequences[sequence_index]
        if sequence.stream_relative_offset % 4 or sequence.start_frame != 0:
            raise CADError('initial vectors require an aligned offset and start frame zero')
        reader = _Bits(self.data, sequence.stream_offset, sequence.stream_end)
        vectors = []
        for index in range(sequence.part_count + 1):
            has_metadata = reader.read(1)
            raw = [reader.read(11) for _ in range(3)]
            metadata = reader.read(16) if has_metadata else 0
            if index == 0:
                values = [(value - 2048 if value & 1024 else value)
                          * (2 if axis == 1 else 1) for axis, value in enumerate(raw)]
            else:
                values = [value * 2 for value in raw]
            vectors.append({'vector_index': index, 'raw_u11': raw, 'values': values,
                            'has_metadata': bool(has_metadata), 'metadata_u16': metadata})
        return {'sequence': sequence_index, 'bits_consumed': reader.position,
                'vectors': vectors,
                'scope': 'Initial raw frame only; values are game integers, not degrees or a posed mesh.'}

    def decode_sequence(self, sequence_index: int, tables: HuffmanTables | None = None) -> dict:
        """Decode raw block 0, velocity block 1, then acceleration blocks.

        Returns only complete frames and structured failures. Physical spans
        are conservatively inferred from the next distinct sequence offset.
        Frame indices identify encoded blocks, not runtime display timestamps.
        Nonzero starts need an external initial state and are unsupported.
        """
        if not 0 <= sequence_index < len(self.sequences):
            raise CADError('sequence index out of range')
        sequence = self.sequences[sequence_index]
        reader = _Bits(self.data, sequence.stream_offset, sequence.stream_end)
        frames, errors = [], []
        expected = sequence.end_frame - sequence.start_frame + 1
        huffman = None
        try:
            initial = self.initial_vectors(sequence_index)
            reader.position = initial['bits_consumed']
            state = [{'vector_index': v['vector_index'], 'values': v['values'][:],
                      'metadata_u16': v['metadata_u16']} for v in initial['vectors']]
            velocity = [[0, 0, 0] for _ in state]
            frames.append({'frame_index': 0, 'encoding': 'raw',
                           'bits_consumed': reader.position, 'vectors': state})
            if expected > 1:
                tables = tables or HuffmanTables.read()
                huffman = _Huffman(reader, tables)
            for frame_index in range(1, expected):
                deltas = huffman.vectors(len(state))
                next_state = []
                for index, (previous, delta) in enumerate(zip(state, deltas)):
                    if frame_index == 1:
                        velocity[index] = delta['values'][:]
                    else:
                        velocity[index] = [_signed(v + a, 12)
                                           for v, a in zip(velocity[index], delta['values'])]
                    values = [_signed(p + v, 13 if index == 0 and axis == 1 else 12)
                              for axis, (p, v) in enumerate(zip(previous['values'], velocity[index]))]
                    next_state.append({'vector_index': index, 'values': values,
                                       'metadata_u16': previous['metadata_u16'] ^ delta['metadata_u16']})
                state = next_state
                frames.append({'frame_index': frame_index,
                               'encoding': 'velocity' if frame_index == 1 else 'acceleration',
                               'bits_consumed': reader.position, 'vectors': state})
        except (CADError, OSError) as exc:
            errors.append({'frame_index': len(frames), 'bit_position': reader.position,
                           'message': str(exc)})
        available = (sequence.stream_end - sequence.stream_offset) * 8
        return {'sequence': sequence_index, 'frames': frames,
                'bits_consumed': reader.position, 'errors': errors,
                'coverage': {'complete': len(frames) == expected, 'frames_expected': expected,
                             'frames_decoded': len(frames), 'available_bits': available,
                             'remaining_bits': available - reader.position,
                             'pending_huffman_words': len(huffman.pending) if huffman else 0,
                             'stream_offset': sequence.stream_offset, 'stream_end': sequence.stream_end},
                'huffman_sha256': tables.sha256 if tables else None,
                 'scope': 'Static encoded blocks with engine integer integration; no runtime capture, interpolation or posed mesh.'}

    def motion_records(self) -> list[dict]:
        """Read the PDB's 100-byte Motion structures (including name[32]).

        anim_CreateObject 0x17979 resolves paMotions from payload+8.
        anim_AddNextAnimSeq 0x1776E / 0x177FA selects the 32-byte template
        by globalID at +6, not the Motion record's index or its Seq at +4.
        Flag 0x20 selects another object's animation context; not resolved here.
        """
        if len(self.data) - self.tail_offset != self.sequence_count * 100:
            raise CADError('Motion table is not exactly 100 bytes per sequence')
        result = []
        for index in range(self.sequence_count):
            offset = self.tail_offset + index * 100
            raw = self.data[offset:offset + 100]
            flags, seq, global_id = struct.unpack_from('<IHH', raw)
            external = bool(flags & 0x20)
            row = dict(index=index, offset=offset, motion_flags=flags, seq=seq, global_id=global_id,
                       sequence_index=global_id if not external and global_id < self.sequence_count else None,
                       external_context=external, name=raw[68:100].split(b'\0', 1)[0].decode('ascii', errors='replace'),
                       raw_hex=raw.hex())
            for name, position in [('twin', 8), ('twout', 9), ('cutin', 10), ('cutout', 11),
                                   ('disp', 12), ('lock', 13), ('damage', 24), ('delay', 25),
                                   ('hit_react', 26), ('combo', 27)]:
                row[name] = raw[position]
            for name, position in [('frzin', 14), ('frzout', 15)]:
                row[name] = struct.unpack_from('<b', raw, position)[0]
            for name, position in [('vel', 16), ('reface', 18), ('speed', 50), ('speed_acc', 52),
                                   ('charge', 54), ('charge_acc', 56), ('recoil', 58), ('recoil_acc', 60)]:
                row[name] = struct.unpack_from('<h', raw, position)[0]
            row['attack_flags'] = struct.unpack_from('<I', raw, 20)[0]
            row['sounds'] = [raw[start:start + 8].split(b'\0', 1)[0].decode('ascii', errors='replace')
                             for start in (28, 36)]
            row['function_index'] = struct.unpack_from('<i', raw, 64)[0]
            result.append(row)
        return result

    def report(self) -> dict:
        frame_sum = sum(s.end_frame - s.start_frame + 1 for s in self.sequences)
        try:
            motions, motion_error = self.motion_records(), None
        except CADError as error:
            motions, motion_error = [], str(error)
        return {
            'size': len(self.data), 'sha256': hashlib.sha256(self.data).hexdigest(),
            'payload_base': 4, 'payload_size': self.payload_size,
            'sequence_table_offset': self.table_offset, 'sequence_stride': SEQUENCE.size,
            'stream_offset': self.stream_offset, 'tail_offset': self.tail_offset,
            'header_part_count': self.part_count, 'header_frame_count': self.frame_count,
            'sequence_count': self.sequence_count, 'header_unknown_u16': self.unknown_u16,
            'part_count_histogram': dict(sorted(Counter(s.part_count for s in self.sequences).items())),
            'observations': {
                'table_abuts_stream': self.table_offset + SEQUENCE.size * self.sequence_count == self.stream_offset,
                'tail_is_100_bytes_per_sequence': len(self.data) - self.tail_offset == 100 * self.sequence_count,
                'inclusive_frame_sum': frame_sum,
                'header_frame_count_matches_sum': self.frame_count == frame_sum,
                'unaligned_sequences': [s.index for s in self.sequences if s.stream_relative_offset % 4],
                'raw_initial_span_too_short': [
                    {'sequence': s.index, 'stream_offset': s.stream_offset,
                     'span_bytes': s.stream_end - s.stream_offset,
                     'minimum_raw_bytes': ((s.part_count + 1) * 34 + 7) // 8}
                    for s in self.sequences
                    if (s.stream_end - s.stream_offset) * 8 < (s.part_count + 1) * 34],
            },
            'sequences': [asdict(s) for s in self.sequences],
            'motions': motions, 'motion_error': motion_error,
            'limitations': [
                'Header part count is not necessarily a maximum or BMD node count.',
                'Sequence stream ends are physical spans to the next distinct offset, including possible padding.',
                'Some dummy sequences cannot hold the expected initial raw block within that span; unresolved, not repaired.',
                'Motion fields follow PDB names; raw bytes retained. Motion globalID selects the sequence, not its row index. Gameplay use remains unvalidated.',
                'Static raw/delta decoding is available separately; no runtime playback, interpolation, rotation order, or world-space conversion.',
            ],
        }


class _Bits:
    def __init__(self, data: bytes, start: int, end: int):
        self.data, self.start, self.end, self.position = data, start, end, 0

    def read(self, count: int) -> int:
        if self.position + count > (self.end - self.start) * 8:
            raise CADError('vector block exceeds sequence physical span')
        byte, bit = divmod(self.position, 8)
        size = (bit + count + 7) // 8
        value = int.from_bytes(self.data[self.start + byte:self.start + byte + size], 'little')
        self.position += count
        return (value >> bit) & ((1 << count) - 1)


def bmd_mapping(cad: CADFile, path: Path) -> dict:
    """Report the renderer's CAD input indices, including absent/special nodes."""
    from ..bmd.parser import BMDFile

    bmd = BMDFile(str(path))
    nodes = []
    for index, node in enumerate(bmd.submeshes):
        word = node.node_type_bone
        skipped = bool(word & 0xA000)
        bone_id = word & 0xFFF
        nodes.append({
            'entry_index': index, 'name': node.name, 'node_word': word,
            'bone_id': bone_id, 'cad_vector_index': None if skipped else bone_id + 1,
            'rotation_read_skipped_by_node_bits': skipped,
            'sequences_with_vector': [] if skipped else
                [s.index for s in cad.sequences if bone_id < s.part_count],
            'sequences_without_vector': [] if skipped else
                [s.index for s in cad.sequences if bone_id >= s.part_count],
        })
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'evidence': 'model_MakeNode 0xD9DA5; render_RenderNode 0x129A12..0x129AA8',
            'root_vector_index': 0, 'nodes': nodes,
            'limitation': 'CAD input selection only; runtime rotation overrides and missing-part fallback are not implemented.'}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('cad', type=Path, nargs='+')
    parser.add_argument('--json', action='store_true', help='Print complete machine-readable reports')
    parser.add_argument('--details', action='store_true', help='Print each sequence record')
    parser.add_argument('--initial-vectors', action='store_true', help='Inspect the initial raw frame only')
    parser.add_argument('--decode-sequence', action='store_true', help='Decode bounded raw and delta blocks')
    parser.add_argument('--decode-all', action='store_true', help='Report bounded frame coverage for every sequence (without vector dumps)')
    parser.add_argument('--huffman-dir', type=Path, default=HUFFMAN_DIR, help='Directory containing shared huffman.opt/.val/.tab')
    parser.add_argument('--sequence', type=int, default=0, help='Sequence for --initial-vectors / --decode-sequence (default 0)')
    parser.add_argument('--bmd', type=Path, help='Compare a BMD with one CAD using the evidenced node-id mapping')
    args = parser.parse_args()
    if args.bmd and len(args.cad) != 1:
        parser.error('--bmd requires exactly one CAD')
    reports, failed = [], False
    for path in args.cad:
        try:
            cad = CADFile.read(path)
            report = {'path': str(path), **cad.report()}
            if args.initial_vectors:
                report['initial_frame'] = cad.initial_vectors(args.sequence)
            if args.decode_sequence:
                report['decoded_sequence'] = cad.decode_sequence(args.sequence, HuffmanTables.read(args.huffman_dir))
                failed |= bool(report['decoded_sequence']['errors'])
            if args.decode_all:
                tables = HuffmanTables.read(args.huffman_dir)
                coverage = []
                for sequence in cad.sequences:
                    decoded = cad.decode_sequence(sequence.index, tables)
                    coverage.append({key: value for key, value in decoded.items() if key != 'frames'})
                    failed |= bool(decoded['errors'])
                report['decoded_coverage'] = coverage
            if args.bmd:
                report['bmd_mapping'] = bmd_mapping(cad, args.bmd)
            reports.append(report)
        except (OSError, CADError) as exc:
            failed = True
            reports.append({'path': str(path), 'error': str(exc)})
    if args.json:
        print(json.dumps(reports, indent=2))
    else:
        for report in reports:
            if 'error' in report:
                print(f"{report['path']}: ERROR {report['error']}")
                continue
            print(f"{report['path']}: {report['size']} bytes; {report['sequence_count']} sequences; "
                  f"parts {report['part_count_histogram']}")
            print(f"  table=0x{report['sequence_table_offset']:X} stream=0x{report['stream_offset']:X} "
                  f"tail=0x{report['tail_offset']:X}; {report['observations']}")
            if args.details:
                for sequence in report['sequences']:
                    print(f'  {sequence}')
            for key in ('initial_frame', 'decoded_sequence', 'decoded_coverage', 'bmd_mapping'):
                if key in report:
                    print(json.dumps({key: report[key]}, indent=2))
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
