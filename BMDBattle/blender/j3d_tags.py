"""Edit individual surface bits on the visible face selection in Edit Mode."""
from collections import Counter

import bmesh
import bpy

from .translations import text


TAGS = {'SLOPE': ('Slope slide', 0x10000), 'LIQUID': ('Liquid surface', 0x20000)}
ITEMS = [(key, label, '') for key, (label, _) in TAGS.items()]
MASK_LAYER = 'j3d_edited_tag_mask'
ALL_BITS = 0x7fffffff


def available(context):
    obj = context.edit_object
    return bool(obj and obj.type == 'MESH' and 'j3d_flags' in obj.data.attributes
                and 'j3d_descriptor' in obj.data.attributes)


def _known(face, flags, descriptor, mask):
    # A newly created face with a zero word inherits from the source at export.
    if face[descriptor]:
        return ALL_BITS
    if mask is not None and face[mask]:
        return face[mask]
    return ALL_BITS if face[flags] else 0


class SetFaceTag(bpy.types.Operator):
    """Change this tag on selected faces only, keeping every other bit"""
    bl_idname = 'bmdbattle.set_j3d_face_tag'
    bl_label = 'Change selected face tag'
    bl_options = {'UNDO'}
    tag: bpy.props.EnumProperty(items=ITEMS)
    enabled: bpy.props.BoolProperty()

    @classmethod
    def poll(cls, context):
        return available(context)

    def execute(self, context):
        mesh = context.edit_object.data
        bm = bmesh.from_edit_mesh(mesh)
        if not any(f.select and not f.hide for f in bm.faces):
            self.report({'WARNING'}, text('Select at least one collision face.'))
            return {'CANCELLED'}
        layers = bm.faces.layers.int
        mask = layers.get(MASK_LAYER) or layers.new(MASK_LAYER)
        flags, descriptor = layers['j3d_flags'], layers['j3d_descriptor']
        bit = TAGS[self.tag][1]
        for f in bm.faces:
            if f.select and not f.hide:
                # Preserve the old full-word semantics of nonzero hand-authored tags.
                known = _known(f, flags, descriptor, mask)
                f[mask] = known | bit
                f[flags] = f[flags] | bit if self.enabled else f[flags] & ~bit
        bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        return {'FINISHED'}


class SelectFaceTag(bpy.types.Operator):
    """Select visible faces with this tag on the active collision mesh"""
    bl_idname = 'bmdbattle.select_j3d_face_tag'
    bl_label = 'Select faces with this tag'
    bl_options = {'UNDO'}
    tag: bpy.props.EnumProperty(items=ITEMS)

    @classmethod
    def poll(cls, context):
        return available(context)

    def execute(self, context):
        mesh = context.edit_object.data
        bpy.ops.mesh.select_mode(type='FACE')
        bm = bmesh.from_edit_mesh(mesh)
        flags = bm.faces.layers.int['j3d_flags']
        bit = TAGS[self.tag][1]
        for elements in (bm.verts, bm.edges, bm.faces):
            for element in elements:
                element.select = False
        bm.select_history.clear()
        for f in bm.faces:
            if not f.hide and f[flags] & bit:
                f.select_set(True)
        bm.select_flush_mode()
        bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        return {'FINISHED'}


def _set_button(row, tag, enabled, label, icon='NONE'):
    op = row.operator(SetFaceTag.bl_idname, text=label, icon=icon, translate=False)
    op.tag, op.enabled = tag, enabled


def draw(layout, context):
    if not available(context):
        return
    bm = bmesh.from_edit_mesh(context.edit_object.data)
    layers = bm.faces.layers.int
    flags, descriptor = layers['j3d_flags'], layers['j3d_descriptor']
    mask = layers.get(MASK_LAYER)
    selected = [f for f in bm.faces if f.select and not f.hide]
    words = Counter((f[flags], _known(f, flags, descriptor, mask)) for f in selected)
    total = len(selected)
    box = layout.box()
    box.operator_context = 'EXEC_DEFAULT'
    box.label(text='Face properties')
    box.label(text=text('Selected faces: {n}', n=total), translate=False)
    for tag, (label, bit) in TAGS.items():
        on = sum(n for (value, _), n in words.items() if value & bit)
        unknown = sum(n for (_, known), n in words.items() if not known & bit)
        mixed = (0 < on < total) or unknown > 0
        row = box.row(align=True)
        title = f'{text(label)}   {on}/{total}'
        if mixed:
            row.label(text=title, icon='REMOVE', translate=False)
        else:
            toggle = row.row(align=True)
            toggle.enabled = total > 0
            _set_button(toggle, tag, on == 0, title, 'CHECKBOX_HLT' if on else 'CHECKBOX_DEHLT')
        row.operator(SelectFaceTag.bl_idname, text='', icon='RESTRICT_SELECT_OFF').tag = tag
        if mixed:
            if unknown:
                box.label(text=text('Inherited at export: {n}', n=unknown), translate=False)
            actions = box.row(align=True)
            _set_button(actions, tag, True, text('Enable on all'))
            _set_button(actions, tag, False, text('Remove from all'))
    wm = context.window_manager
    box.prop(wm, 'bmdbattle_j3d_tag_details', text='Technical details', emboss=False,
             icon='TRIA_DOWN' if wm.bmdbattle_j3d_tag_details else 'TRIA_RIGHT')
    if wm.bmdbattle_j3d_tag_details:
        for (value, known), count in sorted(words.items()):
            box.label(text=f'0x{value:08X} × {count}' if known == ALL_BITS else
                      text('Explicit bits: {bits} (mask {mask}) × {n}',
                           bits=hex(value), mask=hex(known), n=count), translate=False)
        ray = bm.faces.layers.bool.get('j3d_source_skips_raycast')
        if ray is not None:
            box.label(text=text('Source: excluded from raycast: {n}/{total}',
                                n=sum(f[ray] for f in selected), total=total), translate=False)


def register():
    bpy.utils.register_class(SetFaceTag)
    bpy.utils.register_class(SelectFaceTag)
    bpy.types.WindowManager.bmdbattle_j3d_tag_details = bpy.props.BoolProperty(options={'SKIP_SAVE'})


def unregister():
    del bpy.types.WindowManager.bmdbattle_j3d_tag_details
    bpy.utils.unregister_class(SelectFaceTag)
    bpy.utils.unregister_class(SetFaceTag)
