"""Explicit local word policy, tied to source and to the final author mesh."""
import json

from . import corner_source
from ..bmd.rebuild import require

CHOICES = 'bmd_explicit_s3_v1'
bpy, bmesh = corner_source.bpy, corner_source.bmesh if corner_source.bpy else None


def load(obj, source_hash, *, mesh=None):
    if CHOICES not in obj:
        return {}
    mesh = obj.data if mesh is None else mesh
    require(obj.data.users == 1, 'local S3 choices require a single-user mesh')
    saved = corner_source._json(obj, CHOICES)
    require(isinstance(saved, list) and len(saved) == 3 and saved[0] == source_hash,
            'local S3 choice refers to a different BMD')
    require(saved[1] == corner_source._signature(mesh),
            'stale S3 choices: clear and reassign after changing topology, positions or material')
    require(isinstance(saved[2], list) and bool(saved[2]), 'invalid local S3 choices')
    choices = {}
    for row in saved[2]:
        require(isinstance(row, list) and len(row) == 2 and all(type(v) is int for v in row),
                'invalid local S3 choice')
        i, choice = row
        require(0 <= i < len(mesh.polygons) and i not in choices and choice != 0,
                'invalid or duplicate local S3 face')
        choices[i] = choice
    return choices


if bpy is not None:
    class BMDBATTLE_OT_s3_choice(bpy.types.Operator):
        """Set the S3 word policy only for selected faces with an original donor."""
        bl_idname = 'bmdbattle.s3_choice'
        bl_label = 'BMD Local S3 Choice'
        bl_options = {'UNDO'}

        action: bpy.props.EnumProperty(items=(
            ('COPY', 'Copy source S3 word', 'Preserve the full donor word; pose semantics may differ'),
            ('REST', 'Recalculate S3 at rest', 'Encode geometric direction on the neutral packed grid only'),
            ('CLEAR', 'Clear local S3 choices', 'Remove all saved local decisions from this object')))

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return (obj is not None and obj.type == 'MESH' and obj.get('bmd_source_sha256')
                    and obj.get('bmd_armature') is not None and context.mode in {'EDIT_MESH', 'OBJECT'})

        def execute(self, context):
            obj = context.active_object
            if self.action == 'CLEAR':
                if CHOICES in obj:
                    del obj[CHOICES]
                return {'FINISHED'}
            snapshot = None
            try:
                require(context.mode == 'EDIT_MESH' and len(context.objects_in_mode) == 1,
                        'select the intended faces in Edit Mode on a single mesh')
                require(obj.data.users == 1, 'local S3 choices require a single-user mesh')
                bm = bmesh.from_edit_mesh(obj.data)
                bm.faces.index_update()
                bm.verts.index_update()
                selected = {f.index: tuple(v.index for v in f.verts) for f in bm.faces
                            if f.select and not f.hide}
                require(bool(selected), 'select one or more triangles')
                snapshot = bpy.data.meshes.new('.bmd_s3_snapshot')
                replica = bm.copy()
                try:
                    for material in obj.data.materials:
                        snapshot.materials.append(material)
                    replica.to_mesh(snapshot)
                finally:
                    replica.free()
                signature = corner_source._signature(snapshot)
                source_hash = obj['bmd_source_sha256']
                rows = load(obj, source_hash, mesh=snapshot)
                points = snapshot.attributes['bmd_source_face']
                for i, vertices in selected.items():
                    poly = snapshot.polygons[i]
                    stamp = points.data[i].value
                    require(stamp > 0 and len(vertices) == 3 and vertices == tuple(poly.vertices),
                            'S3 choice needs a selected triangle with stable source-face provenance')
                    rows[i] = stamp if self.action == 'COPY' else -stamp
                obj[CHOICES] = json.dumps([source_hash, signature, sorted(rows.items())])
            except (ValueError, TypeError) as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
            finally:
                if snapshot is not None:
                    bpy.data.meshes.remove(snapshot)
            return {'FINISHED'}


def draw(layout, context):
    if not BMDBATTLE_OT_s3_choice.poll(context) or (
            context.mode != 'EDIT_MESH' and CHOICES not in context.active_object):
        return
    box = layout.box()
    box.label(text='Local S3 word (edited mixed triangles)')
    if context.mode == 'EDIT_MESH':
        box.operator(BMDBATTLE_OT_s3_choice.bl_idname, text='Copy source word').action = 'COPY'
        box.operator(BMDBATTLE_OT_s3_choice.bl_idname, text='Recalculate at rest').action = 'REST'
    if CHOICES in context.active_object:
        box.operator(BMDBATTLE_OT_s3_choice.bl_idname, text='Clear S3 choices').action = 'CLEAR'


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_s3_choice)


def unregister():
    if bpy is not None:
        bpy.utils.unregister_class(BMDBATTLE_OT_s3_choice)
