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


def active_bmd_mesh(context):
    """Resolve a model root only when its selection identifies one imported mesh."""
    active = context.active_object
    if active is None or active.type == 'MESH':
        return active
    if active.type != 'EMPTY' or 'bmd_coordinate_system' not in active:
        return None
    matches = []
    for obj in context.selected_objects:
        if obj.type != 'MESH' or obj.parent != active:
            continue
        rig = obj.get('bmd_armature')
        if obj.get('bmd_model_root') == active or (rig and rig.get('bmd_model_root') == active):
            matches.append(obj)
    return matches[0] if len(matches) == 1 else None
