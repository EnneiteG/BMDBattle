"""Recognize a representable scene, not the history of two disconnected islands."""
from fractions import Fraction
import struct

from ..bmd.command_inspection import CommandInspection
from ..bmd.grouped_codec import GroupedDocument, s3_word_rows, s3_compact_corner_rows
from ..bmd.parser import BMDFile
from ..bmd.rebuild import _packet, require
from ..bmd.writer import packed_xyz
from .vertex_delete import _edges, _f32, _keys
from .uv_values import game_uv


def translation_interval(origin, target):
    """Exact deltas that can round origin + d to this finite binary32."""
    bits, = struct.unpack('<I', _f32((abs(target),)))
    lo, hi = (struct.unpack('<f', struct.pack('<I', n))[0] for n in (abs(bits-1), bits+1))
    if target <= 0:
        lo, hi = (-lo, hi) if target == 0 else (-hi, -lo)
    a, x = Fraction(origin), Fraction(target)
    return ((Fraction(lo)+x)/2-a, (Fraction(hi)+x)/2-a, bits % 2 == 0)


class IsolatedCopy:
    def __init__(self, bmd):
        self.bmd = bmd
        self.donor = None

    def identify(self, mesh, expected, marks, candidates):
        # Fully-coded, intact source + one extra triangle. A whole-mesh copy,
        # a deleted original or an unrelated edit cannot use this exception.
        count = len(expected.vertices)
        doubled = {k for k, vs in candidates.items() if len(vs) == 2}
        require(len(doubled) == 3 and len(expected.faces) > 1 and len(candidates) == count
                and len(marks) == count+3 and all(marks)
                and len(mesh.polygons) == len(expected.faces)+1,
                'copied point provenance has no unique attached original')
        base = {}
        extra = {}
        for k, vs in candidates.items():
            unchanged = [v for v in vs if _f32(mesh.vertices[v].co) == _f32(expected.vertices[k])]
            require(len(unchanged) == 1, 'isolated copy requires one complete unchanged source')
            base[k], = unchanged
            if k in doubled:
                extra[k], = set(vs) - set(unchanged)
                weights = [{(g.group, g.weight) for g in mesh.vertices[v].groups} for v in vs]
                require(weights[0] == weights[1], 'isolated copy has different weights')
        delta = self.translation(mesh, base, extra)
        added = self.match_faces(mesh, expected, marks, base, extra)
        owner, ci, half = expected.face_sources[added]
        tokens = tuple(expected.vertex_sources[k] for k in expected.faces[added])
        self.check_readers(owner, ci, half, tokens)
        self.donor = (owner, ci, delta)
        return {k: base[k] for k in doubled}

    @staticmethod
    def translation(mesh, base, extra):
        require(all(abs(x-y) < 3 for k in extra
                    for x,y in zip(mesh.vertices[extra[k]].co, mesh.vertices[base[k]].co)),
                'isolated copy displacement exceeds the packed position range')
        deltas = {tuple(round((x-y)*511) for x,y in zip(mesh.vertices[v].co, mesh.vertices[base[k]].co))
                  for k,v in extra.items()}
        require(len(deltas) == 1 and (0, 0, 0) not in deltas, 'isolated copy is not one packed translation')
        # A world-axis gesture can acquire a tiny local-axis component.
        # All three corners must admit the SAME pre-rounding translation,
        # including ties to even; no positional tolerance or disk rounding.
        for axis in range(3):
            intervals = [translation_interval(mesh.vertices[base[k]].co[axis],mesh.vertices[extra[k]].co[axis])
                         for k in extra]
            left = max(a for a,_,_ in intervals)
            right = min(b for _,b,_ in intervals)
            require(left < right or (left == right and
                    all(even or a < left < b for a,b,even in intervals)),
                    'isolated copy is not one translation')
        return deltas.pop()

    @staticmethod
    def match_faces(mesh, expected, marks, base, extra):
        face_marks = mesh.attributes['bmd_source_face'].data
        keys = _keys(mesh, mesh.polygons, 'FACE', ('bmd_submesh','bmd_face','bmd_triangle'))
        uv = mesh.uv_layers['BMD_UV']
        color = mesh.color_attributes['BMD_Color'].data
        remaining = set(range(len(expected.faces)))
        added = None
        for poly, key in zip(mesh.polygons, keys):
            f = face_marks[poly.index].value-1
            require(0 <= f < len(expected.faces) and key == expected.face_sources[f]
                    and poly.material_index == expected.face_material_indices[f],
                    'isolated copy face keys or material changed')
            corners = tuple(marks[i]-1 for i in poly.vertices)
            source = expected.faces[f]
            require(len(corners) == 3 and any(source[j:]+source[:j] == corners for j in range(3)),
                    'isolated copy source orientation changed')
            for k, loop in zip(corners, poly.loop_indices):
                j = source.index(k)
                require(_f32(game_uv(uv, loop)) == _f32(expected.face_uvs[f][j])
                        and _f32(color[loop].color) == _f32(expected.face_colors[f][j]),
                        'isolated copy source corner attributes changed')
            if all(v == base[k] for v,k in zip(poly.vertices, corners)):
                require(f in remaining, 'isolated copy source face repeated')
                remaining.remove(f)
            else:
                require(added is None and set(corners) == extra.keys()
                        and all(v == extra[k] for v,k in zip(poly.vertices,corners)),
                        'isolated copy changes another face')
                added = f
        require(not remaining and added is not None, 'isolated copy source has missing faces')
        require(_edges(p.vertices[:] for p in mesh.polygons) == {frozenset(e.vertices) for e in mesh.edges},
                'isolated copy has loose edges')
        return added

    def check_readers(self, owner, ci, half, tokens):
        bmd = self.bmd
        node = bmd.submeshes[owner]
        cmd = bmd.get_commands(node)[ci]
        require(not half and len(cmd.indices) == 3
                and tokens == tuple((owner, s-node.shared_verts) for s in cmd.indices)
                and all(k >= 0 for _,k in tokens), 'isolated copy requires one own physical triangle')
        donor = next(r for r in CommandInspection(bmd).packet(owner) if r['command'] == ci)
        require(all(status == 'bounded' for _,_,status in donor['spans'].values()),
                'isolated copy source command is not physically bounded')
        fields = ('sect2_off', 'sect3_off', 'data_off', 'post_off', 'idx_off')
        anchors = {getattr(node, f) for f in fields}
        position_width = 4 if bmd.position_count_mode == 'triplet_groups' else 12
        require(len(anchors) == len(fields)
                and bmd.stream_spans.get(node.sect2_off, 0) >= position_width*node.position_count,
                'isolated copy source position stream is not physically bounded')
        slots = set(cmd.indices)
        # Include potential new writes, even in the tail of a triplet.
        # Direct reconstruction already checks changes to its full 3*C4 window.
        start = node.shared_verts+node.position_count
        end = (node.shared_verts+3*(node.C4+1) if bmd.position_count_mode == 'triplet_groups'
               else start+3)
        writes = slots.union(range(start,end))
        for j, other in enumerate(bmd.submeshes):
            if j != owner and other.C0:
                require(all(getattr(other, f) not in anchors for f in fields
                            if f != 'sect2_off' or other.position_count),
                        'isolated copy has a shared physical stream')
            for n, c in enumerate(bmd.get_commands(other)):
                require(not c.opaque, 'isolated copy has an unresolved physical reader')
                if j == owner and n == ci:
                    continue
                # Even a hidden command or a different traversal of the scratch
                # pool must not distinguish the histories. Other packets can
                # overwrite their own slots, but not slots in their prefix.
                if j == owner:
                    require(slots.isdisjoint(c.indices), 'isolated copy has another physical reader')
                else:
                    require(all(i >= other.shared_verts for i in writes.intersection(c.indices)),
                            'isolated copy has another physical reader')

    def verify(self, result):
        if self.donor is None:
            return result
        owner, ci, delta = self.donor
        before = self.bmd
        after = BMDFile.from_bytes(before.filepath, result.serialize())
        old_node, new_node = (b.submeshes[owner] for b in (before, after))
        require(result.packets == (owner,) and old_node.shared_verts == new_node.shared_verts
                and new_node.position_count == old_node.position_count+3,
                'isolated copy changes another packet or prefix')
        if before.position_count_mode == 'triplet_groups':
            a,b = (GroupedDocument(bmd).packets[owner] for bmd in (before,after))
            old, new = a.commands,b.commands
            positions, emitted = a.positions,b.positions
            require(a.rgba_tail == b.rgba_tail, 'isolated copy changes the RGBA tail')
            try:
                style, prior = s3_word_rows(a)
                new_style, words = s3_word_rows(b)
            except ValueError:
                require(before.corner_encoding == 'u8_uv8', 'isolated copy S3 layout is unresolved')
                prior,_ = s3_compact_corner_rows(a)
                words,_ = s3_compact_corner_rows(b)
                style = new_style = 'compact_corner'
            require(style == new_style and words == prior+(prior[ci],), 'isolated copy changes physical S3')
        else:
            a,b = (_packet(bmd,n) for bmd,n in ((before,old_node),(after,new_node)))
            old,new = a.records,b.records
            positions, emitted = a.window[:old_node.C4],b.window[:new_node.C4]
            require(new[-1].s3 == old[ci].s3, 'isolated copy changes physical S3')
        require(new[:-1] == old and emitted[:-3] == positions,
                'isolated copy changes existing commands or positions')
        donor, copy = old[ci], new[-1]
        require((donor.uv, donor.rgba, donor.indices[3:]) == (copy.uv, copy.rgba, copy.indices[3:]),
                'isolated copy changes physical corner data or UV padding')
        prefix = old_node.shared_verts
        appended = {prefix+len(positions)+i for i in range(3)}
        require({abs(s) for s in copy.indices[:3]} == appended, 'isolated copy has unexpected emitted indices')
        for u,v in zip(donor.indices[:3],copy.indices[:3]):
            p,q = positions[abs(u)-prefix], emitted[abs(v)-prefix]
            require((u < 0) == (v < 0) and p >> 30 == q >> 30
                    and tuple(y-x for x,y in zip(packed_xyz(p),packed_xyz(q))) == delta,
                    'isolated copy changes physical lane bindings, positions or packed high bits')
        return result
