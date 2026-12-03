"""Translate Blender base-mesh edits to the independent BMD packet writer."""
from collections import Counter, defaultdict, namedtuple
import math
import re
import struct

from ..bmd.rebuild import (MixedWordNeedsBinding, PacketEdit, ScratchReadConflict,
                           Triangle, reconstruct, require)
from ..bmd.writer import packed_xyz
from ..bmd import grouped_rebuild, rebuild as raw_rebuild
from .vertex_delete import _edges, _keys, _f32
from .uv_values import game_uv, same_uv
from .repeated_records import check_points, movement
from . import corner_source, face_material, point_codes, s3_choice
from .isolated_copy import IsolatedCopy


POINT_ID = 'bmd_source_point'
FACE_ID = 'bmd_source_face'

CutTriangle = namedtuple('CutTriangle', 'polygon_index vertices loops area')


class JointOwnership(ValueError):
    """A fresh point has a producer and more than one candidate packet reader."""


def _bmd_midpoint(bmd, owner, edge):
    """Reproduce native float32 midpoint interpolation in the stored model frame.

    The armature's rest translations change float32 rounding on half-grid ties.
    Resolve that ambiguity in one coordinate system for both public import histories.
    """
    node = bmd.submeshes[owner]
    start = bmd.resource_offset(node.sect2_off, node.position_count * 4)
    ends = [packed_xyz(struct.unpack_from('<I', bmd.data, start + 4*i)[0]) for _,i in edge]
    pivot = bmd.get_bone_offset(owner)
    def model_point(xyz):
        return struct.unpack('<3f', _f32(tuple(x/511+p for x,p in zip(xyz,pivot))))
    a,b = map(model_point, ends)
    center = struct.unpack('<3f', _f32(tuple((x+y)/2 for x,y in zip(a,b))))
    return tuple((x-p)*511 for x,p in zip(center,pivot))


def _native_cut_triangles(mesh, expected, ancestry, points, face_id, pivots, uv, colors, split_edges):
    """Keep a proved split edge connected if float tessellation cuts along the old edge."""
    from ..bmd.folded_quad import cross
    replacements = {}
    for tri in mesh.loop_triangles:
        poly = mesh.polygons[tri.polygon_index]
        if len(poly.vertices) != 4 or poly.index in replacements:
            continue
        ring = list(poly.vertices)
        mids = [v for v in ring if v not in points]
        ordinal = face_id.data[poly.index].value
        if len(mids) != 1 or not 1 <= ordinal <= len(expected.faces):
            continue
        m, = mids
        j = ring.index(m)
        a, b, d = (ring[(j+i)%4] for i in (-1, 1, 2))
        if set(tri.vertices) != {a, m, b}:
            continue   # Blender already triangulated through the midpoint.
        original = expected.faces[ordinal-1]
        src = tuple(expected.vertex_sources[i] for i in original)
        owner = src[0][0]
        edge = {expected.vertex_sources[i-1] for i in ancestry.get(m, ())}
        anchors = (points[a], points[b], points[d])
        if (edge != set(anchors[:2]) or _rotation(src, anchors) is None
                or any(k[0] != owner for k in anchors)):
            continue
        if any(_f32(mesh.vertices[v].co) != _f32(expected.vertices[original[src.index(key)]])
               for v, key in zip((a,b,d), anchors)):
            continue
        loops = dict(zip(ring, poly.loop_indices))
        coords = {v: tuple(mesh.vertices[v].co) for v in ring}
        if _f32(coords[m]) != _f32(tuple((x+y)/2 for x,y in zip(coords[a],coords[b]))):
            continue
        split_edges[poly.index] = (owner, (a, m, b))
        samples = ({v: uv.data[l].uv for v,l in loops.items()},
                   {v: colors.data[l].color for v,l in loops.items()})
        if any(_f32(values[m]) != _f32(tuple((x+y)/2 for x,y in zip(values[a], values[b])))
               for values in samples):
            continue
        grid = {v: tuple(round((x-p)*511) for x,p in zip(coords[v], pivots[owner])) for v in ring}
        if (any(2*y != x+z for x,y,z in zip(grid[a], grid[m], grid[b]))
                or not any(cross((grid[a],grid[b],grid[d])))):
            continue
        # Both halves have exactly half the original oriented area, with the
        # same weights per owner and the original corner samples at every loop.
        halves = ((0,1,2),(0,2,3)) if j % 2 == 0 else ((0,1,3),(1,2,3))
        replacements[poly.index] = [
            CutTriangle(poly.index, vs, tuple(loops[v] for v in vs),
                        math.hypot(*cross([coords[v] for v in vs]))/2)
            for vs in (tuple(ring[i] for i in half) for half in halves)]
    result = []
    for tri in mesh.loop_triangles:
        if tri.polygon_index not in replacements:
            result.append(tri)
        else:
            result.extend(replacements[tri.polygon_index])
            replacements[tri.polygon_index] = ()
    return result

def add_edit_provenance(mesh, mesh_data):
    # Native face/point creation can initialize INT layers to 0. All old
    # owner/command attributes allow zero, hence explicit unsigned ordinals.
    for name, domain, rows in ((POINT_ID, 'POINT', mesh_data.vertex_sources),
                               (FACE_ID, 'FACE', mesh_data.face_sources)):
        attr = mesh.attributes.new(name=name, type='INT', domain=domain)
        attr.data.foreach_set('value', range(1, len(rows)+1))
    point_codes.stamp(mesh, len(mesh_data.vertex_sources))


def differs(mesh, expected):
    """Detect native reordering, geometry/corner topology, and dropped edges."""
    return (len(mesh.vertices) != len(expected.vertices)
            or len(mesh.polygons) != len(expected.faces)
            or any(tuple(p.vertices) != f for p, f in zip(mesh.polygons, expected.faces))
            or (hasattr(mesh, 'edges') and
                {frozenset(e.vertices) for e in mesh.edges} != _edges(expected.faces)))


def _identities(mesh, expected, face_id, isolated=None, ancestry=None, native_fans=None):
    candidates = defaultdict(list)
    layer = mesh.attributes.get(POINT_ID)
    require(layer is not None and layer.domain == 'POINT' and layer.data_type == 'INT',
            'missing fresh-import point provenance')
    if ancestry is None:
        ancestry = {}
    marks = point_codes.checked(mesh, expected, face_id, ancestry=ancestry, native_fans=native_fans)
    coded = marks is not None
    if marks is None:
        marks = tuple(item.value for item in layer.data)
    for vertex, mark in zip(mesh.vertices, marks):
        require(0 <= mark <= len(expected.vertex_sources), 'invalid Blender point provenance')
        if mark:
            candidates[mark-1].append(vertex.index)
    incident = defaultdict(int)
    anchored = set()
    for polygon in mesh.polygons:
        ordinal = face_id.data[polygon.index].value
        if not 1 <= ordinal <= len(expected.faces) or len(polygon.vertices) != 3:
            continue
        vertices = tuple(polygon.vertices)
        original = tuple(i+1 for i in expected.faces[ordinal-1])
        if _rotation(original, tuple(marks[v] for v in vertices)) is not None:
            for v in vertices:
                incident[v] += 1
            if any(len(candidates[mark-1]) == 1 for mark in original):
                anchored.update(vertices)
    result = {}
    copies = point_codes.attached_copies(mesh, expected, marks, candidates, anchored, isolated, ancestry) if coded else {}
    for original, vertices in candidates.items():
        if original in copies:
            vertices = [copies[original]]
        elif len(vertices) > 1:
            # Extrude/duplicate/interpolate can copy an INT ordinal. First
            # use the copied ID plus the exact unchanged source position,
            # then surviving authored topology for a moved original.
            scored = [(_f32(mesh.vertices[v].co) == _f32(expected.vertices[original]), incident[v]>0)
                      for v in vertices]
            best = max(scored)
            vertices = [v for v, score in zip(vertices, scored) if score == best and any(score)]
            require(len(vertices) == 1, 'copied point provenance has no unique original; separate creation and moves')
        result[vertices[0]] = expected.vertex_sources[original]
    return result


def _rotation(wanted, current):
    return next((tuple((j+k) % 3 for k in range(3)) for j in range(3)
                  if current == wanted[j:]+wanted[:j]), None)


def _flank_materials(mesh, old_faces, old_face_keys, face_id, points, marks, legacy, material_choices):
    """Prove the missing material of a single unmarked wall in a translated cap ring."""
    original_vertices = {marks[index]: index for index in points}
    polygons_by_vertices = defaultdict(list)
    incidence = Counter()
    for poly in mesh.polygons:
        incidence.update(poly.vertices)
        if len(poly.vertices) == 4:
            polygons_by_vertices[frozenset(poly.vertices)].append(poly)
    candidates = defaultdict(list)
    ordinals = face_id.data
    for cap in mesh.polygons:
        ordinal = ordinals[cap.index].value
        top = tuple(cap.vertices)
        if not 1 <= ordinal <= len(old_faces) or len(top) != 3 \
                or any(v in points or incidence[v] != 3 for v in top):
            continue
        source, key, _, _, material = old_faces[ordinal-1]
        if old_face_keys[cap.index] != key or cap.material_index != material:
            continue
        base = tuple(original_vertices.get(marks[v]) for v in top)
        if None in base or _rotation(source, tuple(points[v] for v in base)) is None \
                or any(legacy[v] != points[u] for u, v in zip(base, top)):
            continue
        owner = key[0]
        if any(points[v][0] != owner for v in base):
            continue
        displacement = [mesh.vertices[v].co - mesh.vertices[u].co for u, v in zip(base, top)]
        if displacement[0].length <= 1e-6 or any(
                (delta-displacement[0]).length > 1e-6 for delta in displacement[1:]):
            continue
        missing = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            ring = (base[i], base[j], top[j], top[i])
            matches = polygons_by_vertices[frozenset(ring)]
            if len(matches) != 1:
                break
            wall, = matches
            vertices = tuple(wall.vertices)
            if not any(vertices == ring[k:]+ring[:k] for k in range(4)) or wall.index in material_choices:
                break
            mark = ordinals[wall.index].value
            if mark == 0 and old_face_keys[wall.index] == (0, 0, 0) and wall.material_index == 0:
                missing.append(wall.index)
                continue
            edge = (points[base[j]], points[base[i]])
            if not 1 <= mark <= len(old_faces):
                break
            sibling, sibling_key, _, _, sibling_material = old_faces[mark-1]
            if (old_face_keys[wall.index] != sibling_key or sibling_key[0] != owner
                    or wall.material_index != material or sibling_material != material
                    or edge not in zip(sibling, sibling[1:]+sibling[:1])):
                break
        else:
            if len(missing) == 1 and material != 0:
                candidates[missing[0]].append((owner, material))
    return {index: proof[0] for index, proof in candidates.items() if len(proof) == 1}


def check_rigid_owner(vertex, owner, groups):
    bone_groups = groups.values()
    weights = [(g.group, g.weight) for g in vertex.groups if g.group in bone_groups and g.weight]
    require(owner in groups and weights == [(groups[owner], 1.0)],
            'edited rigid source-owner weights, or new point without one rigid weight1')


def explicit_private_growth(bmd, edits):
    """Allow private growth with explicit corner donors; the writer checks scratch safety."""
    if bmd.position_count_mode != 'direct' or len(edits) != 1:
        return False
    (owner, edit), = edits.items()
    node = bmd.submeshes[owner]
    if not node.bone_id or node.node_type_bone & ~0xfff != 0x1000:
        return False
    count = node.C4
    if len(edit.points) <= count:
        return False
    raw = raw_rebuild._packet(bmd, node)
    decode = packed_xyz
    if tuple(edit.points[:count]) != tuple((i, decode(word)) for i, word in enumerate(raw.window[:count])):
        return False
    if any(old is not None for old, _ in edit.points[count:]):
        return False
    new = set(range(count, len(edit.points)))
    present = set()
    for triangle in edit.triangles:
        fresh = new.intersection(triangle.points)
        if not fresh:
            continue
        present.update(fresh)
        if any(type(point) is not int for point in triangle.points):
            return False
        if any((ref is None or ref.packet != owner)
               for point, ref in zip(triangle.points, triangle.explicit_corners, strict=True)
               if point in fresh):
            return False
    return present == new


def private_movement(bmd, edits):
    """Rebuild a private move even if other nodes reuse the same scratch lanes."""
    if bmd.position_count_mode != 'direct' or len(edits) != 1:
        return False
    (owner, edit), = edits.items()
    node = bmd.submeshes[owner]
    if not node.bone_id or node.node_type_bone & ~0xfff != 0x1000:
        return False
    count = node.C4
    if tuple(old for old, _ in edit.points) != tuple(range(count)):
        return False
    packet = raw_rebuild._packet(bmd, node)
    before = packet.window[:count]
    moved = {(owner, i) for i, ((_, xyz), word) in enumerate(zip(edit.points, before))
             if xyz != packed_xyz(word)}
    if not moved:
        return False
    pools = dict(bmd.iter_position_pools())
    original = {(ordinal, half): tuple(pools[owner][abs(record.indices[j])][0] for j in slots)
                for ordinal, record in enumerate(packet.records) if ordinal not in edit.carry
                for half, slots in enumerate(raw_rebuild.HALVES[:1 if record.indices[3] == 32767 else 2])}
    if set(original) != {tri.donor for tri in edit.triangles} or len(original) != len(edit.triangles):
        return False
    for tri in edit.triangles:
        source = original[tri.donor]
        authored = tuple((owner, i) if type(i) is int else i for i in tri.points)
        if all(authored != source[i:] + source[:i] for i in range(3)):
            return False
    for index, pool in pools.items():
        for command in bmd.get_commands(bmd.submeshes[index]):
            if command.opaque or any(lane >= len(pool) for lane in command.indices):
                return False
            parents = {pool[lane][0] for lane in command.indices}
            if moved.intersection(parents) and (index != owner or any(p[0] != owner for p in parents)):
                return False
    return True


def removable_shared_commands(bmd, nodes, old_faces, assigned, retained, omitted):
    from collections import defaultdict

    halves = defaultdict(list)
    for tokens, key, *_ in old_faces:
        halves[key[:2]].append((key[2], tokens))
    descendants = defaultdict(list)
    for row in assigned:
        if row[5] is not None:
            descendants[row[5][1][:2]].append(row)
    hidden = {(i, command) for i, command, _ in omitted}
    removable = set()
    for i in nodes:
        node = bmd.submeshes[i]
        if not node.bone_id or node.node_type_bone & ~0xfff != 0x1000:
            continue
        for j, command in enumerate(bmd.get_commands(node)):
            key = (i, j)
            if command.opaque or any(k < 0 for k in command.indices) \
                    or len(set(command.indices)) != len(command.indices) \
                    or not any(k < node.shared_verts for k in command.indices) \
                    or key in hidden:
                continue
            rows = dict(halves[key])
            # Every physical half must be known and its removal implied by a
            # vertex no longer present. A lost face marker alone is insufficient.
            if rows.keys() != set(range(len(command.indices) - 2)):
                continue
            missing = {half for half, tokens in rows.items() if not set(tokens) <= retained}
            uses = descendants[key]
            if missing == rows.keys() and not uses:
                removable.add(key)
            elif (bmd.corner_encoding == 'i16_uv32' and len(rows) == 2
                  and len(missing) == 1 and len(uses) == 1):
                survivor, = rows.keys() - missing
                removed, = missing
                if (not any(t[0] != i for t in rows[survivor])
                        or any(t[0] != i for t in set(rows[removed]) - retained)):
                    continue
                owner, _, donor, uv, color, hint, order, *_ = uses[0]
                if (owner == i and donor == (j, survivor) and order is not None
                        and all(same_uv(uv[k], hint[2][source])
                                and _f32(color[k]) == _f32(hint[3][source])
                                for k, source in enumerate(order))):
                    # The grouped encoder preserves exact corner references and
                    # still checks any inherited position movement and S3 layout.
                    removable.add(key)
    return removable


def _enclosed_patches(mesh, points, pools, owner_materials, original_edges, free_edges=frozenset(),
                      *, inherited_candidates=False):
    """Find oriented new patches bounded by physically known position keys."""
    edges = defaultdict(list)
    for poly in mesh.polygons:
        ring = tuple(poly.vertices)
        for a, b in zip(ring, ring[1:] + ring[:1]):
            edges[frozenset((a, b))].append((poly.index, a, b))
    neighbors = defaultdict(set)
    boundaries = defaultdict(list)
    shared_boundary = set()
    blocked = set()
    for edge, uses in edges.items():
        if edge <= points.keys():
            physical_edge = frozenset(points[v] for v in edge)
            if (physical_edge in original_edges and len(uses) == 2
                    and uses[0][1:] == uses[1][1:][::-1]):
                for face, a, b in uses:
                    boundaries[face].append((a, b))
                    shared_boundary.add(face)
            elif len(uses) == 1:
                face, a, b = uses[0]
                if (points[a], points[b]) in free_edges:
                    boundaries[face].append((a, b))
                else:
                    blocked.add(face)
            else:
                blocked.update(face for face, _, _ in uses)
        elif len(uses) == 2 and uses[0][1:] == uses[1][1:][::-1]:
            a, b = uses[0][0], uses[1][0]
            neighbors[a].add(b)
            neighbors[b].add(a)
        else:
            blocked.update(face for face, _, _ in uses)
    visited = set()
    for seed in neighbors:
        if seed in visited:
            continue
        pending, patch = [seed], set()
        while pending:
            face = pending.pop()
            if face not in patch:
                patch.add(face)
                pending.extend(neighbors[face] - patch)
        visited.update(patch)
        materials = {mesh.polygons[face].material_index for face in patch}
        rim = [ab for face in patch for ab in boundaries[face]]
        if patch & blocked or not patch & shared_boundary or len(materials) != 1 or len(rim) < 3:
            continue
        links = dict(rim)
        if len(links) != len(rim) or links.keys() != set(links.values()):
            continue
        start = next(iter(links))
        vertex, ring = start, set()
        while vertex not in ring:
            ring.add(vertex)
            vertex = links[vertex]
        if vertex != start or ring != links.keys():
            continue
        anchors = {points[v] for v in ring}
        material, = materials
        compatible = {owner for owner in owner_materials[material] if anchors <= pools[owner]}
        oriented_rim = frozenset((points[a], points[b]) for a, b in rim)
        anchor_owners = {owner for owner, _ in anchors}
        if len(compatible) == 1 and len(anchor_owners) == 1:
            owner, = compatible
            if all(key[0] == owner for key in anchors):
                yield patch, owner, oriented_rim
        if inherited_candidates:
            for owner in compatible:
                if anchor_owners != {owner} or len(compatible) > 1:
                    yield patch, owner, oriented_rim


def enclosed_new_faces(mesh, points, pools, owner_materials, original_edges):
    return {face: owner for patch, owner, _ in
            _enclosed_patches(mesh, points, pools, owner_materials, original_edges)
            for face in patch}


def _direct_replacement_donors(mesh, bmd, points, pools, owner_materials, original_edges,
                               old_faces, face_id, hidden, material_choices, corner_choices, groups):
    """A closed patch can inherit a unique fully removed source surface."""
    from .replacement_patch import matching_commands

    marked = {item.value for item in face_id.data}
    commands = defaultdict(lambda: defaultdict(list))
    directed_edges = Counter()
    for ordinal, (tokens, (owner, command, half), _, _, material) in enumerate(old_faces, 1):
        commands[owner, material][command].append((half, tokens, ordinal))
        directed_edges.update(zip(tokens, tokens[1:] + tokens[:1]))
    # A formerly free edge may still be free; a lost neighbor, reversed edge,
    # or edge with multiple original uses cannot establish this proof.
    free_edges = {edge for edge, count in directed_edges.items()
                  if count == 1 and directed_edges[edge[::-1]] == 0}
    omitted = {(owner, command) for owner, command, _ in hidden}
    retained = set(points.values())
    donors = defaultdict(list)
    for patch, owner, rim in _enclosed_patches(
            mesh, points, pools, owner_materials, original_edges, free_edges,
            inherited_candidates=bool(groups)):
        anchors = {a for a, _ in rim}
        inherited = {points[v] for face in patch for v in mesh.polygons[face].vertices if v in points}
        if inherited != anchors:
            continue
        if any(face_id.data[face].value or face in material_choices
               or any(loop in corner_choices for loop in mesh.polygons[face].loop_indices)
               for face in patch):
            continue
        mixed = any(source_owner != owner for source_owner, _ in anchors)
        if mixed:
            if bmd.submeshes[owner].node_type_bone & ~0xfff != raw_rebuild.ORDINARY:
                continue
            vertices = {v for face in patch for v in mesh.polygons[face].vertices}
            new = vertices - points.keys()
            if not new:
                continue
            try:
                for v in vertices:
                    check_rigid_owner(mesh.vertices[v], points[v][0] if v in points else owner, groups)
            except ValueError:
                continue
        material = mesh.polygons[next(iter(patch))].material_index
        rows = commands[owner, material]
        physical = bmd.get_commands(bmd.submeshes[owner])
        excluded = {command for command, halves in rows.items()
                    if (owner, command) in omitted or any(row[2] in marked for row in halves)}
        matches = []
        for command, halves in (() if mixed else rows.items()):
            if command in excluded:
                continue
            edges = Counter((a, b) for _, tokens, _ in halves for a, b in zip(tokens, tokens[1:]+tokens[:1]))
            boundary = {edge for edge, count in edges.items() if count > edges[edge[::-1]]}
            if rim == boundary and max(edges.values()) == 1:
                matches.append((command,))
        matches.extend(matching_commands(rows, physical, rim, excluded, retained, owner,
                                         inherited_anchors=mixed))
        if len(matches) != 1:
            continue
        commands_used, = matches
        if len(commands_used) == 1:
            command, = commands_used
            record = physical[command]
            if (record.opaque
                    or {half for half, _, _ in rows[command]} != set(range(len(record.indices) - 2))
                    or any(key[0] != owner for _, tokens, _ in rows[command] for key in tokens)):
                continue
        for face in patch:
            donors[face].append((owner, commands_used))
    return {face: options[0] for face, options in donors.items() if len(options) == 1}


def prepare_export(obj, bmd, document, expected, attribute_loop_request, *, pivots=None, groups=None,
                   review_direct_readers=False, extended_growth=False):
    mesh = obj.data
    grouped = bmd.position_count_mode == 'triplet_groups'
    author_s3 = s3_choice.load(obj, document.source_sha256)
    require(not author_s3 or (groups is not None and (not grouped or bmd.corner_encoding == 'i16_uv32')),
             'local S3 choices require articulated BMD commands with bounded converted grouped or direct indices')
    require(not obj.constraints, 'object constraints are unsupported')
    face_id = mesh.attributes.get(FACE_ID)
    require(face_id is not None and face_id.domain == 'FACE' and face_id.data_type == 'INT',
            'missing fresh-import face provenance')
    uv, colors = mesh.uv_layers.get('BMD_UV'), mesh.color_attributes.get('BMD_Color')
    require(uv is not None and colors is not None and colors.domain == 'CORNER'
            and colors.data_type == 'FLOAT_COLOR', 'Missing original BMD_UV / BMD_Color corner attributes')
    isolated = IsolatedCopy(bmd)
    ancestry = {}
    native_fans = {}
    points = _identities(mesh, expected, face_id, isolated, ancestry, native_fans)
    point_marks = tuple(row.value for row in mesh.attributes[POINT_ID].data)
    choices = corner_source.load(obj, document.source_sha256, expected)
    material_choices = face_material.load(obj, document.source_sha256)
    require(not grouped or not material_choices, 'explicit BMD material prototype requires a direct packet')
    used_material_choices = set()
    consumed = set()
    legacy = _keys(mesh, mesh.vertices, 'POINT', ('bmd_owner', 'bmd_position'))
    require(all(legacy[index] == source for index, source in points.items()),
             'original position ownership layer changed')
    bound_repeated_move = False
    if expected.repeated_records:
        point_indices = {source: index for index, source in points.items()}
        movable, bound_repeated_move = movement(bmd, mesh, expected, point_indices)
        check_points(mesh, expected, point_indices, movable)
    old_faces = tuple((tuple(expected.vertex_sources[v] for v in face), key, uvs, rgba, material)
                      for face, key, uvs, rgba, material in zip(expected.faces, expected.face_sources,
                          expected.face_uvs, expected.face_colors, expected.face_material_indices))
    old_face_keys = _keys(mesh, mesh.polygons, 'FACE', ('bmd_submesh', 'bmd_face', 'bmd_triangle'))
    owner_materials = defaultdict(set)
    for _, (owner, _, _), _, _, material in old_faces:
        owner_materials[material].add(owner)
    pools = {
        owner: frozenset(key for key, _ in pool) for owner, pool in bmd.iter_position_pools()
    }
    for material in owner_materials:
        require(material < len(mesh.materials) and mesh.materials[material] is not None,
                'missing original BMD material')
        slot = mesh.materials[material]
        require(slot.get('bmd_texture_name', expected.material_textures[material]) == expected.material_textures[material]
                and ('bmd_texture_name' in slot or slot.name == expected.material_names[material]
                     or re.sub(r'\.\d{3}$', '', slot.name) == expected.material_names[material]),
                 'edited BMD texture association')

    flank_materials = None
    enclosed = None
    direct_donors = None
    mesh.calc_loop_triangles()
    # The author's loop triangles define the geometry and corner samples.
    # A collapsed triangle must pass the packet writer's existing guards;
    # choosing an S3 word does not authorize changing the diagonal.
    triangles = mesh.loop_triangles
    split_edges = {}
    if ancestry and pivots is not None and not grouped:
        triangles = _native_cut_triangles(mesh, expected, ancestry, points, face_id, pivots, uv, colors, split_edges)
    repaired_owners = {points[v][0] for tri in triangles if isinstance(tri, CutTriangle)
                       for v in tri.vertices if v in points}
    incidence = Counter(v for tri in triangles for v in tri.vertices) if not grouped else {}
    assigned, validated, used = [], set(), defaultdict(set)
    current_edges = {frozenset(e.vertices) for e in mesh.edges}
    face_edges = _edges(tuple(poly.vertices) for poly in mesh.polygons)
    original_edges = _edges(tuple(expected.vertex_sources[i] for i in face) for face in expected.faces)
    require(all(v in points for edge in current_edges-face_edges for v in edge)
            and all(frozenset(points[v] for v in e) in original_edges for e in current_edges-face_edges),
            'new loose edge has no BMD equivalent')
    quad_marks, author_marks, zero_halves = [], [], []
    from ..bmd.folded_quad import raw_flat
    for tri in triangles:
        poly = mesh.polygons[tri.polygon_index]
        quad_marks.append((poly.index, raw_flat(tuple(mesh.vertices[i].co for i in tri.vertices)))
                          if len(poly.vertices) == 4 else (None, False))
        vertices = tuple(tri.vertices)
        zero_halves.append(len(poly.vertices) == 4 and tri.area == 0.0)
        source = tuple(points.get(v) for v in vertices)
        originals = {key[0] for key in source if key is not None}
        material = poly.material_index
        ordinal = face_id.data[poly.index].value
        require(0 <= ordinal <= len(old_faces), 'invalid Blender face provenance')
        hint = old_faces[ordinal-1] if ordinal else None
        choice = author_s3.get(poly.index, 0)
        require(not choice or (abs(choice) == ordinal and ordinal and len(poly.vertices) == 3),
                f'local S3 choice: face {poly.index} needs its own signed source-face ordinal and a triangle')
        author_marks.append((poly.index, (choice > 0) - (choice < 0)))
        order = _rotation(hint[0], source) if hint is not None else None
        chosen = poly.index in material_choices
        if chosen:
            require(not ordinal and any(v not in points for v in vertices),
                    'explicit BMD material requires a new face with a new point')
            used_material_choices.add(poly.index)
        explicit = tuple(choices.get(loop) for loop in tri.loops)
        consumed.update(loop for loop in tri.loops if loop in choices)
        require(order is None or not any(explicit),
                'explicit corner source cannot replace an original face corner')
        donor = None
        if order is not None:
            owner, ci, half = hint[1]
            require(old_face_keys[poly.index] == hint[1], 'original face provenance layers disagree')
            require(material == hint[4], 'edited BMD material association')
            require(hint[1] not in validated, 'duplicated surviving face provenance')
            validated.add(hint[1])
            donor = (ci, half)
        elif grouped:
            supported = owner_materials[material]
            # Native cuts preserve the donor face on both sides of a seam.
            # A surviving point owner is not necessarily the face's packet.
            if (hint is not None and hint[1] == old_face_keys[poly.index]
                    and hint[4] == material and any(v in ancestry for v in vertices)
                    and all(key in pools[hint[1][0]] for key in source if key is not None)):
                owner, ci, half = hint[1]
                donor = (ci, half)
            elif len(originals) == 1 and originals <= supported:
                owner, = originals
            elif hint is not None and hint[4] == material:
                require(not originals, 'new face crosses BMD owners or materials')
                owner = hint[1][0]
            else:
                if not originals and len(supported) == 1:
                    owner, = supported
                else:
                    if enclosed is None:
                        enclosed = enclosed_new_faces(mesh, points, pools, owner_materials, original_edges)
                    require(not originals and poly.index in enclosed,
                            'new face has no unambiguous BMD owner/material')
                    owner = enclosed[poly.index]
            if hint is not None and (owner, material) == (hint[1][0], hint[4]):
                donor = hint[1][1:]
        else:
            inherited = {key for key in source if key is not None}
            supported = {packet for packet in owner_materials[material] if inherited <= pools[packet]}
            if hint is not None and hint[1] == old_face_keys[poly.index] and hint[4] == material \
                    and hint[1][0] in supported:
                owner, ci, half = hint[1]
                donor = (ci, half)
            else:
                # Blanks in a fresh face are not provenance. Without a
                # verified hint, favor a unique own producer only for rigid
                # faces; otherwise the packet and its attributes must be unique.
                physical_supported = supported
                if len(originals) == 1 and originals <= supported:
                    supported = originals
                if len(supported) > 1 and not ordinal and groups and any(v in ancestry for v in vertices):
                    # A wall may contain only copies and split points. Require
                    # every corner to trace to this producer and to deform
                    # with its bone, then retain the ordinary material check.
                    origins = [expected.vertex_sources[k-1][0] for v in vertices
                               for k in ancestry.get(v, (point_marks[v],)) if k]
                    if all(v in ancestry or point_marks[v] for v in vertices) and len(set(origins)) == 1:
                        candidate = origins[0]
                        if candidate in supported:
                            for v in vertices:
                                check_rigid_owner(mesh.vertices[v], candidate, groups)
                            supported = {candidate}
                if not supported and not chosen and not ordinal and material == 0:
                    if flank_materials is None:
                        flank_materials = _flank_materials(
                            mesh, old_faces, old_face_keys, face_id, points, point_marks, legacy, material_choices)
                    proof = flank_materials.get(poly.index)
                    if proof is not None:
                        packet, inferred = proof
                        require(expected.material_textures[inferred] == expected.material_textures[material],
                                f'Face {poly.index}: extrusion wall uses {expected.material_textures[material]}, '
                                f'but its BMD packet uses {expected.material_textures[inferred]}; '
                                'assign the intended compatible material to the wall before export')
                        if inherited <= pools[packet] and bmd.submeshes[packet].texture \
                                == expected.material_textures[inferred]:
                            supported = {packet}
                            material = inferred
                if supported and not chosen and not ordinal and not any(explicit) and None in source:
                    # The rim must identify the removed records, not just a
                    # packet: the writer still needs their signed corner data.
                    if direct_donors is None:
                        direct_donors = _direct_replacement_donors(
                            mesh, bmd, points, pools, owner_materials, original_edges,
                            old_faces, face_id, expected.omitted_faces, material_choices, choices, groups)
                    proof = direct_donors.get(poly.index)
                    if proof is not None and (proof[0] in supported or
                                              (groups and proof[0] in physical_supported
                                               and any(key[0] != proof[0] for key in inherited))):
                        packet, commands_used = proof
                        supported = {packet}
                        if len(commands_used) == 1:
                            donor = (commands_used[0], 0)
                require(len(supported) == 1,
                        'explicit BMD material has no unique compatible physical packet' if chosen else
                        'new face has no unique BMD packet with its material and prefix')
                owner, = supported
            if chosen:
                require(bmd.submeshes[owner].texture == expected.material_textures[material],
                        'explicit BMD material differs from the physical packet texture')
        for v in vertices:
            used[v].add(owner)
        raw_uv = tuple(game_uv(uv, loop) for loop in tri.loops)
        raw_color = tuple(tuple(colors.data[loop].color) for loop in tri.loops)
        perimeter = ()
        if not ordinal and bmd.submeshes[owner].texture == expected.material_textures[material]:
            # The loop triangulation can introduce a diagonal that is not
            # an edge of the manual polygon. Compare directed edges only.
            perimeter = tuple(poly.vertices)
        require(all(ref is None or ref.packet == owner for ref in explicit),
                'explicit corner source crosses physical BMD packets')
        copied = ()
        if (not grouped and order is None and donor is not None and len(poly.vertices) == 3
                and all(v not in points and incidence[v] == 1 and point_marks[v] for v in vertices)):
            sources = tuple(expected.vertex_sources[point_marks[v]-1] for v in vertices)
            rotation = _rotation(hint[0], sources)
            if (rotation is not None and all(t[0] == owner for t in sources)
                    and all(same_uv(raw_uv[j], hint[2][k])
                            and _f32(raw_color[j]) == _f32(hint[3][k])
                            for j, k in enumerate(rotation))):
                copied = sources
        assigned.append((owner, vertices, donor, raw_uv, raw_color, hint, order, perimeter, explicit, copied))
    require(consumed == choices.keys(), 'explicit source assigned to a non-exported corner')
    require(used_material_choices == material_choices.keys(), 'explicit material assigned to a non-exported face')

    original_index = {key: i for i, key in enumerate(expected.vertex_sources)}
    old_set = set(original_index)
    dirty = {o for o, _ in old_set-set(points.values())}
    by_owner, quantization = defaultdict(list), []
    automatic_s3 = groups is not None and not author_s3 and bmd.corner_encoding == 'i16_uv32'
    topology_changed = differs(mesh, expected)
    moved = set()
    shared_edges = {}
    def proves_edge(row, edge):
        hint = row[5]
        return row[2] is not None and hint is not None and set(edge) <= set(hint[0])

    for vertex in mesh.vertices:
        v = vertex.index
        key = points.get(v)
        if key is None:
            if len(used[v]) > 1 and len(ancestry.get(v, ())) == 2:
                edge = tuple(expected.vertex_sources[k-1] for k in ancestry[v])
                owner = edge[0][0]
                require(edge[1][0] == owner and owner in used[v]
                        and all(set(edge) <= pools[reader]
                                and any(row[0] == reader and v in row[1] and proves_edge(row, edge)
                                        for row in assigned) for reader in used[v]),
                        'shared split lacks a single existing producer and proven readers')
                shared_edges[v] = edge
            else:
                if len(used[v]) > 1:
                    raise JointOwnership(
                        'Topology reconstruction: new point is loose or belongs to multiple BMD owners')
                require(len(used[v]) == 1, 'new point is loose or belongs to multiple BMD owners')
                owner, = used[v]
            local = None
            dirty.add(owner)
        else:
            owner, local = key
        if groups is not None:
            check_rigid_owner(vertex, owner, groups)
        node = bmd.submeshes[owner]
        position_changed = key is None or _f32(vertex.co) != _f32(expected.vertices[original_index[key]])
        if position_changed:
            pivot = bmd.get_bone_offset(owner) if pivots is None else pivots[owner]
            rel = tuple((x-p)*511 for x, p in zip(vertex.co, pivot))
            require(all(map(math.isfinite, rel)), 'nonfinite position')
            grid_input = rel
            if owner in repaired_owners and key is None and len(ancestry.get(v, ())) == 2:
                indices = tuple(k-1 for k in ancestry[v])
                edge = tuple(expected.vertex_sources[i] for i in indices)
                a,b = (struct.unpack('<3f', _f32(expected.vertices[i])) for i in indices)
                if (all(i == owner for i,_ in edge)
                        and _f32(vertex.co) == _f32(tuple((x+y)/2 for x,y in zip(a,b)))):
                    grid_input = _bmd_midpoint(bmd, owner, edge)
            xyz = tuple(math.floor(x+.5) if x >= 0 else math.ceil(x-.5) for x in grid_input)
            require(all(-512 <= v <= 511 for v in xyz), 'Position exceeds packed [-512,511] range')
            quantization.append(dict(owner=owner, position=local, encoded_packed=xyz,
                                     max_error_packed_units=max(abs(a-b) for a, b in zip(rel, xyz))))
            if (bound_repeated_move or (automatic_s3 and grouped) or review_direct_readers) and key is not None:
                pos = bmd.resource_offset(node.sect2_off, node.position_count*4)
                if xyz != packed_xyz(struct.unpack_from('<I', bmd.data, pos+4*local)[0]):
                    moved.add(key)
            dirty.add(owner)
        else:
            pos = bmd.resource_offset(node.sect2_off, node.position_count*4)
            xyz = packed_xyz(struct.unpack_from('<I', bmd.data, pos+4*local)[0])
        by_owner[owner].append((local, v, xyz))

    split_guard_owners = repaired_owners
    if extended_growth:
        split_guard_owners = repaired_owners | {owner for owner, _ in split_edges.values()}
    if split_guard_owners:
        # The native cut repair changes the quantization frame of this packet.
        # Its proof must hold for every line triangle of the same cut, including
        # neighbours left on their original diagonal. Use the actual encoded XYZ.
        from ..bmd.folded_quad import between
        encoded = {(owner, v): xyz for owner in split_guard_owners for _, v, xyz in by_owner[owner]}
        for polygon, (owner, edge) in split_edges.items():
            if owner in split_guard_owners:
                require(all((owner, v) in encoded for v in edge)
                        and between(*(encoded[owner, v] for v in edge)),
                        f'Face {polygon}: subdivision repair would turn a split edge into a surface '
                        'on the BMD grid; triangulate the neighbouring face through the split point')

    automatic_readers = {(key[0], key[1]) for tokens, key, *_ in old_faces
                         if key in validated and any(t in moved and t[0] != key[0] for t in tokens)}
    dirty.update(owner for owner, _ in automatic_readers)
    if bound_repeated_move:
        dirty.update(record.packet for record in expected.repeated_records
                     if moved.intersection(record.points))
    dirty.update(key[0] for _, key, *_ in old_faces if key not in validated)
    def unchanged(row):
        _, _, _, raw_uv, raw_color, hint, order, _, _, _ = row
        return order is not None and all(same_uv(raw_uv[j], hint[2][k])
                    and _f32(raw_color[j]) == _f32(hint[3][k]) for j, k in enumerate(order))

    if review_direct_readers:
        require(automatic_readers and all(map(unchanged, assigned)),
                'direct reader review requires a fixed topology and untouched attributes')
    for row, (_, choice) in zip(assigned, author_marks, strict=True):
        if not unchanged(row) or (grouped and choice):
            owner = row[0]
            dirty.add(owner)
    if not dirty:
        require(not author_s3, 'no changed triangle needs a local S3 choice')
        return document
    for record in expected.repeated_records:
        if record.packet in dirty:
            require(not record.unresolved_spans,
                    f'Repeated BMD command {record.packet}:{record.command} has unproven stream bounds')
    require(not dirty & document.uv_index_alias_nodes(), 'aliased BMD UV/index packet cannot be rebuilt')
    # Some commands need exact preservation even within a changed packet:
    # a hidden/repeated triangle may not exist in Blender at all. Never
    # infer its deletion. The grouped codec still requires opaque carry
    # for shared commands; the direct codec can validate explicit bindings.
    removed_shared = removable_shared_commands(
        bmd, dirty, old_faces, assigned, set(points.values()), expected.omitted_faces) if grouped else set()
    carry = defaultdict(set)
    hidden = {(i, ci) for i, ci, _ in expected.omitted_faces}
    rewritten_shared = {(row[0], row[2][0]) for row in assigned
                         if row[2] is not None and any(v in shared_edges for v in row[1])}
    if grouped:
        # A word decision does not authorize deleting another half of the
        # command. New topology still needs the ordinary independent proof.
        unresolved = {key[:2] for _, key, *_ in old_faces if key not in validated}
        rewritten_shared.update((row[0], row[2][0])
                                for row, (_, choice) in zip(assigned, author_marks, strict=True)
                                if choice and row[2] is not None
                                and (row[0], row[2][0]) not in unresolved)
        rewritten_shared.update(automatic_readers - unresolved)
    for owner in dirty:
        node = bmd.submeshes[owner]
        commands = bmd.get_commands(node)
        require(not grouped or not any(cmd.opaque for cmd in commands),
                f'node {owner}: opaque packet cannot be edited')
        for ci, cmd in enumerate(commands):
            if (cmd.opaque or len(set(cmd.indices)) != len(cmd.indices)
                    or (grouped and ((owner, ci) not in removed_shared | rewritten_shared
                                     or (owner, ci) in hidden)
                         and any(i < node.shared_verts for i in cmd.indices))):
                carry[owner].add(ci)
    for owner, ci, _ in expected.omitted_faces:
        if owner in dirty:
            require(ci in carry[owner], 'edited packet has unresolved source commands')
    repeated = {(record.packet, record.command) for record in expected.repeated_records}
    for row in assigned:
        owner, _, donor, _uv, _color, _hint, _order, _, _, _ = row
        if donor is not None and donor[0] in carry[owner]:
            if (owner, donor[0]) in repeated:
                require(unchanged(row), f'Repeated BMD command {owner}:{donor[0]} has a changed surviving half')
            require(unchanged(row), 'changed face depends on a shared or hidden source command')
    for _, key, *_ in old_faces:
        if key[:2] in repeated and key[1] in carry[key[0]]:
            require(key in validated, f'Repeated BMD command {key[0]}:{key[1]} has a missing surviving half')
    require(all(key in validated for _, key, *_ in old_faces if key[1] in carry[key[0]]),
            'removed face depends on a shared or hidden source command')
    edits, new_indices = {}, {}
    for owner in dirty:
        own = sorted(by_owner[owner], key=lambda row: (row[0] is None, row[0] if row[0] is not None else row[1]))
        new_indices[owner] = {v: i for i, (_, v, _) in enumerate(own)}
        position_edges = []
        if not grouped and not shared_edges:
            for i, (p, v, _) in enumerate(own):
                if p is not None or len(ancestry.get(v, ())) != 2:
                    continue
                sources = tuple(expected.vertex_sources[k-1] for k in ancestry[v])
                if len(set(sources)) == 2 and all(packet == owner for packet, _ in sources):
                    position_edges.append((i, tuple(index for _, index in sources)))
        edits[owner] = PacketEdit(tuple((p, xyz) for p, _, xyz in own), [],
                                  tuple(sorted(carry[owner])), tuple(position_edges))
    shared = {v: (edge[0][0], len(bmd.get_own_positions(bmd.submeshes[edge[0][0]]))
                  + new_indices[edge[0][0]][v]) for v, edge in shared_edges.items()}
    used_s3 = set()
    for row, (quad_id, is_flat), (poly_index, choice), zero_half in zip(
            assigned, quad_marks, author_marks, zero_halves, strict=True):
        owner, vertices, donor, raw_uv, raw_color, _hint, order, perimeter, explicit, copied = row
        if owner not in dirty:
            continue
        if donor is not None and donor[0] in carry[owner]:
            continue
        if choice:
            require(donor is not None and donor == old_face_keys[poly_index][1:]
                    and owner == old_face_keys[poly_index][0],
                    f'local S3 choice: face {poly_index} has no agreed source command')
            used_s3.add(poly_index)
        ids = new_indices[owner]
        refs = tuple(ids[v] if v in ids else shared.get(v, points.get(v)) for v in vertices)
        require(all(isinstance(ref, int) or ref in pools[owner] or v in shared
                    for v, ref in zip(vertices, refs)),
                'changed face references a point outside the physical prefix and own positions')
        requests = {}
        for i, (u, c) in enumerate(zip(raw_uv, raw_color)):
            # Blender initializes an entirely new color loop to transparent
            # black; BMD uses opaque black for that unset default.
            if c == (0., 0., 0., 0.) and order is None:
                c = (0., 0., 0., 1.)
            fan_size = native_fans.get(vertices[i])
            # Four float32 contributions can lose two representable steps below one.
            alpha_min = 1. - (2**-23 if fan_size == 4 else 2**-24)
            if (fan_size and _hint is not None
                    and all(rgba[3] == 1. for rgba in _hint[3])
                    and alpha_min <= c[3] <= 1. + 2**-23):
                c = (*c[:3], 1.)
            attribute_loop_request(requests, i, u, c)
        for row in requests.values():
            if row['max_rgb_quantization_error']:
                quantization.append(dict(owner=owner, max_rgb_quantization_error=row['max_rgb_quantization_error']))
        manual_edges = tuple((points[u], points[v]) for u, v in zip(perimeter, perimeter[1:]+perimeter[:1])
                             if u in points and v in points
                             and points[u][0] == points[v][0] == owner)
        proof = (direct_donors or {}).get(poly_index)
        replacement = proof[1] if proof and proof[0] == owner else ()
        edits[owner].triangles.append(Triangle(refs, raw_uv,
            tuple(row['rgb'] for row in requests.values()), donor, manual_edges, explicit,
            manual=bool(perimeter), copy_sources=copied, quad_id=quad_id, raw_flat=is_flat,
            author_s3=choice, native_edge_half=zero_half,
            replacement_face=(donor is not None
                              and len(mesh.polygons[poly_index].vertices) == 3
                              and replacement == (donor[0],)),
            replacement_commands=replacement if donor is None and len(replacement) > 1 else ()))
    require(used_s3 == author_s3.keys(), 'local S3 choice applies to a hidden or unchanged packet')
    edits = {o: PacketEdit(row.points, tuple(row.triangles), row.carry, row.position_edges)
             for o, row in edits.items()}
    single_native_move = (not topology_changed and not grouped
                          and len(bmd.submeshes) == 1 and not bmd.submeshes[0].bone_id
                          and not (expected.warnings or expected.omitted_faces or expected.repeated_records))
    fan_move = single_native_move and groups is None
    fixed_move = single_native_move and any(c.is_quad for c in bmd.get_commands(bmd.submeshes[0]))
    if (all(not (sm.C0 or sm.C4 or sm.shared_verts) for sm in bmd.submeshes[1:])
             and set(edits) == {0} and bmd.corner_encoding == 'i16_uv32'
             and bmd.submeshes[0].node_type_bone == 0x1000 and not bmd.submeshes[0].shared_verts
             and (topology_changed or fan_move or fixed_move) and not (choices or material_choices or author_s3)):
        from ..bmd import single_packet
        require(point_codes.layers(mesh,len(expected.vertex_sources)),
                'single packet requires the independent point provenance layers')
        require(not expected.warnings and not expected.omitted_faces and not expected.repeated_records,
                'single packet has unresolved or hidden source faces')
        if grouped:
            require(all(not item.value or old_faces[item.value-1][1] == old_face_keys[i]
                        for i,item in enumerate(face_id.data)),
                    'single grouped packet has contradictory face provenance')
        anchors = tuple(mesh.polygons[t.polygon_index].vertices[0] == t.vertices[0] for t in triangles)
        result = single_packet.reconstruct(bmd, document, edits[0], anchors, quantization,
                                           fixed_move=fixed_move, fan_move=fan_move)
        if result is not None:
            return result
    prefix_fallback = (
            not grouped and groups is not None and len(edits) == 1
            and any(grouped_rebuild.exact_tag_partition(bmd, owner)
                    and len(edit.points) > bmd.submeshes[owner].C4
                    and (sum(old is None for old, _ in edit.points) != 3
                         or len(edit.points) - bmd.submeshes[owner].C4 not in (2, 3))
                    and any(old is None for old, _ in edit.points)
                    for owner, edit in edits.items())
            and any(n.C0 and n.node_type_bone & ~0xfff != 0x1000
                    for n in bmd.submeshes))
    def bound_rebuild():
        return isolated.verify(grouped_rebuild.reconstruct(
             bmd, document, edits, quantization, shared_edges={shared[v]: edge for v, edge in shared_edges.items()},
             automatic_s3=automatic_s3, fixed_repeated_move=bound_repeated_move,
              fixed_direct_move=review_direct_readers, extended_growth=extended_growth,
             ancestry={
                 (owner, len(bmd.get_own_positions(bmd.submeshes[owner])) + idx):
                     tuple(expected.vertex_sources[k-1] for k in ancestry[v])
                 for owner, rows in new_indices.items() for v, idx in rows.items()
                 if v in ancestry and v not in points}))

    def review_readers():
        return prepare_export(obj, bmd, document, expected, attribute_loop_request,
                              pivots=pivots, groups=groups, review_direct_readers=True,
                              extended_growth=extended_growth)

    can_review_readers = (
        not grouped and automatic_s3 and not topology_changed and not review_direct_readers
        and not (expected.warnings or expected.omitted_faces or expected.repeated_records
                 or choices or material_choices))

    if grouped or shared_edges or prefix_fallback or author_s3 or bound_repeated_move or review_direct_readers:
        return bound_rebuild()
    try:
        result = reconstruct(bmd, document, edits, quantization, extended_growth=extended_growth)
    except MixedWordNeedsBinding:
        if not automatic_s3:
            raise
        try:
            return bound_rebuild()
        except grouped_rebuild.InheritedMovementNeedsReview:
            if not can_review_readers:
                raise
            return review_readers()
    except ValueError as error:
        # A changed numeric scratch slot is not necessarily a changed shared
        # position. For a growing producer, bind all raw reader lanes to their
        # original owner tokens and let the prefix compiler verify the remaps
        # and producer prerequisites before the direct writer serializes them.
        bound_growth = (isinstance(error, ScratchReadConflict) and groups is not None
            and len(edits) == 1 and any(
                len(edit.points) > bmd.submeshes[owner].C4
                and any(old is None for old, _ in edit.points)
                for owner, edit in edits.items()))
        certified_growth = bound_growth and any(grouped_rebuild.exact_tag_partition(bmd, owner) for owner in edits)
        private_rim_growth = extended_growth and bound_growth and any(
            raw_rebuild.rigid_replacement_growth(node, raw_rebuild._packet(bmd, node), edit)
            for owner, edit in edits.items() if (node := bmd.submeshes[owner]).C4
        )
        existing_fallback = (explicit_private_growth(bmd, edits) or private_movement(bmd, edits)
                             or certified_growth or private_rim_growth)
        if bmd.corner_encoding != 'i16_uv32' or not (
                existing_fallback or (extended_growth and bound_growth)):
            raise
        try:
            result = grouped_rebuild.reconstruct(bmd, document, edits, quantization,
                preserve_direct_interference=bound_growth and not existing_fallback,
                extended_growth=extended_growth)
        except grouped_rebuild.InheritedMovementNeedsReview:
            if not can_review_readers:
                raise
            return review_readers()
    return isolated.verify(result)
