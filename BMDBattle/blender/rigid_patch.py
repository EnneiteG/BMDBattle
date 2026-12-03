"""Rebuild a whole, rigid surface patch from the author's mesh.

The source is a template for packet lanes the mesh cannot express. The visible
surface, weights and UVs come from the scene. Require a common oriented rim,
complete native commands and a unique material draw packet on the same limb.
"""
from collections import Counter, defaultdict
from dataclasses import replace
import struct

from ..bmd.authored_static import MAX_COMMANDS, _triangle
from ..bmd.geometry import build_mesh_data
from ..bmd.parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE
from ..bmd.rebuild import (DIRECT_LOCKED_TYPES, HALVES, ORDINARY, STREAMS, Packet, Reconstruction,
                            Triangle, _packet, packed_position, packet_streams, triangle_record)
from ..bmd.normals import normal_word
from ..bmd.topology import analyze_topology, _bounds_overlap, _face_bounds, _triangle_area2, _triangle_relation
from ..bmd.writer import packed_xyz
from ..cad.pose import rest_transforms
from .articulation import bone_name
from .uv_values import game_uv
from .authored_articulated import _grid, _rig


def need(condition, reason):
    if not condition:
        raise ValueError("Rigid surface reconstruction: " + reason)


def cycle(values):
    return min(values[i:] + values[:i] for i in range(len(values)))


def boundary(faces, *, manifold=False):
    edges = Counter((a, b) for face in faces for a, b in zip(face, face[1:] + face[:1]))
    need(all(n == 1 for n in edges.values()), "overlapping or inconsistently wound patch")
    vertices = {v for face in faces for v in face}
    undirected = {tuple(sorted(e)) for e in edges}
    euler = len(vertices)-len(undirected)+len(faces)
    if manifold:
        indices = {v: i for i, v in enumerate(sorted(vertices))}
        indexed = [tuple(indices[v] for v in face) for face in faces]
        # A momentary projection is unnecessary for incidence and vertex links.
        from ..bmd.topology import _non_manifold_vertices
        need(not _non_manifold_vertices(indexed, list(range(len(indexed)))), "nonmanifold patch vertex")
    else:
        need(euler == 1, "surface is not a disk")
    links = defaultdict(set)
    for a,b in undirected:
        links[a].add(b)
        links[b].add(a)
    reached = set()
    todo = [next(iter(vertices))]
    while todo:
        v = todo.pop()
        if v not in reached:
            reached.add(v)
            todo.extend(links[v]-reached)
    need(reached == vertices, "disconnected patch")
    rim = {e for e in edges if e[::-1] not in edges}
    if manifold and not rim:
        return rim
    need(len(rim) >= 3 and len({a for a, _ in rim}) == len(rim), "ambiguous patch rim")
    following = dict(rim)
    current = start = next(iter(following))
    for i in range(len(rim)):
        need(current in following and (not i or current != start), "disconnected patch rim")
        current = following[current]
    need(current == start, "open patch rim")
    return rim


def verify_local_surface(positions, new_points, authored, *, authored_positions=None):
    """Reject quantization artifacts and intersecting faces of one component."""
    ordered = sorted(positions)
    indices = {p: i for i, p in enumerate(ordered)}
    points = [positions[p] for p in ordered]
    changed = [tuple(indices[p] for p in face) for face in new_points]
    report = analyze_topology(points, changed, check_intersections=False)
    need(not (report.invalid_faces or report.degenerate_faces or report.duplicate_faces),
         "new surface collapses or duplicates faces on the BMD grid")
    owner = new_points[0][0][0]
    authored_faces = [tuple(p for p, _, _ in corners) for _, corners in authored]
    changed_keys = set(new_points)
    retained = [tuple(indices[p] for p in face) for face in authored_faces
                if face not in changed_keys and all(p[0] == owner for p in face)]
    components = {}
    source_points = None
    if authored_positions is not None:
        # A casing and a rod can occupy the same space without sharing point
        # identities. Preserve their authored overlap only across components.
        neighbours = defaultdict(set)
        for face in changed + retained:
            for corner in face:
                neighbours[corner].update(face)
        for corner in neighbours:
            pending = [corner]
            while pending:
                point = pending.pop()
                if point not in components:
                    components[point] = corner
                    pending.extend(neighbours[point])
        source_points = [authored_positions[p] for p in ordered]
    candidates = [(face, _face_bounds(points, face)) for face in changed + retained]
    for i, (face, bounds) in enumerate(candidates[:len(changed)]):
        for j, (other, other_bounds) in enumerate(candidates[i+1:], i+1):
            if _bounds_overlap(bounds, other_bounds):
                crosses, touches = _triangle_relation(points, face, other)
                if (crosses or touches) and source_points is not None and j >= len(changed):
                    if components[face[0]] != components[other[0]]:
                        if all(_triangle_area2(source_points, f) > 0 for f in (face, other)):
                            existing = _triangle_relation(source_points, face, other)
                            if existing == (crosses, touches):
                                continue
                need(not crosses and (not touches or set(face).intersection(other)),
                     "new surface intersects itself or retained rigid geometry on the BMD grid")


def disk_surface(bmd, expected):
    colors = expected.face_colors
    return [(expected.material_textures[expected.face_material_indices[i]],
             cycle(tuple((expected.vertex_sources[v], uv, tuple(round(x*255) for x in c[:3]))
                         for v, uv, c in zip(face, expected.face_uvs[i], colors[i], strict=True))))
            for i, face in enumerate(expected.faces)]


def read_scene(obj, bmd, expected, groups, attribute_loop_request, *, movable=False,
               authored_positions=None):
    mesh = obj.data
    rest = rest_transforms(bmd)
    pivots = {i: _grid(pos)[0] for i, (_, pos) in rest.items()}
    tokens = []
    positions = {}
    moved = set()
    bones = {g.index: i for i, node in enumerate(bmd.submeshes)
             if (g := obj.vertex_groups.get(bone_name(i, node))) is not None}
    original = mesh.attributes.get("bmd_source_point")
    need(original and original.domain == "POINT", "missing imported point correspondence")
    for v in mesh.vertices:
        weights = [(bones[g.group], g.weight) for g in v.groups if g.group in bones and g.weight > 0]
        need(len(weights) == 1 and weights[0][1] == 1, "each point needs its exact rigid bone weight")
        owner = weights[0][0]
        need(owner in groups, "unknown owner")
        mark = original.data[v.index].value
        xyz, _ = _grid(v.co)
        if mark:
            need(1 <= mark <= len(expected.vertices), "invalid imported point ordinal")
            token = expected.vertex_sources[mark-1]
            need(token[0] == owner, "retained point changed its owner")
            if xyz != _grid(expected.vertices[mark-1])[0]:
                need(movable, "retained point changed its position")
                moved.add(token)
        else:
            token = (owner, -1-v.index)
        need(token not in positions, "duplicate imported point ordinal")
        tokens.append(token)
        positions[token] = tuple(a-b for a, b in zip(xyz, pivots[owner], strict=True))
        if authored_positions is not None:
            scaled = tuple(a*511-b for a,b in zip(v.co,pivots[owner],strict=True))
            # Blender stores float32, so a native grid point can differ
            # slightly from the exact integer when converted back.
            authored_positions[token] = tuple(
                grid if abs(value-grid) <= 0.00005 else value
                for value, grid in zip(scaled, positions[token], strict=True))
    uv = mesh.uv_layers.get("BMD_UV")
    colors = mesh.color_attributes.get("BMD_Color")
    need(uv and colors and colors.domain == "CORNER", "missing UV or color layer")
    mesh.calc_loop_triangles()
    surface = []
    for tri in mesh.loop_triangles:
        need(tri.material_index < len(mesh.materials), "unbound material")
        material = mesh.materials[tri.material_index]
        need(material and isinstance(material.get("bmd_texture_name"), str), "unbound texture")
        request = {}
        for loop in tri.loops:
            attribute_loop_request(request, loop, game_uv(uv, loop), tuple(colors.data[loop].color))
        surface.append((material["bmd_texture_name"], cycle(tuple(
            (tokens[v], request[loop]["uv"], request[loop]["rgb"])
            for v, loop in zip(tri.vertices, tri.loops, strict=True)))))
    return positions, surface, moved


def descendant(bmd, child, ancestor):
    while child in bmd.parent_by_index:
        child = bmd.parent_by_index[child]
        if child == ancestor:
            return True
    return False


def encode(bmd, document, positions, removed, added, producer, target, flags, tag, *,
           moved=frozenset(), survivors=None):
    pools = dict(bmd.iter_position_pools())
    old_tokens = {key for pool in pools.values() for key, _ in pool}
    deleted = old_tokens - positions.keys()
    born = sorted(positions.keys() - old_tokens)
    result = bytearray(bmd.data)
    expected_packets = {}
    previous = []
    touched = []
    by_token = {}
    for owner in bmd.node_order():
        if owner not in pools:
            continue
        n = bmd.submeshes[owner]
        packet = _packet(bmd, n)
        old_pool = [key for key, _ in pools[owner]]
        inherited = set(old_pool[:n.shared_verts]) - deleted
        if owner == target and target != producer:
            inherited.update(point for _, corners in added for point, _, _ in corners)
        # Keep new points and their rim alive across the subtree until drawn.
        if producer < owner < target:
            inherited.update(point for _, corners in added for point, _, _ in corners)
        need(inherited <= by_token.keys(), "required positions unavailable before draw")
        prefix = max((by_token[t]+1 for t in inherited), default=0)
        kept = [t for t in old_pool[n.shared_verts:] if t not in deleted]
        own = kept + [t for t in born if t[0] == owner]
        count = len(own)
        need(prefix+3*count <= 3072, "native position scratch space exceeded")
        previous = previous[:prefix] + own
        by_token = {t: j for j, t in enumerate(previous)}
        records = []
        for ci, record in enumerate(packet.records):
            if (owner, ci) in removed:
                if survivors is None or (owner, ci) not in survivors:
                    continue
                half = HALVES[survivors[owner, ci]]
                indices = tuple(record.indices[lane] for lane in half)
                uv = tuple(record.uv[8*lane:8*(lane+1)] for lane in half)
                rgba = tuple(record.rgba[4*lane:4*(lane+1)] for lane in half)
                xyz = tuple(positions[old_pool[abs(slot)]] for slot in indices)
                record = triangle_record(indices, uv, rgba,
                                         normal_word(xyz) | (record.s3 & 0xC0000000))
            indices = []
            for old in record.indices:
                if old == 32767:
                    indices.append(old)
                    continue
                key = old_pool[abs(old)]
                need(key in by_token, "a carried command still needs a deleted position")
                index = by_token[key]
                need(old >= 0 or index, "negative index would lose its sign")
                indices.append(-index if old < 0 else index)
            records.append(replace(record, indices=tuple(indices)))
        if owner == target:
            for _, corners in added:
                points, uvs, rgbs = zip(*corners)
                row = _triangle([positions[t] for t in points], Triangle((0,1,2), uvs, rgbs), len(records)+1)
                records.append(replace(row, indices=tuple(by_token[t] for t in points)+(32767,),
                                       rgba=b"".join(bytes((*rgb, flags)) for rgb in rgbs)))
        need(0 < len(records) <= MAX_COMMANDS, "empty or overfull geometry packet")
        if own == old_pool[n.shared_verts:] and moved.isdisjoint(own):
            window = packet.window
        else:
            # Newly reserved surplus words are never command references. Preserve
            # the overlapping native scratch words, rather than recoding their tags.
            words = [packet.window[t[1]] if t in old_tokens and t not in moved
                     else packed_position(positions[t], tag) for t in own]
            window = tuple(words + [packet.window[j % len(packet.window)] for j in range(count, 3*count)])
        after = Packet(window, tuple(records))
        expected_packets[owner] = after
        if after == packet and prefix == n.shared_verts:
            continue
        touched.append(owner)
        entry = PAYLOAD_BASE + (owner+1)*ENTRY_SIZE
        struct.pack_into("<3I", result, entry+0x2c, len(records), count, prefix)
        for (role, field), old, new in zip(STREAMS, packet_streams(packet), packet_streams(after), strict=True):
            if old == new:
                continue
            need(not (owner == 0 and role == "sect2_off"), "first position pointer anchors node table")
            result.extend(bytes(-len(result) % 4))
            struct.pack_into("<I", result, entry+field, len(result)-PAYLOAD_BASE)
            result.extend(new)
    struct.pack_into("<I", result, 0, len(result)-PAYLOAD_BASE)
    check = BMDFile.from_bytes(bmd.filepath, result)
    need((check.position_count_mode, check.corner_encoding) == ("direct", "i16_uv32"), "layout changed")
    need(all(_packet(check, check.submeshes[i]) == packet for i, packet in expected_packets.items()),
         "packet readback differs")
    return Reconstruction(document, bytes(result), tuple(touched)), check


def build(obj, bmd, document, expected, groups, attribute_loop_request, *, local_surface=False):
    rig = _rig(obj)
    need(rig == obj.get("bmd_armature") and not any(e.is_loose for e in obj.data.edges),
         "unsupported rig or loose edges")
    need(all(rig.data.bones[bone_name(i,n)].use_deform
             and rig.data.bones[bone_name(i,n)].get("bmd_node_word") == n.node_type_bone
             for i,n in enumerate(bmd.submeshes)), "bone role or deformation state changed")
    need((bmd.position_count_mode, bmd.corner_encoding) == ("direct", "i16_uv32")
         and not expected.omitted_faces and not expected.warnings and not document.uv_index_alias_nodes(),
         "requires a fully decoded direct model without physical aliases")
    need(list(bmd.node_order()) == list(range(len(bmd.submeshes)))
         and all(n.node_type_bone & ~4095 in DIRECT_LOCKED_TYPES | {ORDINARY} for n in bmd.submeshes),
         "unsupported traversal or render node")
    need(all(PAYLOAD_BASE+getattr(n,k) != bmd.filesize for n in bmd.submeshes for k,_ in STREAMS),
         "dormant end-of-file anchor")
    if local_surface:
        need(all(not n.shared_verts for n in bmd.submeshes),
             "local surfaces require all native position readers to be independent")
    positions, authored, moved = read_scene(obj, bmd, expected, groups, attribute_loop_request,
                                           movable=local_surface)
    old = disk_surface(bmd, expected)
    unchanged = Counter(authored)
    removed = defaultdict(list)
    for i, face in enumerate(old):
        if unchanged[face] and all(p not in moved for p, _, _ in face[1]):
            unchanged[face] -= 1
        else:
            packet, command, _ = expected.face_sources[i]
            removed[packet, command].append(expected.face_sources[i][2])
    added = list(unchanged.elements())
    need(added and removed, "needs a replacement surface")
    removed_faces = [face for face, (packet, command, half) in
                     zip(old, expected.face_sources, strict=True)
                     if half in removed.get((packet, command), ())]
    old_points = [tuple(p for p, _, _ in corners) for _, corners in removed_faces]
    new_points = [tuple(p for p, _, _ in corners) for _, corners in added]
    if not local_surface or not moved:
        rim = boundary(old_points, manifold=local_surface)
        need(boundary(new_points, manifold=local_surface) == rim,
             "replacement does not preserve the oriented rim")
    else:
        # Position-only edits may affect several disjoint subregions of a
        # previously exported manifold; their face incidence must stay exact.
        need(Counter(old_points) == Counter(new_points), "moving points changed the oriented face incidence")
    old_used = {p for tri in old_points for p in tri}
    new_used = {p for tri in new_points for p in tri}
    need(set(expected.vertex_sources)-positions.keys() == old_used-new_used
         and positions.keys()-set(expected.vertex_sources) == new_used-old_used,
         "loose or unrelated point edits")
    owners = {p[0] for p in old_used | new_used}
    need(len(owners) == 1, "surface crosses a rigid attachment")
    producer, = owners
    need(bmd.submeshes[producer].node_type_bone & ~4095 == ORDINARY and bmd.submeshes[producer].bone_id,
         "root or special position producer")
    textures = {material for material, _ in added}
    need(len(textures) == 1, "patch uses several textures")
    texture, = textures
    target = producer
    if bmd.submeshes[target].texture != texture:
        need(not local_surface, "local surface cannot change the producer's material")
        matches = [i for i,n in enumerate(bmd.submeshes) if n.texture == texture and
                   n.node_type_bone & ~4095 == ORDINARY and n.has_geometry() and descendant(bmd, i, producer)]
        need(len(matches) == 1, "no unique ordinary descendant draw packet for the chosen texture")
        target, = matches
    if local_surface:
        verify_local_surface(positions, new_points, authored)
    codes = set()
    normal_tags = set()
    survivors = {}
    triangle_codes = set()
    for (i, ci), halves in removed.items():
        n = bmd.submeshes[i]
        r = _packet(bmd,n).records[ci]
        need(i in (producer,target) and min(r.indices) >= 0, "signed or incompatible removed command")
        if r.indices[3] == 32767:
            triangle_codes.update(r.rgba[3::4])
        elif len(halves) == 1:
            need(local_surface, "partial removed command")
            survivors[i, ci] = 1 - halves[0]
        codes.update(r.rgba[3::4])
        normal_tags.add(r.s3 & 0xC0000000)
    if local_surface and len(codes) != 1:
        need(len(triangle_codes) == 1, "ambiguous native triangle flags")
        # The converted renderer takes the arity from IDX and consumes RGB;
        # the texture loader only uses bit 1. Admit only the observed 0x08
        # difference of this local triangle/quad encoding.
        triangle_flag, = triangle_codes
        need(codes <= {triangle_flag, triangle_flag ^ 8}, "unproven changed color flags")
        codes = triangle_codes
    need(len(codes) == 1, "removed corner flags disagree")
    flags, = codes
    if local_surface:
        need(normal_tags == {0}, "new surface has unsupported normal lane tags")
    need(not flags & 2 and not _packet(bmd,bmd.submeshes[target]).records[0].rgba[3] & 2,
         "material draw flags differ from ordinary opaque path")
    original = _packet(bmd,bmd.submeshes[producer])
    tags = {original.window[t[1]] & 0xc0000000 for t in old_used}
    need(len(tags) == 1, "position tags on the replaced patch disagree")
    tag, = tags
    need(all(-512 <= x <= 511 for p in new_used for x in positions[p]), "point outside signed10")
    result, check = encode(bmd, document, positions, removed, added, producer, target, flags, tag,
                           moved=moved, survivors=survivors)
    if local_surface:
        before = _packet(bmd,bmd.submeshes[producer]).records[0].rgba[3]
        after = _packet(check,check.submeshes[producer]).records[0].rgba[3]
        need(before & 2 == after & 2, "texture load flag changes")
    data = build_mesh_data(check)
    need(not data.omitted_faces and not data.warnings and len(data.vertices) == len(positions),
         "surface could not be decoded without omissions")
    def signatures(rows, xyz):
        return Counter((mat, cycle(tuple(((p[0],xyz[p]),u,c) for p,u,c in corners))) for mat,corners in rows)
    xyz = {(i,j): packed_xyz(w) for i,n in enumerate(check.submeshes) if n.has_geometry()
           for j,w in enumerate(_packet(check,n).window[:n.C4])}
    need(Counter((p[0],v) for p,v in xyz.items()) == Counter((p[0],v) for p,v in positions.items())
         and signatures(disk_surface(check,data),xyz) == signatures(authored,positions),
         "decoded positions, rigid owners, materials or corner attributes differ from scene")
    return result
