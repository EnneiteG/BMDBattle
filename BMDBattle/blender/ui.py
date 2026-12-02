"""Shared Blender UI registration hooks."""

from . import corner_source, export_bmd, export_level_fbx, export_scope, face_material, fed_lock, import_bmd, import_cad, level_pwr
from . import grid_preview, mesh_diagnostics, reference_armature, s3_choice

if export_bmd.bpy is not None:
    from . import export_mod, humanoid, mod_project

    class BMDBATTLE_PT_open(export_bmd.bpy.types.Panel):
        bl_label = 'Models and levels'
        bl_idname = 'BMDBATTLE_PT_open'
        bl_space_type = 'VIEW_3D'
        bl_region_type = 'UI'
        bl_category = 'BMDBattle'

        def draw(self, context):
            layout = self.layout
            layout.operator_context = 'INVOKE_DEFAULT'
            layout.operator('bmdbattle.import_bmd', text='Importer BMD', icon='IMPORT')
            layout.operator('bmdbattle.reference_armature', icon='ARMATURE_DATA')
            active = context.active_object
            if active is not None and active.get(reference_armature.SCHEMA):
                layout.label(text='Géométrie neuve, armature de référence')
            mod = layout.box()
            mod.label(text='Dossier de mod PowerBattle')
            mod.prop(context.scene, 'bmdbattle_mod_directory')
            mod.prop(context.scene, 'bmdbattle_mod_target')
            if not context.scene.bmdbattle_mod_target and context.active_object:
                suggested = export_mod.BMDBATTLE_OT_export_mod.suggested(context)
                if suggested:
                    mod.label(text=f'Nom proposé : {suggested}')
            mod.operator('bmdbattle.export_mod', icon='EXPORT')
            mod.operator('bmdbattle.create_humanoid', icon='ARMATURE_DATA')
            mod.operator('bmdbattle.prepare_humanoid_mesh')
            mod.label(text='Les animations du jeu proviennent des CAD externes.')
            layout.operator('wm.fbx_import', text='Import FBX', icon='IMPORT')
            layout.operator('bmdbattle.import_pwr', text='Import .pwr', icon='IMPORT')
            if level_pwr.AssignPreview.poll(context):
                layout.operator('bmdbattle.assign_pwr_preview', text='Set power-up BMD preview')
            layout.prop(context.scene,'bmdbattle_export_scope',text='Export')
            layout.operator('bmdbattle.export_bmd', text='Export BMD', icon='EXPORT')
            layout.operator('bmdbattle.export_level_fbx', text='Export level FBX', icon='EXPORT')
            layout.operator('bmdbattle.export_pwr', text='Export .pwr', icon='EXPORT')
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
