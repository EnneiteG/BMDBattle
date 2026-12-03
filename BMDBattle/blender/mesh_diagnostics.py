"""Locate rigid-binding and position-grid issues on the unevaluated author mesh."""

from math import atan2, degrees, hypot, isfinite
from struct import error as StructError

from . import authored_articulated, export_bmd, grid_preview
from .translations import text
from ..bmd import authored_articulated as rig_writer
from ..bmd.authored_static import is_authored as is_authored_static
from ..bmd.geometry import build_mesh_data
from ..bmd.parser import BMDFile
from ..cad.pose import rest_transforms

bpy = export_bmd.bpy
GRID = grid_preview.GRID


def inspect_weights(obj):
    """Return all unsupported Blender bindings with their original weight values."""
    modifiers = [m for m in obj.modifiers if m.type == 'ARMATURE']
    if not modifiers:
        raise ValueError('Sélectionnez un maillage lié à une armature.')
    mod, *others = modifiers
    rig = mod.object
    if (others or rig is None or not mod.use_vertex_groups or mod.use_bone_envelopes
            or mod.vertex_group or mod.use_deform_preserve_volume):
        raise ValueError('Diagnostic : une armature avec groupes non masqués, sans enveloppes ni volume préservé.')
    names = {g.index: g.name for g in obj.vertex_groups
             if (bone := rig.data.bones.get(g.name)) is not None and bone.use_deform}
    issues = {}
    for vertex in obj.data.vertices:
        weights = tuple((names[g.group], g.weight) for g in vertex.groups
                        if g.group in names and g.weight > 0)
        if not weights:
            issues[vertex.index] = ('sans influence', weights)
        elif len(weights) > 1:
            issues[vertex.index] = ('influences multiples', weights)
        elif weights[0][1] != 1:
            issues[vertex.index] = ('poids unique différent de 1', weights)
    return issues


def _snap(coord, pivot=(0, 0, 0), *, check_local=False):
    if not all(map(isfinite, coord)):
        return None
    local, _ = authored_articulated._grid(tuple(x-p for x, p in zip(coord, pivot)))
    if check_local and any(not -512 <= v <= 511 for v in local):
        return None
    return tuple(x + round(p * GRID) for x, p in zip(local, pivot))


def _native_grid(obj, bmd, rig):
    """Estimate simple rounding; native writers may choose a special midpoint or diagonal."""
    from .articulation import bone_name

    mesh = obj.data
    expected = build_mesh_data(bmd)
    points = mesh.attributes.get('bmd_source_point')
    if points is None or points.domain != 'POINT' or points.data_type != 'INT':
        raise ValueError('Correspondance des points natifs introuvable.')
    pivots = ({i: p for i, (_, p) in rest_transforms(bmd).items()} if rig else
              {i: bmd.get_bone_offset(i) for i in range(len(bmd.submeshes))})
    bones = ({g.index: i for i, node in enumerate(bmd.submeshes)
              if (g := obj.vertex_groups.get(bone_name(i, node))) is not None}
             if rig else {})
    packets = mesh.attributes.get('bmd_submesh')
    by_vertex = {}
    if not rig and packets is not None and packets.domain == 'FACE' and packets.data_type == 'INT':
        for polygon in mesh.polygons:
            for index in polygon.vertices:
                by_vertex.setdefault(index, set()).add(packets.data[polygon.index].value)
    encoded = []
    for v in mesh.vertices:
        mark = points.data[v.index].value
        token = expected.vertex_sources[mark-1] if 0 < mark <= len(expected.vertex_sources) else None
        if rig:
            owners = [bones[g.group] for g in v.groups if g.group in bones and g.weight > 0]
        else:
            owners = [token[0]] if token else list(by_vertex.get(v.index, ()))
        encoded.append(_snap(v.co, pivots[owners[0]], check_local=True)
                       if len(owners) == 1 and owners[0] in pivots else None)
    return [v.co for v in mesh.vertices], encoded, 'estimation native'


def _grid_positions(obj):
    from mathutils import Matrix

    rig = obj.get('bmd_armature')
    path = obj.get('bmd_source_path') or (rig.get('bmd_source_path') if rig else None)
    if path:
        doc = export_bmd.BMDDocument.read(path)
        expected = obj.get('bmd_source_sha256') or (rig.get('bmd_source_sha256') if rig else None)
        if doc.source_sha256 != expected:
            raise ValueError('Le BMD source a changé depuis son import.')
        bmd = BMDFile.from_bytes(doc.source_path, doc.source_bytes)
        if not (rig_writer.is_authored(bmd) if rig else is_authored_static(bmd)):
            return _native_grid(obj, bmd, rig)
        matrix = rig.matrix_world.inverted() @ obj.matrix_world if rig else Matrix.Identity(4)
    elif export_bmd.has_source(obj):
        raise ValueError('Provenance BMD incomplète.')
    else:
        matrix = obj.matrix_world
        if any(m.type == 'ARMATURE' for m in obj.modifiers):
            matrix = Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, 0), (0, 0, 0, 1))) @ matrix
    coords = [matrix @ v.co for v in obj.data.vertices]
    return coords, [_snap(p) for p in coords], 'grille auteur'


def _cross(a, b, c):
    u, v, w = (y-x for x, y in zip(a, b))
    x, y, z = (y-x for x, y in zip(a, c))
    return (v*z-w*y, w*x-u*z, u*y-v*x)


def inspect_faces(obj):
    """Return face findings and coverage without requiring successful export."""
    coords, encoded, scope = _grid_positions(obj)
    requested = [tuple(x * GRID for x in p) for p in coords]
    obj.data.calc_loop_triangles()
    issues, skipped = {}, 0
    for tri in obj.data.loop_triangles:
        before = tuple(requested[i] for i in tri.vertices)
        after = tuple(encoded[i] for i in tri.vertices)
        if any(p is None for p in after):
            skipped += 1
            continue
        old, new = _cross(*before), _cross(*after)
        delta = max(abs(a-b) for p, q in zip(before, after) for a, b in zip(p, q))
        if not any(new):
            status, angle = ('effondrée par la grille' if any(old) else 'déjà plate'), None
        elif not any(old):
            status, angle = 'déjà plate', None
        else:
            angle = degrees(atan2(hypot(*_cross((0, 0, 0), old, new)), sum(a*b for a, b in zip(old, new))))
            if angle <= grid_preview.ANGLE_LIMIT:
                continue
            status = 'normale modifiée'
        issues.setdefault(tri.polygon_index, []).append(
            (status, angle, delta, hypot(*old)/2, hypot(*new)/2))
    return issues, skipped, scope


def _select_weights(context, obj, issues):
    mesh = obj.data
    for collection in (mesh.polygons, mesh.edges):
        for element in collection:
            element.select = False
    for vertex in mesh.vertices:
        vertex.select = vertex.index in issues and not vertex.hide
    mesh.update()
    context.tool_settings.mesh_select_mode = (True, False, False)


if bpy is not None:
    class BMDBATTLE_OT_mesh_diagnostics(bpy.types.Operator):
        """Select affected elements without changing weights or moving vertices"""
        bl_idname = 'bmdbattle.mesh_diagnostics'
        bl_label = 'BMD diagnostics'
        bl_options = {'UNDO'}

        domain: bpy.props.EnumProperty(items=(('WEIGHTS', 'Weights', ''), ('GRID', 'Grid', '')),
                                       options={'SKIP_SAVE'})

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return (context.mode == 'OBJECT' and obj is not None and obj.type == 'MESH'
                    and obj.data.users == 1 and obj.visible_get())

        def execute(self, context):
            obj = context.active_object
            try:
                if self.domain == 'WEIGHTS':
                    issues = inspect_weights(obj)
                    _select_weights(context, obj, issues)
                    elements = obj.data.vertices
                    title = text('Rigid BMD weights')
                    kinds = {'sans influence': 'No influence', 'influences multiples': 'Multiple influences',
                             'poids unique différent de 1': 'Single weight is not 1'}
                    lines = [text('Vertex {i}: {kind} · {weights}', i=i, kind=text(kinds[kind]),
                                  weights=', '.join(f'{name}={value:.8g}' for name, value in weights) or text('No weights'))
                             for i, (kind, weights) in issues.items()]
                else:
                    issues, skipped, scope = inspect_faces(obj)
                    grid_preview._select(context, obj, issues)
                    elements = obj.data.polygons
                    title = text('BMD grid · {scope}', scope=text('Native estimate' if scope == 'estimation native' else 'Authoring grid'))
                    kinds = {'effondrée par la grille': 'Collapsed on grid', 'déjà plate': 'Already flat',
                             'normale modifiée': 'Normal changed'}
                    lines = [text('Face {i}: {kind} · max Δ XYZ {delta:.5g} steps · area {old:.5g} → {new:.5g} steps²',
                                  i=i, kind=text(kinds[kind]), delta=delta, old=old, new=new)
                             + (text(' · normal Δ {angle:.4g}°', angle=angle) if angle is not None else '')
                             for i, rows in issues.items() for kind, angle, delta, old, new in rows]
                    if skipped:
                        lines.insert(0, text('{count} triangle(s) without computable positions.', count=skipped))
            except (OSError, ValueError, StructError) as exc:
                self.report({'WARNING'}, str(exc))
                return {'CANCELLED'}
            hidden = sum(elements[i].hide for i in issues)
            status = text('{visible} selected, {hidden} hidden. Tab to edit.', visible=len(issues)-hidden, hidden=hidden)

            def draw(popup, _context):
                popup.layout.label(text=status)
                for line in lines[:12]:
                    popup.layout.label(text=line)
                if len(lines) > 12:
                    popup.layout.label(text=text('{count} more; all affected elements are selected in the mesh.', count=len(lines)-12))

            if not bpy.app.background:
                context.window_manager.popup_menu(draw, title=title, icon='INFO')
            self.report({'INFO'}, status)
            return {'FINISHED'}


def draw(layout, context):
    if bpy is None or not BMDBATTLE_OT_mesh_diagnostics.poll(context):
        return
    box = layout.box()
    box.operator_context = 'EXEC_DEFAULT'
    if any(mod.type == 'ARMATURE' for mod in context.active_object.modifiers):
        box.operator('bmdbattle.mesh_diagnostics', text='Check BMD weights').domain = 'WEIGHTS'
    box.operator('bmdbattle.mesh_diagnostics', text='Check BMD grid').domain = 'GRID'


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_mesh_diagnostics)


def unregister():
    if bpy is not None:
        bpy.utils.unregister_class(BMDBATTLE_OT_mesh_diagnostics)
