"""Author-editable humanoid starting rig; CAD channels remain external."""
import bpy
from mathutils import Vector

from .authored_articulated import HUMANOID_ROLES
from .bone_basis import ORIENTED, SCHEMA, is_joint, orient_edit_bones


# Relative native Y-up pivots. The CAD supplies the pelvis translation.
PIVOTS = (
    ('pelvis', None, (0, 0, 0)),
    ('torso', 'pelvis', (0, 25, 11)),
    ('rt_upperarm', 'torso', (-39, 82, -12)),
    ('rt_lowerarm', 'rt_upperarm', (-82, 4, 8)),
    ('rt_hand', 'rt_lowerarm', (-60, 12, 10)),
    ('weapon1', 'rt_hand', (-12, -8, 1)),
    ('v_weapon2', 'weapon1', (0, 5, 34)),
    ('v_coll1', 'v_weapon2', (0, -5, 73)),
    ('v_coll2', 'v_weapon2', (0, -5, 208)),
    ('lf_upperarm', 'torso', (39, 82, -12)),
    ('lf_lowerarm', 'lf_upperarm', (82, 4, 8)),
    ('lf_hand', 'lf_lowerarm', (60, 7, 8)),
    ('neck', 'torso', (0, 95, -10)),
    ('head', 'neck', (0, 25, 0)),
    ('s_bk_head', 'head', (0, 0, 0)),
    ('lf_upperleg', 'pelvis', (25, -11, 11)),
    ('lf_lowerleg', 'lf_upperleg', (1, -100, 1)),
    ('lf_foot', 'lf_lowerleg', (2, -107, 0)),
    ('rt_upperleg', 'pelvis', (-25, -11, 11)),
    ('rt_lowerleg', 'rt_upperleg', (-1, -100, 1)),
    ('rt_foot', 'rt_lowerleg', (-2, -107, 0)),
)


class BMDBATTLE_OT_create_humanoid(bpy.types.Operator):
    bl_idname = 'bmdbattle.create_humanoid'
    bl_label = 'Create humanoid armature'
    bl_options = {'REGISTER', 'UNDO'}

    size_factor: bpy.props.FloatProperty(
        name='Template scale', default=1.0, min=0.1, max=10.0,
        description='1 uses native proportions; pivots remain editable')

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT'

    def invoke(self, context, _event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        data = bpy.data.armatures.new('Gabarit humanoïde BMD')
        rig = bpy.data.objects.new('Armature humanoïde BMD', data)
        context.collection.objects.link(rig)
        data.display_type = 'STICK'
        rig.show_in_front = True
        rig['bmd_humanoid_template'] = 1
        rig[SCHEMA] = ORIENTED
        for obj in context.selected_objects:
            obj.select_set(False)
        rig.select_set(True)
        context.view_layer.objects.active = rig
        bpy.ops.object.mode_set(mode='EDIT')
        try:
            bones = {}
            joints = set()
            for name, parent, (x, y, z) in PIVOTS:
                bone = data.edit_bones.new(name)
                base = Vector((0, 0, 0))
                if parent is not None:
                    bone.parent = data.edit_bones[parent]
                    base = bone.parent.head
                bone.head = base + Vector((x, -z, y)) * (self.size_factor / 511)
                bone.tail = bone.head + Vector((0, 0, 0.08 * self.size_factor))
                bone.use_deform = name not in {'v_coll1', 'v_coll2', 's_bk_head'}
                bones[name] = bone
                if is_joint(name, HUMANOID_ROLES[name], True):
                    joints.add(name)
            orient_edit_bones(bones, joints, Vector((0, 0, 1)), self.size_factor)
        finally:
            bpy.ops.object.mode_set(mode='OBJECT')
        return {'FINISHED'}


def selected_rigs(context):
    return [obj for obj in context.selected_objects if obj.type == 'ARMATURE']


def existing_binding(obj):
    return (any(mod.type == 'ARMATURE' for mod in obj.modifiers) or obj.get('bmd_armature')
            or (obj.parent is not None and obj.parent.type == 'ARMATURE'))


class BMDBATTLE_OT_prepare_humanoid_mesh(bpy.types.Operator):
    bl_idname = 'bmdbattle.prepare_humanoid_mesh'
    bl_label = 'Bind selected mesh to armature'
    bl_description = 'Select the rig and make the mesh active. Create vertex groups without assigning weights'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return (context.mode == 'OBJECT' and context.active_object is not None
                and context.active_object.type == 'MESH')

    def execute(self, context):
        obj = context.active_object
        rigs = selected_rigs(context)
        if existing_binding(obj):
            self.report({'ERROR'}, 'This mesh is already bound to an armature.')
            return {'CANCELLED'}
        if len(rigs) != 1:
            self.report({'ERROR'}, 'Select one armature and make the mesh active.')
            return {'CANCELLED'}
        rig = rigs[0]
        for bone in rig.data.bones:
            if bone.use_deform and obj.vertex_groups.get(bone.name) is None:
                obj.vertex_groups.new(name=bone.name)
        modifier = obj.modifiers.new('Armature BMD', 'ARMATURE')
        modifier.object = rig
        modifier.use_bone_envelopes = False
        modifier.use_vertex_groups = True
        modifier.use_deform_preserve_volume = False
        self.report({'INFO'}, 'Groups created. Assign each vertex to one bone with weight 1.')
        return {'FINISHED'}


class BMDBATTLE_OT_check_rigid_weights(bpy.types.Operator):
    bl_idname = 'bmdbattle.check_rigid_weights'
    bl_label = 'Select vertices with incompatible weights'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not BMDBATTLE_OT_prepare_humanoid_mesh.poll(context):
            return False
        return any(mod.type == 'ARMATURE' and mod.object for mod in context.active_object.modifiers)

    def execute(self, context):
        obj = context.active_object
        armatures = [mod.object for mod in obj.modifiers if mod.type == 'ARMATURE' and mod.object]
        if len(armatures) != 1:
            self.report({'ERROR'}, 'Le diagnostic exige une seule armature liée.')
            return {'CANCELLED'}
        names = {bone.name for bone in armatures[0].data.bones if bone.use_deform}
        groups = {g.index for g in obj.vertex_groups if g.name in names}
        missing = multiple = partial = 0
        for other in context.selected_objects:
            if other != obj:
                other.select_set(False)
        for element in (*obj.data.polygons, *obj.data.edges):
            element.select = False
        for vertex in obj.data.vertices:
            weights = [g.weight for g in vertex.groups if g.group in groups and g.weight > 0]
            missing += not weights
            multiple += len(weights) > 1
            partial += len(weights) == 1 and weights[0] != 1
            vertex.select = weights != [1]
            if vertex.select:
                vertex.hide = False
        context.tool_settings.mesh_select_mode = (True, False, False)
        bpy.ops.object.mode_set(mode='EDIT')
        from .translations import text
        self.report({'INFO'}, text('Unbound: {missing}; multiple bones: {multiple}; weight below 1: {partial}.',
                                   missing=missing, multiple=multiple, partial=partial))
        return {'FINISHED'}


CLASSES = (BMDBATTLE_OT_create_humanoid, BMDBATTLE_OT_prepare_humanoid_mesh,
           BMDBATTLE_OT_check_rigid_weights)
