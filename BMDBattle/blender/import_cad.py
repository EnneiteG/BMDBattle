"""Apply a bounded encoded CAD pose to an imported BMDBattle hierarchy."""
try:
    import bpy
    from bpy_extras.io_utils import ImportHelper
except ImportError:
    bpy = None
    ImportHelper = object

from .articulation import apply_cad_pose, apply_runtime_pose
from .animation import create_cad_action


def invoke_game_cad(operator, context, event):
    from .mod_project import game_folder

    if not operator.filepath and (folder := game_folder(context, 'res/animation')):
        operator.filepath = str(folder) + '/'
    return ImportHelper.invoke(operator, context, event)


if bpy is not None:
    class BMDBATTLE_OT_import_cad_pose(bpy.types.Operator, ImportHelper):
        """Apply a single CAD block; no animation cadence is assumed."""
        bl_idname = 'bmdbattle.import_cad_pose'
        bl_label = 'Apply BMDBattle CAD Pose'
        bl_options = {'REGISTER', 'UNDO'}
        filename_ext = '.cad'
        filter_glob: bpy.props.StringProperty(default='*.cad', options={'HIDDEN'})
        huffman_directory: bpy.props.StringProperty(name='Huffman folder', subtype='DIR_PATH', default='')
        global_id: bpy.props.IntProperty(name='CAD globalID', min=0, default=0)
        cad_block: bpy.props.IntProperty(name='Encoded CAD block', min=0, default=0)

        invoke = invoke_game_cad

        def draw(self, context):
            self.layout.prop(self, 'huffman_directory')
            self.layout.prop(self, 'global_id')
            self.layout.prop(self, 'cad_block')
            self.layout.label(text='Single encoded pose; timing is not applied')

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return context.mode == 'OBJECT' and obj is not None and (
                obj.get('bmd_armature') is not None or obj.get('bmd_rig_schema') == 1)

        def execute(self, context):
            try:
                apply_cad_pose(context, context.active_object, self.filepath, self.global_id,
                               self.cad_block, self.huffman_directory)
            except Exception as exc:
                self.report({'ERROR'}, f'BMDBattle CAD pose failed: {exc}')
                return {'CANCELLED'}
            self.report({'INFO'}, f'CAD globalID {self.global_id}, encoded block {self.cad_block} applied')
            return {'FINISHED'}
else:
    BMDBATTLE_OT_import_cad_pose = None


if bpy is not None:
    class BMDBATTLE_OT_import_runtime_pose(bpy.types.Operator, ImportHelper):
        """Apply a saved guarded runtime pose with its measured persistent joints."""
        bl_idname = 'bmdbattle.import_runtime_pose'
        bl_label = 'Apply BMDBattle Saved Runtime Pose'
        bl_options = {'REGISTER', 'UNDO'}
        filename_ext = '.json'
        filter_glob: bpy.props.StringProperty(default='*.json', options={'HIDDEN'})
        cad_filepath: bpy.props.StringProperty(name='CAD file', subtype='FILE_PATH', default='')
        bracket_filepath: bpy.props.StringProperty(name='Companion bracket JSON', subtype='FILE_PATH', default='',
            description='Required for historical saved reads without intra-read rechecks')
        huffman_directory: bpy.props.StringProperty(name='Huffman folder', subtype='DIR_PATH', default='')
        scene_slot: bpy.props.IntProperty(name='Captured scene slot', min=0, max=19, default=7)
        sample_index: bpy.props.IntProperty(name='Saved sample index', min=0, default=0)

        @classmethod
        def poll(cls, context):
            return BMDBATTLE_OT_import_cad_pose.poll(context)

        def draw(self, context):
            for field in ('cad_filepath', 'huffman_directory', 'scene_slot', 'sample_index', 'bracket_filepath'):
                self.layout.prop(self, field)
            self.layout.label(text='Measured saved pose; no automatic missing-joint fallback')

        def execute(self, context):
            try:
                apply_runtime_pose(context, context.active_object, self.filepath, self.cad_filepath,
                                   self.scene_slot, self.sample_index, self.huffman_directory, self.bracket_filepath)
            except Exception as exc:
                self.report({'ERROR'}, f'BMDBattle runtime pose failed: {exc}')
                return {'CANCELLED'}
            return {'FINISHED'}
else:
    BMDBATTLE_OT_import_runtime_pose = None


if bpy is not None:
    class BMDBATTLE_OT_import_cad_action(bpy.types.Operator, ImportHelper):
        """Create an ordinary Motion Action at the recouped nominal30 timebase."""
        bl_idname = 'bmdbattle.import_cad_action'
        bl_label = 'Import BMDBattle CAD Action'
        bl_options = {'REGISTER', 'UNDO'}
        filename_ext = '.cad'
        filter_glob: bpy.props.StringProperty(default='*.cad', options={'HIDDEN'})
        huffman_directory: bpy.props.StringProperty(name='Huffman folder', subtype='DIR_PATH', default='')
        motion_index: bpy.props.IntProperty(name='Motion definition row', min=0, default=2,
            description='Selects Motion parameters; its globalID selects the pose sequence')
        cycles: bpy.props.IntProperty(name='Finite loop cycles', min=1, max=100, default=1)
        start_frame: bpy.props.IntProperty(name='Start frame', default=1)

        invoke = invoke_game_cad

        @classmethod
        def poll(cls, context):
            return BMDBATTLE_OT_import_cad_pose.poll(context)

        def draw(self, context):
            for field in ('huffman_directory', 'motion_index', 'cycles', 'start_frame'):
                self.layout.prop(self, field)
            self.layout.label(text='Nominal30 timeline; original speed and constant pose holds')

        def execute(self, context):
            try:
                action = create_cad_action(context, context.active_object, self.filepath, self.motion_index,
                                           self.cycles, self.start_frame, self.huffman_directory)
            except Exception as exc:
                self.report({'ERROR'}, f'BMDBattle CAD Action failed: {exc}')
                return {'CANCELLED'}
            self.report({'INFO'}, f'{action.name}: {action["cad_duration_seconds"]:.6f}s')
            return {'FINISHED'}
else:
    BMDBATTLE_OT_import_cad_action = None


def menu_func_import(self, context):
    self.layout.operator('bmdbattle.import_cad_pose', text='BMDBattle CAD pose (.cad)')
    self.layout.operator('bmdbattle.import_runtime_pose', text='BMDBattle saved runtime pose (.json)')
    self.layout.operator('bmdbattle.import_cad_action', text='BMDBattle CAD Action (.cad)')


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_import_cad_pose)
        bpy.utils.register_class(BMDBATTLE_OT_import_runtime_pose)
        bpy.utils.register_class(BMDBATTLE_OT_import_cad_action)
        bpy.types.TOPBAR_MT_file_import.append(menu_func_import)


def unregister():
    if bpy is not None:
        bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
        bpy.utils.unregister_class(BMDBATTLE_OT_import_cad_action)
        bpy.utils.unregister_class(BMDBATTLE_OT_import_runtime_pose)
        bpy.utils.unregister_class(BMDBATTLE_OT_import_cad_pose)
