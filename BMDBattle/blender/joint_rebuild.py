"""Rebuild several converted direct render packets using their authored corners."""
from collections import defaultdict
from math import floor, ceil, isfinite

from ..bmd.direct_prefix import DirectDocument
from ..bmd.grouped_prefix import OwnedWord, source_bindings
from ..bmd.rebuild import packed_position, require
from ..bmd.writer import packed_xyz
from . import corner_source, face_material, point_codes, s3_choice
from .uv_values import game_uv, same_uv
from .vertex_delete import _edges, _f32, _keys
from ..bmd.joint_records import serialize_edits


def build(obj, bmd, document, expected, attribute_request, pivots, groups):
    """Keep prefix identities even when Blender replaced their actual vertices.

    An oriented face donor and exact preserved corner samples can identify a
    replacement without locating or welding by XYZ. Only the weight determines
    the producer of a completely new position; donor metadata selects its
    reader. Both proofs are checked against the native prefix schedule.
    """
    mesh = obj.data
    require(pivots is not None and groups and bmd.position_count_mode == 'direct'
            and bmd.corner_encoding == 'i16_uv32', 'joint reconstruction needs a converted direct rig')
    require(not obj.constraints and not any(k in obj for k in (
        corner_source.CHOICES, face_material.CHOICES, s3_choice.CHOICES)),
        'joint reconstruction cannot combine explicit source choices or constraints')
    from .articulation import bone_name
    rig = obj['bmd_armature']
    for i, node in enumerate(bmd.submeshes):
        bone = rig.data.bones[bone_name(i, node)]
        require(bone.get('bmd_submesh') == i and bone.get('bmd_joint_id') == node.bone_id
                and bone.get('bmd_node_word') == node.node_type_bone
                and tuple(bone.get('bmd_translation', ())) == node.bone_pos,
                f'{node.name}: native node role or attachment changed')
    faces = mesh.attributes.get('bmd_source_face')
    points = mesh.attributes.get('bmd_source_point')
    require(faces is not None and points is not None, 'joint reconstruction needs source provenance')
    old_keys = _keys(mesh, mesh.polygons, 'FACE', ('bmd_submesh', 'bmd_face', 'bmd_triangle'))
    legacy = _keys(mesh, mesh.vertices, 'POINT', ('bmd_owner', 'bmd_position'))
    marks = point_codes.checked(mesh, expected, faces)
    if marks is None:
        marks = tuple(p.value for p in points.data)
    uv = mesh.uv_layers.get('BMD_UV')
    rgb = mesh.color_attributes.get('BMD_Color')
    require(uv is not None and rgb is not None and rgb.domain == 'CORNER'
            and rgb.data_type == 'FLOAT_COLOR', 'Missing original BMD_UV / BMD_Color')
    bone_by_group = {group: owner for owner, group in groups.items()}
    owners, tokens = {}, {}
    for v, mark, supplied in zip(mesh.vertices, marks, legacy, strict=True):
        hits = [(bone_by_group[g.group], g.weight) for g in v.groups if g.weight and g.group in bone_by_group]
        require(len(hits) == 1 and hits[0][1] == 1., f'point {v.index} needs one rigid weight1')
        owners[v.index] = hits[0][0]
        if mark:
            require(0 < mark <= len(expected.vertex_sources) and expected.vertex_sources[mark-1] == supplied
                    and supplied[0] == owners[v.index], f'point {v.index} has conflicting source identity')
            tokens[v.index] = supplied
    require(len(set(tokens.values())) == len(tokens), 'copied point provenance is ambiguous')
    require({frozenset(e.vertices) for e in mesh.edges} == _edges(tuple(f.vertices) for f in mesh.polygons),
            'joint reconstruction cannot encode loose edges')

    mesh.calc_loop_triangles()
    rows = defaultdict(list)
    candidates = {}
    seen = set()
    dirty = set()
    for tri in mesh.loop_triangles:
        face = tri.polygon_index
        hint = faces.data[face].value - 1
        require(0 <= hint < len(expected.faces) and expected.face_sources[hint] == old_keys[face],
                f'face {face} has no corroborated packet and corner donor')
        owner, ci, half = old_keys[face]
        vertices = tuple(tri.vertices)
        material = expected.face_material_indices[hint]
        require(tri.material_index == material and mesh.materials[material] is not None
                and mesh.materials[material].get('bmd_texture_name') == expected.material_textures[material],
                f'face {face} changes native material or texture association')
        original = tuple(expected.vertex_sources[i] for i in expected.faces[hint])
        samples = tuple((game_uv(uv, l), tuple(rgb.data[l].color)) for l in tri.loops)
        old_samples = tuple(zip(expected.face_uvs[hint], expected.face_colors[hint], strict=True))
        for i, v in enumerate(vertices):
            if v in tokens:
                continue
            u, color = samples[i]
            local = {t for t, (su, sc) in zip(original, old_samples, strict=True)
                     if t[0] == owners[v] and same_uv(u, su) and _f32(color) == _f32(sc)}
            if local:
                candidates.setdefault(v, local.copy()).intersection_update(local)
        if (hint in seen or not any(tuple(tokens.get(v) for v in vertices) == original[i:]+original[:i]
                                    for i in range(3))):
            dirty.add(owner)
        else:
            start = original.index(tokens[vertices[0]])
            if any(not same_uv(u, old_samples[(start+i)%3][0])
                   or _f32(c) != _f32(old_samples[(start+i)%3][1])
                   or _f32(mesh.vertices[v].co) != _f32(expected.vertices[expected.faces[hint][(start+i)%3]])
                   for i, (v, (u,c)) in enumerate(zip(vertices, samples, strict=True))):
                dirty.add(owner)
        rows[owner].append((ci, half, vertices, original, samples))
        seen.add(hint)
    dirty.update(owner for hint, (owner, _, _) in enumerate(expected.face_sources) if hint not in seen)
    require(len(dirty) >= 2, 'joint reconstruction requires edits in multiple packets')

    old_tokens = set(tokens.values())
    for v, options in candidates.items():
        require(len(options) == 1 and not (options & old_tokens),
                f'point {v} has ambiguous replacement corner evidence')
        tokens[v], = options
        old_tokens.add(tokens[v])
    require(old_tokens == set(expected.vertex_sources),
            'a native point has neither a retained vertex nor a unique author replacement')

    physical = DirectDocument(bmd)
    bindings, prefixes = source_bindings(physical)
    require(not dirty & (physical.protected | document.uv_index_alias_nodes()),
            'joint reconstruction would modify a protected or shared stream')
    positions = {i: list(p.positions) for i, p in bindings.items()}
    visible = {v for rows_ in rows.values() for _, _, vertices, _, _ in rows_ for v in vertices}
    coords = {v.index: tuple(v.co) for v in mesh.vertices}
    loss = []
    for v in mesh.vertices:
        owner = owners[v.index]
        token = tokens.get(v.index)
        require(token is not None or owner in dirty, 'a new point has no changed producer packet')
        base = tuple((x-p)*511 for x,p in zip(coords[v.index], pivots[owner]))
        require(all(map(isfinite, base)), 'nonfinite position')
        xyz = tuple(floor(x+.5) if x >= 0 else ceil(x-.5) for x in base)
        require(all(-512 <= x <= 511 for x in xyz), 'Position exceeds packed [-512,511] range')
        words = positions[owner]
        if token is None:
            token = tokens[v.index] = (owner, len(words))
            words.append(OwnedWord(token, packed_position(xyz)))
        else:
            old = words[token[1]].word
            word = packed_position(xyz, old & 0xc0000000)
            require(word == old or (owner in dirty and v.index in visible),
                    'a moved loose point lacks an authored render face')
            words[token[1]] = OwnedWord(token, word)
        loss.append(dict(owner=owner, position=token[1], encoded_packed=xyz,
                         max_error_packed_units=max(abs(a-b) for a,b in zip(base, xyz))))

    return serialize_edits(bmd, document, physical, bindings, prefixes, rows, dirty,
                           positions, tokens, coords, pivots, attribute_request,
                           loss, expected.omitted_faces)
