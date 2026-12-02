"""Preserve the two actual triangles of a rigid render quad with one flat half."""
from collections import defaultdict
from fractions import Fraction
import struct

from .normals import normal_word


def cross(pts):
    a, b, c = pts
    u, v = (tuple(x-y for x, y in zip(p, a)) for p in (b, c))
    return tuple(u[(k+1)%3]*v[(k+2)%3]-u[(k+2)%3]*v[(k+1)%3] for k in range(3))


def between(a, b, c):
    return (a != b and b != c and a != c and not any(cross((a,b,c)))
            and all(min(x,z) <= y <= max(x,z) for x,y,z in zip(a,b,c)))


def raw_flat(coords):
    pts = tuple(tuple(Fraction(v) for v in p) for p in coords)
    return any(between(pts[i-1], pts[i], pts[(i+1)%3]) for i in range(3))


def folded(edit, donor_data):
    """Return replacements only for exact, unambiguous donor pairs.

    donor_data returns own source IDs, geometry, signs/fourth bytes and a
    discriminated physical command word (None when not available).
    """
    polys = defaultdict(list)
    for i, tri in enumerate(edit.triangles):
        if tri.quad_id is not None:
            polys[tri.quad_id].append((i,tri))
    result = {}
    for rows in polys.values():
        if len(rows) != 2 or sum(tri.raw_flat for _,tri in rows) != 1:
            continue
        (flat_i, flat), (surf_i, surf) = sorted(rows, key=lambda row: not row[1].raw_flat)
        if (flat.donor is None or flat.donor != surf.donor or any(flat.explicit_corners)
                or any(surf.explicit_corners) or flat.manual or surf.manual):
            continue
        vs = set(flat.points) | set(surf.points)
        if len(vs) != 4 or not all(type(i) is int for i in vs):
            continue
        src = donor_data(*surf.donor)
        if src is None:
            continue
        source_ids, old, extras, word = src
        if len(set(source_ids)) != 4 or len(set(extras)) != 1 or word not in (0x80000, 0x7fc00):
            continue
        halves = ((0,1,2),(2,1,3))
        old_normals = [cross(tuple(old[k] for k in h)) for h in halves]
        if any(n[0] or n[2] for n in old_normals) or old_normals[0][1]*old_normals[1][1] <= 0:
            continue
        slots = halves[surf.donor[1]]
        keys = tuple(source_ids[k] for k in slots)
        anchors = tuple(edit.points[i][0] for i in surf.points)
        if not any(anchors == keys[k:]+keys[:k] for k in range(3)):
            continue
        coords = {i:edit.points[i][1] for i in vs}
        if any(coords[i] != old[source_ids.index(k)] for i,k in zip(surf.points, anchors)):
            continue
        if normal_word(tuple(coords[i] for i in surf.points)) != word:
            continue
        tip, = vs-set(surf.points)
        j = flat.points.index(tip)
        a,b = flat.points[(j+1)%3], flat.points[(j+2)%3]
        if edit.points[tip][0] is not None or not between(coords[a],coords[tip],coords[b]):
            continue
        d, = vs-set(flat.points)
        if not any(surf.points[k:]+surf.points[:k] == (b,a,d) for k in range(3)):
            continue
        samples = {}
        conflict = False
        for t in (flat,surf):
            for i,uv,rgb in zip(t.points,t.uvs,t.rgb):
                record = struct.pack('<2f',*uv), bytes(rgb) + bytes((extras[0],))
                if samples.setdefault(i,record) != record:
                    conflict = True
        if not conflict:
            lanes = (tip,a,b,d)
            result[flat_i] = lanes, tuple(samples[i] for i in lanes), word
            result[surf_i] = None
    return result
