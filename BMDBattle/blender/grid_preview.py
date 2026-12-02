"""Read back a BMD export in memory and locate sensitive static mesh faces."""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from math import ceil, degrees, floor
import struct

from . import export_bmd
from ..bmd.geometry import build_mesh_data
from ..bmd.parser import BMDFile

bpy = export_bmd.bpy
GRID = 511
ANGLE_LIMIT = 1.0
PREVIEW_OF = 'bmdbattle_grid_preview_of'
MARKER = 'bmdbattle_grid_marker'


def _oriented(triangle):
    return min(triangle[i:] + triangle[:i] for i in range(3))


def _nearby(point):
    # A Blender float32 point can be a few ulps from a half-step. Keep both
    # possible cells at that boundary; the actual bytes disambiguate when they can.
    packed = tuple(x * GRID for x in point)
    tolerance = 0.5001
    return tuple(product(*(range(ceil(x - tolerance), floor(x + tolerance) + 1)
                           for x in packed)))


@dataclass
class GridPreview:
    mesh: object
    digest: str
    source_faces: dict
    angles: dict
    source_triangle_count: int

    @property
    def sensitive(self):
        return {self.source_faces[i] for i, angle in self.angles.items() if angle > ANGLE_LIMIT}

    @property
    def unmatched(self):
        return self.source_triangle_count - len(self.source_faces)


def inspect_grid(context, obj):
    """Compare author triangles with the actual automatic export, without a file."""
    from mathutils import Vector

    document = export_bmd.source_mesh(context, obj, auto=True)
    data = document.serialize()
    source = document.document if hasattr(document, 'document') else document
    decoded = build_mesh_data(BMDFile.from_bytes(source.source_path, data))
    grid = [tuple(round(x * GRID) for x in point) for point in decoded.vertices]
    lookup = defaultdict(list)
    for i, triangle in enumerate(decoded.faces):
        lookup[_oriented(tuple(grid[v] for v in triangle))].append(i)

    mesh = obj.data
    mesh.calc_loop_triangles()
    near = [_nearby(v.co) for v in mesh.vertices]
    match = defaultdict(list)
    for triangle in mesh.loop_triangles:
        candidates = {i for coords in product(*(near[v] for v in triangle.vertices))
                      for i in lookup.get(_oriented(coords), ())}
        if len(candidates) == 1:
            index, = candidates
            match[index].append(triangle)

    source_faces, angles = {}, {}
    for i, triangles in match.items():
        if len(triangles) != 1:
            continue
        triangle, = triangles
        a, b, c = (Vector(grid[v]) for v in decoded.faces[i])
        source_faces[i] = triangle.polygon_index
        angles[i] = degrees(triangle.normal.angle((b - a).cross(c - a), 3.141592653589793))
    return GridPreview(decoded, sha256(data).hexdigest(), source_faces, angles, len(mesh.loop_triangles))


def _find(context, author):
    return [obj for obj in context.scene.objects if obj.get(PREVIEW_OF) == author]


def _author(context):
    obj = context.active_object
    if obj is None:
        return None
    if obj.get(MARKER):
        obj = obj.parent
    return (obj.get(PREVIEW_OF) or obj) if obj is not None else None


def _can_preview(context):
    obj = _author(context)
    return (context.mode == 'OBJECT' and obj is not None and obj.type == 'MESH'
            and bool(obj.get('bmd_source_path')) and not obj.get('bmd_armature')
            and (obj.parent is None or obj.parent.type != 'ARMATURE')
            and not any(mod.type == 'ARMATURE' for mod in obj.modifiers))


def _remove(obj):
    for child in obj.children:
        if child.get(MARKER):
            _remove(child)
    mesh = obj.data
    materials = list(mesh.materials)
    bpy.data.objects.remove(obj, do_unlink=True)
    if mesh.users == 0:
        bpy.data.meshes.remove(mesh)
    for material in materials:
        if material and material.users == 0:
            bpy.data.materials.remove(material)


def _make_snapshot(context, obj, result):
    from mathutils import Matrix

    name = f'{obj.name} · BMD grid snapshot'
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(result.mesh.vertices, (), result.mesh.faces)
    mesh.update()
    for label, color in (('BMD grid', (0.28, 0.43, 0.58, 1.0)),
                         ('BMD grid > 1°', (1.0, 0.27, 0.03, 1.0)),
                         ('BMD grid · no face match', (0.55, 0.13, 0.55, 1.0))):
        material = bpy.data.materials.new(label)
        material.diffuse_color = color
        material.use_nodes = True
        material.node_tree.nodes.get('Principled BSDF').inputs['Base Color'].default_value = color
        mesh.materials.append(material)
    angle_attr = mesh.attributes.new('bmd_grid_angle_deg', 'FLOAT', 'FACE')
    source_attr = mesh.attributes.new('bmd_grid_author_face_1based', 'INT', 'FACE')
    for polygon in mesh.polygons:
        i = polygon.index
        angle = result.angles.get(i, -1)
        polygon.material_index = 2 if angle < 0 else int(angle > ANGLE_LIMIT)
        angle_attr.data[i].value = angle
        source_attr.data[i].value = result.source_faces.get(i, -1) + 1

    preview = bpy.data.objects.new(name, mesh)
    preview[PREVIEW_OF] = obj
    preview['bmdbattle_grid_export_sha256'] = result.digest
    preview['bmdbattle_grid_sensitive_faces'] = len(result.sensitive)
    preview['bmdbattle_grid_unmatched_author_triangles'] = result.unmatched
    preview['bmdbattle_grid_unmatched_encoded_triangles'] = len(result.mesh.faces) - len(result.source_faces)
    context.collection.objects.link(preview)
    y = [v.co.y for v in obj.data.vertices] + [point[1] for point in result.mesh.vertices]
    extent = max(y) - min(y)
    preview.matrix_world = obj.matrix_world @ Matrix.Translation((0, 1.2 * extent + 1 / GRID, 0))
    highlighted = [p for p in mesh.polygons if p.material_index]
    if highlighted:
        # A separate in-front marker reveals tiny or occluded facets. The
        # snapshot itself remains the exact encoded mesh and can be isolated.
        indices = sorted({v for p in highlighted for v in p.vertices})
        remap = {v: i for i, v in enumerate(indices)}
        markers = bpy.data.meshes.new('BMD grid face markers')
        markers.from_pydata([result.mesh.vertices[i] for i in indices], (),
                            [tuple(remap[v] for v in p.vertices) for p in highlighted])
        for material in list(mesh.materials)[1:]:
            markers.materials.append(material)
        for p, source_poly in zip(markers.polygons, highlighted):
            p.material_index = source_poly.material_index - 1
        overlay = bpy.data.objects.new(markers.name, markers)
        overlay[MARKER] = True
        context.collection.objects.link(overlay)
        overlay.parent = preview
        overlay.show_in_front = True
        overlay.hide_render = True
        overlay.hide_select = True
    return preview


def _select(context, obj, sensitive):
    # The explicit selection command changes selection only. Leave the user in
    # Object Mode so Export BMD still works and Tab opens the face selection.
    mesh = obj.data
    edges, vertices = set(), set()
    for face in mesh.polygons:
        face.select = face.index in sensitive and not face.hide
        if face.select:
            edges.update(face.edge_keys)
            vertices.update(face.vertices)
    for edge in mesh.edges:
        edge.select = tuple(sorted(edge.vertices)) in edges and not edge.hide
    for vertex in mesh.vertices:
        vertex.select = vertex.index in vertices and not vertex.hide
    mesh.update()
    context.tool_settings.mesh_select_mode = (False, False, True)
    for other in context.selected_objects:
        other.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


if bpy is not None:
    class BMDBATTLE_OT_grid_preview(bpy.types.Operator):
        """Build or remove a separate, side-by-side snapshot of the encodable static mesh"""
        bl_idname = 'bmdbattle.grid_preview'
        bl_label = 'Preview BMD Grid'
        bl_options = {'UNDO'}

        clear: bpy.props.BoolProperty(default=False, options={'SKIP_SAVE'})

        @classmethod
        def poll(cls, context):
            return _can_preview(context)

        def execute(self, context):
            obj = _author(context)
            old = _find(context, obj)
            if not self.clear:
                try:
                    result = inspect_grid(context, obj)
                    if not result.mesh.vertices:
                        raise ValueError('BMD export contains no previewable geometry')
                    _make_snapshot(context, obj, result)
                except (OSError, ValueError, struct.error) as error:
                    self.report({'ERROR'}, str(error))
                    return {'CANCELLED'}
                self.report({'INFO'}, f'BMD grid snapshot: {len(result.sensitive)} sensitive author faces')
            if context.active_object in old:
                obj.select_set(True)
                context.view_layer.objects.active = obj
            for previous in old:
                _remove(previous)
            return {'FINISHED'}

    class BMDBATTLE_OT_grid_select(bpy.types.Operator):
        """Recheck the current export and select author faces that change by over one degree"""
        bl_idname = 'bmdbattle.grid_select'
        bl_label = 'Select Sensitive BMD Faces'
        bl_options = {'UNDO'}

        @classmethod
        def poll(cls, context):
            return _can_preview(context)

        def execute(self, context):
            obj = _author(context)
            if obj.mode != 'OBJECT' or obj.data.users != 1 or not obj.visible_get():
                self.report({'ERROR'}, 'Show the single-user author mesh in Object Mode')
                return {'CANCELLED'}
            try:
                result = inspect_grid(context, obj)
            except (OSError, ValueError, struct.error) as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
            visible = {i for i in result.sensitive if not obj.data.polygons[i].hide}
            _select(context, obj, visible)
            self.report({'INFO'}, f'{len(visible)} selected; {len(result.sensitive) - len(visible)} hidden; '
                                  f'{result.unmatched} unmatched author triangles. Tab to edit.')
            return {'FINISHED'}


def draw(layout, context):
    if not _can_preview(context):
        return
    box = layout.box()
    box.operator_context = 'EXEC_DEFAULT'
    box.label(text='Packed positions · step 1/511')
    box.operator('bmdbattle.grid_preview', text='Preview / Refresh BMD Grid')
    box.operator('bmdbattle.grid_select')
    old = _find(context, _author(context))
    if old:
        box.label(text='Snapshot · orange: > 1°; purple: no match')
        box.label(text='Markers show through surfaces in Solid / Material colors.')
        box.label(text='Refresh after every edit. Tab after selection to retouch.')
        box.operator('bmdbattle.grid_preview', text='Remove BMD Grid Snapshot').clear = True


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_grid_preview)
        bpy.utils.register_class(BMDBATTLE_OT_grid_select)


def unregister():
    if bpy is not None:
        bpy.utils.unregister_class(BMDBATTLE_OT_grid_select)
        bpy.utils.unregister_class(BMDBATTLE_OT_grid_preview)
