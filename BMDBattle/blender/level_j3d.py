"""File menu operators for the remaster's J3D levels."""
from pathlib import Path

import bpy
from bpy_extras.io_utils import ImportHelper, ExportHelper
from . import j3d_scene
from .j3d_faces import SelectDescriptor, SelectVertexUses, SetFlags


class ImportJ3D(bpy.types.Operator, ImportHelper):
    bl_idname = 'bmdbattle.import_j3d'
    bl_label = 'Import JPB level (.j3d)'
    bl_options = {'REGISTER', 'UNDO'}
    filename_ext = '.j3d'
    filter_glob: bpy.props.StringProperty(default='*.j3d', options={'HIDDEN'})
    weld_seams: bpy.props.BoolProperty(
        name='Weld matching J3D seams', default=False,
        description='Join matching edges of compatible surfaces and use reconstruction on export')

    def invoke(self, context, event):
        from .mod_project import game_folder
        if not self.filepath and (folder := game_folder(context, 'res/level/W3D')):
            self.filepath = str(folder) + '/'
        return ImportHelper.invoke(self, context, event)

    def execute(self, context):
        try:
            path = Path(bpy.path.abspath(self.filepath)).resolve(strict=True)
            warnings = j3d_scene.import_level(context, path, self.weld_seams)
        except (OSError, ValueError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        for message in warnings:
            self.report({'WARNING'}, message)
        return {'FINISHED'}


class ExportJ3D(bpy.types.Operator, ExportHelper):
    bl_idname = 'bmdbattle.export_j3d'
    bl_label = 'Export edited JPB level (.j3d)'
    filename_ext = '.j3d'
    filter_glob: bpy.props.StringProperty(default='*.j3d', options={'HIDDEN'})
    snap_grid: bpy.props.BoolProperty(
        name='Snap edits to collision grid', default=False, options={'SKIP_SAVE'},
        description='Round edited vertices in the exported file only; shared vertices must still agree')
    rebuild_mesh: bpy.props.BoolProperty(
        name='Rebuild edited collision surfaces', default=False, options={'SKIP_SAVE'},
        description='Export merged, added, removed or moved geometry by rebuilding its static map cells')

    def execute(self, context):
        try:
            path = Path(bpy.path.abspath(self.filepath))
            count = j3d_scene.export_level(context, path, snap=self.snap_grid, rebuild_mesh=self.rebuild_mesh)
        except (KeyError, OSError, ValueError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, f'Exported {path.name}: {count} edited collision surfaces')
        return {'FINISHED'}


def _import_menu(self, context):
    self.layout.operator(ImportJ3D.bl_idname, text='Jedi Power Battles level (.j3d)')


def _export_menu(self, context):
    self.layout.operator(ExportJ3D.bl_idname, text='Jedi Power Battles level (.j3d)')


def register():
    bpy.utils.register_class(ImportJ3D)
    bpy.utils.register_class(ExportJ3D)
    bpy.utils.register_class(SelectDescriptor)
    bpy.utils.register_class(SetFlags)
    bpy.utils.register_class(SelectVertexUses)
    bpy.types.TOPBAR_MT_file_import.append(_import_menu)
    bpy.types.TOPBAR_MT_file_export.append(_export_menu)


def unregister():
    bpy.types.TOPBAR_MT_file_export.remove(_export_menu)
    bpy.types.TOPBAR_MT_file_import.remove(_import_menu)
    bpy.utils.unregister_class(SelectVertexUses)
    bpy.utils.unregister_class(SetFlags)
    bpy.utils.unregister_class(SelectDescriptor)
    bpy.utils.unregister_class(ExportJ3D)
    bpy.utils.unregister_class(ImportJ3D)
