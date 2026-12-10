"""Shared Blender UI registration hooks."""

from . import corner_source, export_bmd, export_level_fbx, export_scope, face_material, fed_lock, import_bmd, import_cad, level_pwr
from . import grid_preview, mesh_diagnostics, reference_armature, s3_choice

if export_bmd.bpy is not None:
    from . import export_mod, humanoid, j3d_tags, level_j3d, mod_project, translations
    from bpy.app.translations import pgettext_iface as iface

    class BMDBATTLE_PT_open(export_bmd.bpy.types.Panel):
        bl_label = 'Models and levels'
        bl_idname = 'BMDBATTLE_PT_open'
        bl_space_type = 'VIEW_3D'
        bl_region_type = 'UI'
        bl_category = 'BMDBattle'

        def draw(self, context):
            layout = self.layout
            layout.operator_context = 'INVOKE_DEFAULT'
            layout.prop(context.preferences.addons[mod_project.PACKAGE].preferences, 'game_directory')
            layout.prop(context.scene, 'bmdbattle_mod_directory')

            bmd = layout.box()
            bmd.label(text='BMD')
            bmd.prop(context.scene, 'bmdbattle_mod_target')
            if not context.scene.bmdbattle_mod_target and context.active_object:
                suggested = export_mod.BMDBATTLE_OT_export_mod.suggested(context)
                if suggested:
                    bmd.label(text=iface('Suggested filename: {name}').format(name=suggested), translate=False)
            bmd.operator('bmdbattle.import_bmd', text='Import BMD', icon='IMPORT')
            bmd.operator('bmdbattle.export_mod', icon='EXPORT')
            bmd.operator('bmdbattle.export_bmd', text='Save BMD separately…', icon='FILEBROWSER')

            fbx = layout.box()
            fbx.label(text='FBX')
            fbx.operator('wm.fbx_import', text='Import FBX', icon='IMPORT')
            fbx.operator('bmdbattle.export_level_fbx', text='Export level FBX to mod…', icon='EXPORT').to_mod = True

            j3d = layout.box()
            j3d.label(text='J3D')
            j3d.operator('bmdbattle.import_j3d', icon='IMPORT')
            j3d.operator('bmdbattle.export_j3d', icon='EXPORT')
            j3d_tags.draw(j3d, context)
            if level_j3d.SelectDescriptor.poll(context):
                j3d.operator('bmdbattle.select_j3d_descriptor')
                j3d.operator('bmdbattle.set_j3d_flags')
            if level_j3d.SelectVertexUses.poll(context):
                j3d.operator('bmdbattle.select_j3d_vertex_uses')

            pwr = layout.box()
            pwr.label(text='.pwr')
            pwr.operator('bmdbattle.import_pwr', text='Import .pwr', icon='IMPORT')
            pwr.operator('bmdbattle.export_pwr', text='Export .pwr to mod', icon='EXPORT').to_mod = True
            if level_pwr.AssignPreview.poll(context):
                pwr.operator('bmdbattle.assign_pwr_preview', text='Set power-up BMD preview')
            layout.prop(context.scene, 'bmdbattle_export_scope')

            rigs = layout.box()
            rigs.label(text='Armatures', icon='ARMATURE_DATA')
            rigs.operator('bmdbattle.create_humanoid')
            rigs.operator('bmdbattle.reference_armature')
            if reference_armature.selected_pair(context):
                rigs.operator('bmdbattle.prepare_reference_mesh')
            else:
                rigs.operator('bmdbattle.prepare_humanoid_mesh')
            if export_bmd.BMDBATTLE_OT_preflight_bmd.poll(context):
                layout.label(text='Edit the base mesh, UV map or corner RGB.')
                layout.label(text='Return to Object Mode to check and export.')
            elif context.mode == 'EDIT_MESH':
                layout.label(text='Return to Object Mode after editing.')
            if import_bmd.BMDBATTLE_OT_repeated_records.poll(context):
                layout.operator('bmdbattle.repeated_records', icon='INFO')
            if import_bmd.BMDBATTLE_OT_source_commands.poll(context):
                layout.operator('bmdbattle.source_commands', icon='INFO')
            fed_lock.draw(layout, context)
            mesh_diagnostics.draw(layout, context)
            grid_preview.draw(layout, context)
            face_material.draw(layout, context)
            corner_source.draw(layout, context)
            s3_choice.draw(layout, context)


def register():
    if export_bmd.bpy is not None:
        bpy=export_bmd.bpy
        translations.register()
        level_j3d.register()
        j3d_tags.register()
        bpy.types.Scene.bmdbattle_export_scope=bpy.props.EnumProperty(
            name='Export scope',items=export_scope.ITEMS,default='SELECTED')
        mod_project.register()
        export_mod.register()
        for cls in humanoid.CLASSES:
            bpy.utils.register_class(cls)
    import_bmd.register()
    reference_armature.register()
    import_cad.register()
    export_bmd.register()
    fed_lock.register()
    face_material.register()
    corner_source.register()
    s3_choice.register()
    grid_preview.register()
    mesh_diagnostics.register()
    export_level_fbx.register()
    level_pwr.register()
    if export_bmd.bpy is not None:
        export_bmd.bpy.utils.register_class(BMDBATTLE_PT_open)


def unregister():
    if export_bmd.bpy is not None:
        export_bmd.bpy.utils.unregister_class(BMDBATTLE_PT_open)
        j3d_tags.unregister()
        level_j3d.unregister()
        for cls in reversed(humanoid.CLASSES):
            export_bmd.bpy.utils.unregister_class(cls)
        export_mod.unregister()
        mod_project.unregister()
        del export_bmd.bpy.types.Scene.bmdbattle_export_scope
    level_pwr.unregister()
    export_level_fbx.unregister()
    mesh_diagnostics.unregister()
    grid_preview.unregister()
    fed_lock.unregister()
    s3_choice.unregister()
    corner_source.unregister()
    face_material.unregister()
    export_bmd.unregister()
    import_cad.unregister()
    reference_armature.unregister()
    import_bmd.unregister()
    if export_bmd.bpy is not None:
        translations.unregister()
