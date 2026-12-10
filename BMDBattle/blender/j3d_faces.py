"""Select or update every Blender triangle using a particular JON descriptor."""
import bpy


def _matched(context, address):
    try:
        offset = int(address, 16)
    except ValueError as exc:
        raise ValueError('Enter a hexadecimal file offset') from exc
    mesh = context.active_object.data
    matches = [i for i, d in enumerate(mesh.attributes['j3d_descriptor'].data)
               if d.value == offset]
    if not matches:
        raise ValueError(f'No collision face uses {offset:#x}')
    return matches


class _DescriptorDialog:
    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return bool(obj and obj.type == 'MESH' and obj.mode == 'OBJECT'
                    and 'j3d_descriptor' in obj.data.attributes)

    def invoke(self, context, event):
        mesh = context.active_object.data
        active = mesh.polygons.active
        if active >= 0:
            self.address = hex(mesh.attributes['j3d_descriptor'].data[active].value)
        return context.window_manager.invoke_props_dialog(self)


class SelectDescriptor(_DescriptorDialog, bpy.types.Operator):
    """Select all collision triangles backed by one source descriptor"""
    bl_idname = 'bmdbattle.select_j3d_descriptor'
    bl_label = 'Select shared collision faces'
    bl_options = {'REGISTER', 'UNDO'}
    address: bpy.props.StringProperty(name='Descriptor offset (hex)')

    def execute(self, context):
        try:
            matched = _matched(context, self.address)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        mesh = context.active_object.data
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_mode(type='FACE')
        bpy.ops.mesh.select_all(action='DESELECT')
        bpy.ops.object.mode_set(mode='OBJECT')
        for index in matched:
            mesh.polygons[index].select = True
        bpy.ops.object.mode_set(mode='EDIT')
        self.report({'INFO'}, f'{self.address}: {len(matched)} triangles')
        return {'FINISHED'}


class SetFlags(_DescriptorDialog, bpy.types.Operator):
    """Set the surface attribute word on all uses of a shared descriptor"""
    bl_idname = 'bmdbattle.set_j3d_flags'
    bl_label = 'Set shared surface flags'
    bl_options = {'REGISTER', 'UNDO'}
    address: bpy.props.StringProperty(name='Descriptor offset (hex)')
    flags: bpy.props.StringProperty(name='New surface flags (hex)')

    def execute(self, context):
        try:
            matched = _matched(context, self.address)
            flags = int(self.flags, 16)
            if not 0 <= flags <= 0x7FFFFFFF:
                raise ValueError('Bit 31 is reserved for grid pointers')
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        attr = context.active_object.data.attributes['j3d_flags']
        for index in matched:
            attr.data[index].value = flags
        self.report({'INFO'}, f'{self.address}: {len(matched)} triangles updated')
        return {'FINISHED'}


class SelectVertexUses(bpy.types.Operator):
    """Extend the vertex selection to every use of the same encoded vertices"""
    bl_idname = 'bmdbattle.select_j3d_vertex_uses'
    bl_label = 'Select all uses of these vertices'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return bool(obj and obj.type == 'MESH' and obj.mode == 'EDIT'
                    and 'j3d_vertex_offset' in obj.data.attributes)

    def execute(self, context):
        import bmesh
        mesh = context.active_object.data
        bm = bmesh.from_edit_mesh(mesh)
        layer = bm.verts.layers.int.get('j3d_vertex_offset')
        offsets = {v[layer] for v in bm.verts if v.select and v[layer] >= 0}
        if not offsets:
            self.report({'ERROR'}, 'Select at least one packed (non-implicit) collision vertex')
            return {'CANCELLED'}
        bpy.ops.mesh.select_mode(type='VERT')
        bm = bmesh.from_edit_mesh(mesh)
        layer = bm.verts.layers.int.get('j3d_vertex_offset')
        for vert in bm.verts:
            vert.select_set(vert[layer] in offsets)
        bm.select_flush_mode()
        bmesh.update_edit_mesh(mesh, loop_triangles=False, destructive=False)
        return {'FINISHED'}
