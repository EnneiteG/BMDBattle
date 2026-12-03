"""Translate between the game's top-left and Blender's bottom-left UV origin."""
import struct


BLENDER_UVS = 'bmd_uv_bottom_left'
SOURCE_V = 'bmd_source_v'


def create_uv_layer(mesh, faces):
    mesh[BLENDER_UVS] = True
    mesh.attributes.new(SOURCE_V, 'FLOAT', 'CORNER')
    layer = mesh.uv_layers.new(name='BMD_UV')
    source = mesh.attributes[SOURCE_V]
    for polygon, corners in zip(mesh.polygons, faces, strict=True):
        for loop, (u, v) in zip(polygon.loop_indices, corners, strict=True):
            source.data[loop].value = v
            layer.data[loop].uv = (u, 1.0 - v)


def game_uv(layer, index, *, flip_other_layers=False):
    if layer is None:
        return (0.0, 0.0)
    u, v = layer.data[index].uv
    if layer.name != 'BMD_UV':
        return (u, 1.0 - v) if flip_other_layers else (u, v)
    mesh = layer.id_data
    if not mesh.get(BLENDER_UVS):
        return (u, v)  # Older .blend files already store game coordinates.
    # 1 - (1 - v) can lose bits when Blender stores the first flip as float32.
    # Keep even signed zero and tiny source values when V was not edited.
    source = mesh.attributes.get(SOURCE_V)
    if source and source.domain == 'CORNER' and source.data_type == 'FLOAT':
        original = source.data[index].value
        if struct.pack('<f', v) == struct.pack('<f', 1.0 - original):
            return (u, original)
    return (u, 1.0 - v)


def same_uv(actual, original):
    # Floating-point equality rejects every NaN, even on an untouched mesh.
    # Packing Python floats may quiet a signaling NaN; the binary document,
    # not this Blender comparison, is authoritative for the original bytes.
    return struct.pack('<2f', *actual) == struct.pack('<2f', *original)
