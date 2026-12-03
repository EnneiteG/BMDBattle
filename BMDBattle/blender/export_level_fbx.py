"""Export static level geometry directly in the current Blender (binary FBX 7400)."""
import os
from pathlib import Path
import tempfile
from . import export_scope

try:
    import bpy
    from bpy_extras.io_utils import ExportHelper, axis_conversion
except ImportError:
    bpy = None


def check_selection(objects):
    selected = set(objects)
    if not any(obj.type == 'MESH' for obj in selected):
        raise ValueError('Select at least one static mesh')
    for obj in selected:
        if 'pwr_source' in obj or 'pwr_index' in obj:
            raise ValueError('Exclude PWR markers from the FBX selection; export them as .pwr')
        if (obj.type not in {'EMPTY', 'MESH'} or obj.animation_data or obj.constraints
                or obj.modifiers or obj.instance_type != 'NONE'
                or (obj.type == 'MESH' and (obj.data.animation_data or obj.data.shape_keys))):
            raise ValueError(f'Static level profile does not support {obj.name} as selected')
        if obj.parent and obj.parent not in selected:
            raise ValueError(f'Also select the parent of {obj.name}')


def publish(filepath, write):
    """Keep reference files read-only and publish only a complete new file."""
    path = Path(filepath).resolve()
    project = next((p for p in path.parents if (p / 'docs/PROJECT_RULES.md').is_file()), None)
    if not project or not path.is_relative_to(project / 'exports') or not path.parent.is_dir():
        raise ValueError('Choose an existing working folder under project/exports')
    if path.suffix.lower() != '.fbx' or path.exists():
        raise ValueError('Choose a new .fbx filename')
    # Same directory for relative texture paths. No intermediate scene is produced.
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.fbx', delete=False) as handle:
        temp = Path(handle.name)
    try:
        if write(temp) != {'FINISHED'}:
            raise ValueError('FBX export cancelled')
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


if bpy is not None:
    class BMDBATTLE_OT_level_fbx(bpy.types.Operator, ExportHelper):
        """Write selected static meshes and empty parents using the bundled FBX writer"""
        bl_idname = 'bmdbattle.export_level_fbx'
        bl_label = 'Export Jedi Power Battles level FBX'
        filename_ext = '.fbx'
        filter_glob: bpy.props.StringProperty(default='*.fbx', options={'HIDDEN'})
        to_mod: bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
        level_name: bpy.props.StringProperty(name='Level name', description='Game level name, for example fed')

        def invoke(self, context, event):
            if self.to_mod:
                return context.window_manager.invoke_props_dialog(self)
            return ExportHelper.invoke(self, context, event)

        @classmethod
        def poll(cls, context):
            return context.mode == 'OBJECT' and bool(export_scope.objects(context))

        def draw(self, context):
            if self.to_mod:
                self.layout.prop(self, 'level_name')
            self.layout.prop(context.scene,'bmdbattle_export_scope',text='Export')

        def execute(self, context):
            from ..vendor_fbx import export_fbx_bin
            try:
                objects=[o for o in export_scope.objects(context)
                         if not any(k in o for k in ('pwr_source', 'pwr_index', 'pwr_preview'))]
                # The automatic BMD display parent is required even in Active Object scope.
                roots = [o.parent for o in objects if o.type == 'MESH' and o.parent
                         and o.parent == o.get('bmd_model_root')]
                objects = list(dict.fromkeys([*objects, *roots]))
                check_selection(objects)
                def write(path):
                    return export_fbx_bin.save_single(self, context.scene, context.evaluated_depsgraph_get(),
                        filepath=str(path), context_objects=objects,
                        axis_up='Y', axis_forward='-Z', apply_unit_scale=True,
                        global_matrix=axis_conversion(to_forward='-Z', to_up='Y').to_4x4(),
                        object_types={'MESH', 'EMPTY'}, use_mesh_modifiers=False, bake_anim=False,
                        use_mesh_edges=False, use_tspace=False, mesh_smooth_type='OFF', use_custom_props=True)
                if self.to_mod:
                    from . import mod_project
                    level = mod_project.game_basename(self.level_name)
                    with mod_project.staged_resources(mod_project.mod_root(context)) as res:
                        folder = res / 'level' / 'jpx' / level
                        folder.mkdir(parents=True)
                        if write(folder / (level + '.fbx')) != {'FINISHED'}:
                            raise ValueError('FBX export cancelled')
                else:
                    publish(bpy.path.abspath(self.filepath), write)
            except (OSError, RuntimeError, ValueError) as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            self.report({'INFO'}, 'Static level FBX exported')
            return {'FINISHED'}


def menu(self, context):
    self.layout.operator('bmdbattle.export_level_fbx', text='BMDBattle level FBX (.fbx)')


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_level_fbx)
        bpy.types.TOPBAR_MT_file_export.append(menu)


def unregister():
    if bpy is not None:
        bpy.types.TOPBAR_MT_file_export.remove(menu)
        bpy.utils.unregister_class(BMDBATTLE_OT_level_fbx)
