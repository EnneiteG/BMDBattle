"""Guide and verify an edit on the standard static FED door import."""
from pathlib import Path
import struct

from ..bmd import fed_lock as j4
from ..bmd.fed_lock import require
from ..bmd.geometry import build_mesh_data
from ..bmd.parser import BMDFile
from .uv_values import BLENDER_UVS, SOURCE_V, game_uv
from .model_axes import world_to_game

try:
    import bpy
    import bmesh
    from mathutils import Matrix
except ImportError:
    bpy = None


POINTS = ('bmd_owner', 'bmd_position')
FACES = ('bmd_submesh', 'bmd_face', 'bmd_triangle')
TARGET = ((j4.OWNER, j4.COMMAND, 0), (j4.OWNER, j4.COMMAND, 1))
CENTER = (j4.OWNER, -1)
EDITED = 'bmd_fed_lock_j4_uv_accepted'


def _f32(values):
    return struct.pack(f'<{len(values)}f', *values)


def _display(source, xyz):
    return tuple(v/511 + pivot for v, pivot in zip(xyz, source.pivot))


def _display_color(raw):
    return tuple(c/255 for c in raw[:3]) + (1.0,)


def _keys(mesh, names, domain):
    attributes = [mesh.attributes.get(n) for n in names]
    for name, attribute in zip(names, attributes):
        require(attribute is not None and attribute.domain == domain and attribute.data_type == 'INT',
                f'J4: source provenance lost ({name}, {domain} INT required)')
    return list(zip(*([v.value for v in a.data] for a in attributes)))


def _rotate(row, key):
    i = next((i for i, corner in enumerate(row) if corner[0] == key), None)
    require(i is not None, 'J4: triangle corner provenance lost')
    return row[i:] + row[:i]


def inspect(context, obj, bmd, *, edited):
    """Check the base mesh against the source, never against an earlier UI snapshot."""
    require(context.mode == 'OBJECT' and obj is not None and obj.type == 'MESH',
            'J4: select the static BMD mesh in Object Mode')
    require(obj.get('bmd_source_sha256') == j4.SOURCE_SHA and obj.get('bmd_source_path'),
            'J4: source provenance lost (original path and hash required)')
    source = j4.LockSource(bmd)
    expected = build_mesh_data(bmd)
    mesh = obj.data
    root = obj.get('bmd_model_root')
    require(obj.parent == root and (root is None or (
                root.type == 'EMPTY' and not (root.parent or root.constraints or root.animation_data))),
            'J4: keep the original model parent')
    require(not (obj.modifiers or obj.constraints or obj.animation_data
                 or obj.get('bmd_armature') or mesh.shape_keys or mesh.animation_data),
            'J4: use a static mesh without modifiers, constraints, animation or shape keys')
    context.view_layer.update()
    basis = world_to_game().transposed() if root else Matrix.Identity(4)
    require(all(m == Matrix.Identity(4) for m in (obj.matrix_basis, obj.matrix_parent_inverse))
            and all(abs(obj.matrix_world[i][j] - basis[i][j]) < 1e-7 for i in range(4) for j in range(4)),
            'J4: object transforms must stay at identity')
    require(not mesh.has_custom_normals and not any(p.use_smooth for p in mesh.polygons),
            'J4: custom normals or smooth shading are unsupported')
    require(not expected.warnings, 'J4: ambiguous source geometry')
    require(len(mesh.materials) == len(expected.material_textures)
            and all(m is not None and m.get('bmd_texture_name') == name
                    for m, name in zip(mesh.materials, expected.material_textures))
            and all(slot.link == 'DATA' for slot in obj.material_slots), 'J4: material binding changed')
    uv = mesh.uv_layers.get('BMD_UV')
    colors = mesh.color_attributes.get('BMD_Color')
    require(uv is not None and colors is not None and colors.domain == 'CORNER'
            and colors.data_type == 'FLOAT_COLOR', 'J4: source provenance lost (BMD_UV or BMD_Color)')
    # Ignore Blender-owned selection/storage attributes, not extra authored layers.
    from .rebuild import POINT_ID, FACE_ID, point_codes
    code_layers = point_codes.layers(mesh, len(expected.vertex_sources))
    if code_layers:
        point_codes.checked(mesh, expected, mesh.attributes.get(FACE_ID), aligned=not edited)
    for name, domain in ((POINT_ID, 'POINT'), (FACE_ID, 'FACE')):
        if mesh.attributes.get(name) is not None:
            _keys(mesh, (name,), domain)
    extra = {a.name for a in mesh.attributes if not a.is_internal} - {
        *POINTS, *FACES, POINT_ID, FACE_ID, *(a.name for a in code_layers),
        'position', 'material_index', 'sharp_face', 'BMD_UV', 'BMD_Color', SOURCE_V,
    }
    require(len(mesh.uv_layers) == 1 and not extra, f'J4: unexpected authored attributes {sorted(extra)}')
    point_keys = _keys(mesh, POINTS, 'POINT')
    face_keys = _keys(mesh, FACES, 'FACE')
    position_by_key = dict(zip(expected.vertex_sources, expected.vertices))
    wanted = set(position_by_key) | ({CENTER} if edited else set())
    require(len(point_keys) == len(wanted) and set(point_keys) == wanted,
            'J4: vertex provenance lost, duplicated or outside the locked fan')

    groups = {i: set() for i in range(len(expected.submesh_names))}
    original_faces = {}
    for face, key, texture, corners, rgba in zip(expected.faces, expected.face_sources,
            expected.face_material_indices, expected.face_uvs, expected.face_colors):
        groups[key[0]].update(face)
        original_faces[key] = (texture, tuple((expected.vertex_sources[v], _f32(t), _f32(c))
                                              for v, t, c in zip(face, corners, rgba)))
    memberships = {key: [] for key in position_by_key}
    group_names = []
    for i, vertices in groups.items():
        if vertices:
            for index in vertices:
                memberships[expected.vertex_sources[index]].append((len(group_names), 1.0))
            group_names.append(expected.submesh_names[i])
    require(tuple(g.name for g in obj.vertex_groups) == tuple(group_names), 'J4: vertex groups changed')
    memberships[CENTER] = [(group_names.index('lock'), 1.)]
    center_vertex = None
    for key, vertex in zip(point_keys, mesh.vertices):
        require([(g.group, g.weight) for g in vertex.groups] == memberships[key], 'J4: vertex weights changed')
        if key == CENTER:
            center_vertex = vertex
        else:
            region = 'shared prefix' if key in j4.PREFIX else 'authored'
            require(_f32(vertex.co) == _f32(position_by_key[key]),
                    f'J4: {region} position modified: {key}')
    xyz = None
    if edited:
        xyz = next((p for p in j4.OUTPUT_SHA if _f32(center_vertex.co) == _f32(_display(source, p))), None)
        if xyz is None:
            co = tuple((v-p)*511 for v, p in zip(center_vertex.co, source.pivot))
            integral = all(-512 <= v <= 511 for v in co) and (
                _f32(center_vertex.co) == _f32(_display(source, tuple(round(v) for v in co))))
            require(integral, f'J4: center is not representable as exact signed10: {co}')
            raise ValueError('J4: only the plane (z11) and inset (z12) centers are supported')
    material = original_faces[TARGET[0]][0]
    preserved = {k: v for k, v in original_faces.items() if not edited or k not in TARGET}
    generated = {}
    observed = {}
    for polygon, key in zip(mesh.polygons, face_keys):
        require(polygon.loop_total == 3, 'J4: only the four traced triangles may replace the lock quad')
        require(key not in observed, 'J4: duplicated face provenance')
        observed[key] = polygon.index
        row = tuple((point_keys[mesh.loops[i].vertex_index], _f32(game_uv(uv, i)), _f32(colors.data[i].color))
                    for i in polygon.loop_indices)
        if edited and key[:2] == (j4.OWNER, -1):
            radial, a, b = _rotate(row, CENTER)
            cu, cc = source.center_corner(xyz)
            require(radial == (CENTER, cu, _f32(_display_color(cc))), 'J4: center UV/RGB/alpha changed')
            edge = (a[0][1], b[0][1])
            require(a[0][0] == b[0][0] == j4.OWNER and key[2] in range(4)
                    and edge == j4.FAN[key[2]], 'J4: wrong submesh or generated face orientation/provenance')
            require(polygon.material_index == material and all(
                (uv_raw, rgb) == (source.corners[point[1]][0],
                                  _f32(_display_color(source.corners[point[1]][1])))
                for point, uv_raw, rgb in (a, b)), 'J4: fan border UV/RGB or material changed')
            generated[key[2]] = edge
        else:
            require(key in preserved, f'J4: wrong submesh or lost face provenance: {key}')
            pm, pr = preserved[key]
            require(polygon.material_index == pm and _rotate(row, pr[0][0]) == pr,
                    f'J4: authored orientation, UV/RGB or material changed: {key}')
    require(set(observed) == set(preserved) | ({(j4.OWNER, -1, i) for i in range(4)} if edited else set()),
            'J4: wrong submesh or incomplete fan (entry 8, command 2 required)')
    for owner in groups:
        order = [key[1:] for key in observed if key[0] == owner and key in preserved]
        require(order == sorted(order), 'J4: authored face order changed')
    face_edges = {tuple(sorted(e)) for p in mesh.polygons for e in p.edge_keys}
    require(len(mesh.edges) == len(face_edges) and
            {tuple(sorted(e.vertices)) for e in mesh.edges} == face_edges, 'J4: loose or duplicated edges')
    return source, observed, material, xyz, center_vertex, tuple(generated[i] for i in sorted(generated))


def prepare_export(context, obj, bmd, document):
    source, _, _, xyz, _, fan = inspect(context, obj, bmd, edited=True)
    require(obj.get(EDITED) == 1, 'J4: use the guided edit to accept bounded, non-identical UV interpolation')
    return j4.LockExport(document, source.build(xyz, fan), xyz)


def _source(context):
    obj = context.active_object
    require(obj is not None and obj.type == 'MESH' and obj.get('bmd_source_path')
            and obj.get('bmd_source_sha256') == j4.SOURCE_SHA,
            'J4: select an exact original static FED door import')
    return obj, BMDFile(Path(obj['bmd_source_path']))


def select_quad(context):
    obj, bmd = _source(context)
    _, faces, _, _, _, _ = inspect(context, obj, bmd, edited=False)
    selected = {faces[k] for k in TARGET}
    for p in obj.data.polygons:
        p.select = p.index in selected
    obj.data.update()


def subdivide(context, *, accept_bounded_uv):
    require(accept_bounded_uv is True, 'J4: explicitly accept bounded, non-identical UV interpolation')
    obj, bmd = _source(context)
    source, observed, material, _, _, _ = inspect(context, obj, bmd, edited=False)
    mesh = obj.data
    indices = [observed[k] for k in TARGET]
    require({p.index for p in mesh.polygons if p.select} == set(indices),
            'J4: wrong submesh or selection; choose both triangles of entry 8 lock, command 2')
    require(mesh.users == 1, 'J4: use a single-user mesh for the guided edit')
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.faces.ensure_lookup_table()
        faces = [bm.faces[i] for i in indices]
        diagonal, = set(faces[0].edges) & set(faces[1].edges)
        uv = bm.loops.layers.uv['BMD_UV']
        bottom_left = mesh.get(BLENDER_UVS)
        source_v = bm.loops.layers.float.get(SOURCE_V)
        color = bm.loops.layers.float_color['BMD_Color']
        owner, position = (bm.verts.layers.int[n] for n in POINTS)
        provenance = [bm.faces.layers.int[n] for n in FACES]
        verts = {v[position]: v for f in faces for v in f.verts}
        for f in faces:
            bm.faces.remove(f)
        if not diagonal.link_faces:
            bm.edges.remove(diagonal)
        center = bm.verts.new(_display(source, j4.FLAT))
        center[owner], center[position] = CENTER
        center[bm.verts.layers.deform.verify()][obj.vertex_groups['lock'].index] = 1.
        cu, cc = source.center_corner(j4.FLAT)
        for i, (a, b) in enumerate(j4.FAN):
            face = bm.faces.new((verts[a], verts[b], center))
            for layer, item in zip(provenance, (j4.OWNER, -1, i)):
                face[layer] = item
            face.material_index = material
            for loop, (raw_uv, rgba) in zip(face.loops, (source.corners[a], source.corners[b], (cu, cc))):
                u, v = struct.unpack('<2f', raw_uv)
                loop[uv].uv = (u, 1.0 - v) if bottom_left else (u, v)
                if source_v is not None:
                    loop[source_v] = v
                loop[color][:] = _display_color(rgba)
        bm.normal_update()
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()
    obj[EDITED] = 1


def inset(context):
    obj, bmd = _source(context)
    source, _, _, xyz, center, _ = inspect(context, obj, bmd, edited=True)
    require(obj.get(EDITED) == 1 and xyz == j4.FLAT, 'J4: start with the guided planar subdivision')
    center.co = _display(source, j4.INWARD)
    obj.data.update()


if bpy is not None:
    class _LockEdit:
        bl_options = {'REGISTER', 'UNDO'}

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return (context.mode == 'OBJECT' and obj is not None and obj.type == 'MESH'
                    and obj.get('bmd_source_sha256') == j4.SOURCE_SHA and not obj.get('bmd_armature'))

        def execute(self, context):
            try:
                self.edit(context)
            except (OSError, ValueError, struct.error) as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            return {'FINISHED'}

    class BMDBATTLE_OT_fed_lock_select(_LockEdit, bpy.types.Operator):
        bl_idname = 'bmdbattle.fed_lock_select'
        bl_label = 'FED Lock: Select Quad'
        edit = staticmethod(select_quad)

    class BMDBATTLE_OT_fed_lock_subdivide(_LockEdit, bpy.types.Operator):
        bl_idname = 'bmdbattle.fed_lock_subdivide'
        bl_label = 'FED Lock: Subdivide Quad'
        accept_bounded_uv: bpy.props.BoolProperty(
            name='Accept bounded UV interpolation (not identical)', default=False,
            options={'SKIP_SAVE'})

        def invoke(self, context, _event):
            self.accept_bounded_uv = False
            return context.window_manager.invoke_props_dialog(self, width=460)

        def draw(self, _context):
            self.layout.prop(self, 'accept_bounded_uv')

        def edit(self, context):
            subdivide(context, accept_bounded_uv=self.accept_bounded_uv)

    class BMDBATTLE_OT_fed_lock_inset(_LockEdit, bpy.types.Operator):
        bl_idname = 'bmdbattle.fed_lock_inset'
        bl_label = 'FED Lock: Inset Center to Z12'
        edit = staticmethod(inset)

    classes = (BMDBATTLE_OT_fed_lock_select, BMDBATTLE_OT_fed_lock_subdivide, BMDBATTLE_OT_fed_lock_inset)
else:
    classes = ()


def draw(layout, context):
    if classes and classes[0].poll(context):
        if context.active_object.get(EDITED):
            layout.operator('bmdbattle.fed_lock_inset')
        else:
            layout.operator('bmdbattle.fed_lock_select')
            layout.operator('bmdbattle.fed_lock_subdivide')


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
