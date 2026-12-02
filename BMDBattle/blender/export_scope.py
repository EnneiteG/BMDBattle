"""Object scope shared by the sidebar and Blender file export dialogs."""
ITEMS = (
    ('SELECTED', 'Selected Objects', 'Objects selected in the current view layer'),
    ('VISIBLE', 'Visible Objects', 'Objects visible in the current view'),
    ('ACTIVE', 'Active Object', 'Only the active object'),
)


def objects(context):
    scope = context.scene.bmdbattle_export_scope
    if scope == 'VISIBLE':
        return tuple(context.visible_objects)
    if scope == 'ACTIVE':
        return (context.active_object,) if context.active_object else ()
    return tuple(context.selected_objects)
