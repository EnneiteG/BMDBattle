"""Export rigid geometry with humanoid or reference-derived native roles."""
import math
from collections import defaultdict

from ..bmd import authored_articulated
from ..bmd.rebuild import Triangle
from .articulation import bone_name
from .bone_basis import SCHEMA as BASIS_SCHEMA, rest_basis
from .reference_armature import SCHEMA


# The shared Jedi humanoid channel roles, not per-file bone table ordinals.
HUMANOID_ROLES = {
    'pelvis': 0x1000,
    'rt_upperleg': 0x1001, 'rt_lowerleg': 0x1002, 'rt_foot': 0x1003,
    'lf_upperleg': 0x1004, 'lf_lowerleg': 0x1005, 'lf_foot': 0x1006,
    'torso': 0x1007, 'head': 0x1008,
    'rt_upperarm': 0x1009, 'rt_lowerarm': 0x100a, 'rt_hand': 0x100b, 'weapon1': 0x100c,
    'lf_upperarm': 0x100d, 'lf_lowerarm': 0x100e, 'lf_hand': 0x100f, 'neck': 0x1010,
    'v_weapon2': 0x2011, 'v_coll1': 0x2012, 'v_coll2': 0x2013,
    's_bk_head': 0x8008,
}


def _rig(obj):
    modifier, *other = obj.modifiers
    if (other or modifier.type != 'ARMATURE' or modifier.object is None
            or modifier.object.type != 'ARMATURE' or not modifier.use_vertex_groups
            or modifier.use_bone_envelopes or modifier.use_deform_preserve_volume
            or modifier.vertex_group or obj.data.shape_keys):
        raise ValueError('Articulated BMD needs one armature modifier using unmasked vertex groups')
    return modifier.object


def _grid(coord):
    rel = tuple(x*511 for x in coord)
    if not all(map(math.isfinite, rel)):
        raise ValueError('BMD coordinates must be finite')
    rounded = tuple(math.floor(x+.5) if x >= 0 else math.ceil(x-.5) for x in rel)
    return rounded, max(abs(a-b) for a, b in zip(rel, rounded, strict=True))


def _hierarchy(rig, matrix, bmd):
    authored_bones = {}
    reference = rig.get(SCHEMA) == 1
    if reference and len(rig.data.bones) != rig.get('bmd_reference_node_count'):
        raise ValueError('Conserver tous les os et attaches de l’armature de référence.')
    if bmd is not None:
        authored_bones = {bone_name(i, n): n for i, n in enumerate(bmd.submeshes)}
        if set(authored_bones) != {b.name for b in rig.data.bones}:
            raise ValueError('The reimported armature must retain its bone roles')
        for i, name in enumerate(authored_bones):
            parent = bmd.parent_by_index.get(i)
            actual = rig.data.bones[name].parent
            expected = bone_name(parent, bmd.submeshes[parent]) if parent is not None else None
            if (actual.name if actual else None) != expected:
                raise ValueError('The reimported armature must retain its native parentage')
    roots = [bone for bone in rig.data.bones if bone.parent is None]
    if len(roots) != 1:
        raise ValueError('Articulated BMD needs one root bone')
    joints, pivots, by_name, errors = [], [], {}, []

    def visit(bone, parent):
        node = authored_bones.get(bone.name)
        if node is not None:
            name, word = node.name, node.node_type_bone
        elif reference:
            name, word = bone.get('bmd_native_name'), bone.get('bmd_node_word')
            expected_parent = parent if parent is not None else -1
            if (bone.get('bmd_submesh') != len(joints)
                    or bone.get('bmd_native_parent') != expected_parent):
                raise ValueError(f'{bone.name} : conserver l’ordre et la parenté des rôles natifs.')
        else:
            name, word = bone.name, HUMANOID_ROLES.get(bone.name)
        if not isinstance(name, str) or not isinstance(word, int):
            raise ValueError(f'Bone {name}: use a game animation role name')
        if rig.get(BASIS_SCHEMA):
            # Authoring can move connected pivots and thus re-aim the bones.
            # Keep checking the actual basis; the writer encodes only heads.
            rest_basis(rig, bone)
        elif reference or node is not None:
            rest_basis(rig, bone, fixed=True)
        pivot, error = _grid(matrix @ bone.head_local)
        base = pivots[parent] if parent is not None else (0, 0, 0)
        offset = tuple(a-b for a, b in zip(pivot, base, strict=True))
        if parent is None:
            if any(pivot):
                raise ValueError(f'{name}: le pivot racine ID0 doit rester à l’origine du modèle')
            if node is not None:
                offset = node.bone_pos
            elif reference:
                offset = tuple(bone['bmd_translation'])
        if any(not -32768 <= n <= 32767 for n in offset):
            raise ValueError(f'{name}: pivot outside the BMD translation grid')
        i = len(joints)
        by_name[bone.name] = i
        joints.append(authored_articulated.Joint(name, word, parent, offset))
        pivots.append(pivot)
        errors.append({'bone': name, 'max_error_packed_units': error})
        for child in bone.children:
            visit(child, i)

    visit(roots[0], None)
    return tuple(joints), by_name, errors


def build(obj, attribute_loop_request, *, bmd=None, origin=None, texture_plan=None):
    from mathutils import Matrix

    if not obj.modifiers:
        raise ValueError('Select the mesh linked to the armature before exporting')
    rig = _rig(obj)
    if origin is None and rig.get(SCHEMA) != 1:
        world_to_game = Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, 0), (0, 0, 0, 1)))
        bone_matrix = world_to_game @ rig.matrix_world
        mesh_matrix = world_to_game @ obj.matrix_world
    else:
        if origin is not None and (rig != obj.get('bmd_armature')
                                   or rig.get('bmd_source_sha256') != origin.source_sha256):
            raise ValueError('Articulated BMD has a different armature from the reimported source')
        bone_matrix = Matrix.Identity(4)
        try:
            mesh_matrix = rig.matrix_world.inverted() @ obj.matrix_world
        except ValueError:
            raise ValueError('The BMD armature transform is singular') from None
    joints, names, errors = _hierarchy(rig, bone_matrix, bmd)
    groups = {g.index: names[g.name] for g in obj.vertex_groups
              if g.name in names and rig.data.bones[g.name].use_deform}

    mesh = obj.data
    mesh.calc_loop_triangles()
    if any(edge.is_loose for edge in mesh.edges):
        raise ValueError('Articulated BMD requires faces; remove loose edges')
    points, owners, incompatible = [], [], []
    for vertex in mesh.vertices:
        influences = [(groups[g.group], g.weight) for g in vertex.groups
                      if g.group in groups and g.weight > 0]
        if len(influences) != 1 or influences[0][1] != 1:
            details = ', '.join(f'{joints[j].name}={weight:.8g}' for j, weight in influences) or 'none'
            incompatible.append(f'{vertex.index} ({details})')
            continue
        owners.append(influences[0][0])
        xyz, error = _grid(mesh_matrix @ vertex.co)
        points.append(xyz)
        errors.append({'position': vertex.index, 'encoded_packed': xyz, 'max_error_packed_units': error})
    if incompatible:
        suffix = ' …' if len(incompatible) > 16 else ''
        raise ValueError('Articulated BMD needs one bone at weight 1 per vertex; no weight reduction. '
                         f'{len(incompatible)} incompatible point(s): ' + '; '.join(incompatible[:16]) + suffix)

    uv = mesh.uv_layers.get('BMD_UV') or mesh.uv_layers.active
    colors = mesh.color_attributes.get('BMD_Color') or mesh.color_attributes.active_color
    if colors is not None and (colors.domain not in ('POINT', 'CORNER')
                               or colors.data_type not in ('FLOAT_COLOR', 'BYTE_COLOR')):
        raise ValueError('BMD vertex colors must use a point or face-corner color attribute')
    requests, textures, triangles = {}, [], []
    for tri in mesh.loop_triangles:
        material = obj.material_slots[tri.material_index].material if tri.material_index < len(obj.material_slots) else None
        texture = material.get('bmd_texture_name', '') if material is not None else ''
        if not isinstance(texture, str):
            raise ValueError('BMD texture binding must be a filename')
        if texture_plan is not None:
            texture = texture_plan.binding(material, texture)
            if uv is None:
                raise ValueError('Ajouter une carte UV au maillage avant l’export du mod.')
        diffuse = tuple(material.diffuse_color) if material is not None else (1.0, 1.0, 1.0, 1.0)
        for loop, point in zip(tri.loops, tri.vertices, strict=True):
            if loop in requests:
                continue
            rgba = (tuple(colors.data[point if colors.domain == 'POINT' else loop].color)
                    if colors is not None else diffuse)
            coords = (texture_plan.uv(uv, loop) if texture_plan is not None
                      else tuple(uv.data[loop].uv) if uv is not None else (0.0, 0.0))
            attribute_loop_request(requests, loop, coords, rgba)
        rows = [requests[loop] for loop in tri.loops]
        triangles.append(Triangle(tuple(tri.vertices), tuple(r['uv'] for r in rows),
                                  tuple(r['rgb'] for r in rows)))
        textures.append(texture)
    if not triangles:
        raise ValueError('Articulated BMD requires a surface')
    if texture_plan is not None:
        packets = defaultdict(list)
        for i, triangle in enumerate(triangles):
            packets[max(owners[point] for point in triangle.points)].append(i)
        for indexes in packets.values():
            references = [textures[i] for i in indexes]
            if len(set(references)) > 1:
                reference, mapped = texture_plan.compose([triangles[i] for i in indexes], references)
                for i, triangle in zip(indexes, mapped, strict=True):
                    textures[i], triangles[i] = reference, triangle
    errors.append({'max_rgb_quantization_error': max(r['max_rgb_quantization_error'] for r in requests.values())})
    return authored_articulated.build(joints, points, owners, triangles, textures,
                                     origin=origin, quantization=errors)
