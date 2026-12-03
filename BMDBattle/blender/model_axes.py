"""Model-space conversion shared by static and articulated BMDs."""
import math


def world_to_game():
    from mathutils import Matrix

    return Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, 0), (0, 0, 0, 1)))


def create_model_root(context, name):
    import bpy

    root = bpy.data.objects.new(f'{name}_Model', None)
    context.collection.objects.link(root)
    root.empty_display_type, root.empty_display_size = 'PLAIN_AXES', 0.15
    root.rotation_euler.x = math.pi / 2  # [x,y,z] game -> [x,-z,y] Blender.
    root['bmd_coordinate_system'] = 'Y-up game /511; model root converts to Blender Z-up'
    return root
