"""Read-only physical command views, without introducing Blender faces."""
from collections import defaultdict
from math import isfinite


STREAMS = (('IDX', 'idx_off'), ('UV', 'data_off'), ('RGBA', 'post_off'), ('S3', 'sect3_off'))


class CommandInspection:
    def __init__(self, bmd):
        self.bmd = bmd
        self.pools = dict(bmd.iter_position_pools())
        self.roles = defaultdict(set)
        for node in bmd.submeshes:
            if node.C0:
                for role, field in STREAMS:
                    self.roles[getattr(node, field)].add(role)
            if node.C0 and node.C4:
                self.roles[node.sect2_off].add('S2')

    def span(self, role, stored, start, width, packet_width):
        bmd = self.bmd
        lower = 4 + stored
        upper = lower + bmd.stream_spans.get(stored, 0)
        if not stored or not lower <= start or start + width > len(bmd.data):
            return (None, '', 'outside resource')
        if self.roles[stored] - {role}:
            status = 'shared with ' + '/'.join(sorted(self.roles[stored] - {role}))
        elif lower + packet_width > upper:
            status = 'packet crosses next stream'
        else:
            status = 'bounded'
        return (start, bmd.data[start:start+width].hex(), status)

    def packet(self, packet):
        bmd = self.bmd
        node = bmd.submeshes[packet]
        commands = bmd.get_commands(node)
        if not commands:
            return
        iw, uw = (4, 8) if bmd.corner_encoding == 'u8_uv8' else (8, 32)
        uv_total = sum(16 if c.opaque else uw for c in commands)
        color_total = sum(8 if c.opaque else 4*len(c.colors) for c in commands)
        pool = self.pools[packet]
        for i, c in enumerate(commands):
            spans = {
                'IDX': self.span('IDX', node.idx_off, c.offset, iw, iw*node.C0),
                'UV': self.span('UV', node.data_off, c.uv_offset, 16 if c.opaque else uw, uv_total),
                'RGBA': self.span('RGBA', node.post_off, c.color_offset,
                                  8 if c.opaque else 4*len(c.colors), color_total),
                # Ordinal in the first C0 words, not an attribution to
                # this face or proof of a source shading normal.
                'S3': self.span('S3', node.sect3_off, 4+node.sect3_off+4*i, 4, 4*node.C0),
            }
            yield dict(command=i, raw_indices=c.raw_indices, opaque=c.opaque, spans=spans,
                       owners=tuple(pool[k][0] if k < len(pool) else None for k in c.indices),
                       uv=tuple(tuple(v if isfinite(v) else None for v in uv) for uv in c.uvs),
                       rgba=c.colors)
