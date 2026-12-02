"""Explicit material choice for a new BMD face, independent of corner donors."""
import json

from . import corner_source
from ..bmd.rebuild import require

CHOICES = 'bmd_explicit_face_material_v1'
bpy = corner_source.bpy
bmesh = corner_source.bmesh if bpy is not None else None


def load(obj, source_hash, *, mesh=None):
    if CHOICES not in obj:
        return {}
    require(obj.data.users == 1, 'explicit BMD material requires a single-user mesh')
    mesh = obj.data if mesh is None else mesh
    try:
        data = json.loads(obj[CHOICES])
    except (TypeError, ValueError) as error:
        raise ValueError('Invalid explicit BMD material metadata; clear the material intent') from error
    require(isinstance(data, list) and len(data) == 3 and data[0] == source_hash,
            'explicit material refers to a different BMD')
    require(data[1] == corner_source._signature(mesh),
            'stale explicit BMD materials: clear and reassign after editing the mesh or materials')
    require(isinstance(data[2], list) and data[2], 'invalid explicit BMD material choices')
    rows = {}
    for row in data[2]:
        require(isinstance(row, list) and len(row) == 2 and all(type(i) is int for i in row),
                'invalid explicit BMD material choice')
        face, slot = row
        require(0 <= face < len(mesh.polygons) and 0 <= slot < len(mesh.materials)
                and slot == mesh.polygons[face].material_index and face not in rows,
                'invalid explicit BMD material face or slot')
        rows[face] = slot
    return rows


if bpy is not None:
    class BMDBATTLE_OT_face_material(bpy.types.Operator):
        """Record a material choice on the selected new face without assigning any corner donor"""
        bl_idname = 'bmdbattle.face_material'
        bl_label = 'Choose BMD Face Material'
        bl_options = {'UNDO'}

        slot: bpy.props.IntProperty(default=-1, min=-1)

        @classmethod
        def poll(cls, context):
            return corner_source.BMDBATTLE_OT_corner_source.poll(context)

        def execute(self, context):
            obj = context.active_object
            if self.slot == -1:
                if CHOICES in obj:
                    del obj[CHOICES]
                return {'FINISHED'}
            bm, face = corner_source._active(context)
            try:
                require(face is not None and obj.data.users == 1, 'select one active face on a single-user BMD mesh')
                require(0 <= self.slot < len(obj.data.materials)
                        and all(mat is not None for mat in obj.data.materials), 'invalid BMD material slots')
                marks = bm.faces.layers.int.get('bmd_source_face')
                require(marks is not None and face[marks] == 0 and len(face.verts) in (3, 4),
                        'choose a BMD material only on an unmarked new triangle or quad')
                bm.faces.index_update()
                bm.verts.index_update()
                snapshot = bpy.data.meshes.new('.bmd_material_snapshot')
                copy = bm.copy()
                try:
                    for mat in obj.data.materials:
                        snapshot.materials.append(mat)
                    copy.to_mesh(snapshot)
                    i = face.index
                    require(tuple(snapshot.polygons[i].vertices) == tuple(v.index for v in face.verts),
                            'active BMD face order changed; select again')
                    pin = obj['bmd_source_sha256']
                    rows = load(obj, pin, mesh=snapshot)
                    require(corner_source.CHOICES not in obj or face.material_index == self.slot,
                            'assign BMD materials before pinning corner choices')
                    snapshot.polygons[i].material_index = self.slot
                    rows[i] = self.slot
                    saved = json.dumps([pin, corner_source._signature(snapshot), sorted(rows.items())])
                finally:
                    copy.free()
                    bpy.data.meshes.remove(snapshot)
                face.material_index = self.slot
                obj[CHOICES] = saved
                bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
            except ValueError as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
            return {'FINISHED'}


def draw(layout, context):
    if not BMDBATTLE_OT_face_material.poll(context):
        return
    obj = context.active_object
    box = layout.box()
    box.operator_context = 'EXEC_DEFAULT'
    box.label(text='Explicit BMD face material')
    if CHOICES in obj:
        box.operator('bmdbattle.face_material', text='Clear intent (keep face materials)').slot = -1
    bm, face = corner_source._active(context)
    marks = bm.faces.layers.int.get('bmd_source_face') if bm is not None else None
    if face is None or marks is None or face[marks] != 0:
        box.label(text='Select an active new face in Edit Mode.')
        return
    for i, mat in enumerate(obj.data.materials):
        if mat is not None:
            box.operator('bmdbattle.face_material', text=f'{i} · {mat.name}').slot = i


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_face_material)


def unregister():
    if bpy is not None:
        bpy.utils.unregister_class(BMDBATTLE_OT_face_material)
