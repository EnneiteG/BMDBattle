"""blender -b --factory-startup --python-exit-code 1 -P <this file> -- <path to check.bmd>"""
from pathlib import Path
import struct
import sys
import tempfile

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from BMDBattle.blender import export_bmd, export_mod, import_bmd
from BMDBattle.bmd.geometry import build_mesh_data
from BMDBattle.bmd.parser import BMDFile


def texture(obj):
    node = next(n for n in obj.active_material.node_tree.nodes if n.type == 'TEX_IMAGE')
    source = node.inputs['Vector'].links[0].from_node
    assert source.type == 'UVMAP' and source.uv_map == obj.data.uv_layers.active.name
    return node.image


assert bpy.app.background and not bpy.data.filepath
original = Path(sys.argv[sys.argv.index('--') + 1]).resolve()
original_data = build_mesh_data(BMDFile(str(original)))
context = bpy.context
export_mod.register()
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    obj, _ = import_bmd.import_bmd(context, str(original))
    name = obj.name
    bpy.ops.wm.save_as_mainfile(filepath=str(root / 'import.blend'))
    bpy.ops.wm.open_mainfile(filepath=str(root / 'import.blend'))
    obj = bpy.data.objects[name]
    layer = obj.data.uv_layers.active
    for poly, face in zip(obj.data.polygons, original_data.face_uvs, strict=True):
        for loop, (u, v) in zip(poly.loop_indices, face, strict=True):
            assert struct.pack('<2f', *layer.data[loop].uv) == struct.pack('<2f', u, 1 - v)
    for auto in (False, True):
        assert export_bmd.source_mesh(context, obj, auto=auto).serialize() == original.read_bytes()

    image = texture(obj)
    width, height = image.size
    x, y = width // 3, 3 * height // 4
    target = ((x + .5) / width, (y + .5) / height)
    old = tuple(layer.data[0].uv)
    for corner in layer.data:
        if tuple(corner.uv) == old:
            corner.uv = target
    offset = 4 * (y * width + x)
    mirror = 4 * ((height - 1 - y) * width + x)
    image.pixels[offset:offset+4] = (1, 0, 1, 1)
    image.pixels[mirror:mirror+4] = (0, 1, 0, 1)
    _, data, images = export_mod.build_payload(context, obj, original.name)
    path = export_mod.publish(root / 'mod', original.name, data, images)
    exported = build_mesh_data(BMDFile(str(path)))
    assert exported.face_uvs[0][0] == (target[0], 1 - target[1])
    imported, _ = import_bmd.import_bmd(context, str(path))
    assert tuple(imported.data.uv_layers.active.data[0].uv) == target
    restored = texture(imported)
    assert tuple(restored.pixels[offset:offset+4]) == (1, 0, 1, 1)
    assert tuple(restored.pixels[mirror:mirror+4]) == (0, 1, 0, 1)
    print(f'{len(layer.data)} UV corners, byte-identical BMD; edited UV {target}, '
          f'game UV {exported.face_uvs[0][0]}, painted pixels {(x, y)} and {(x, height-1-y)} verified.')
