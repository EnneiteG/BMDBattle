"""Regression: run in background on a .blend with an edited, ambiguous static BMD.

blender -b --factory-startup --disable-autoexec <file.blend> -P <this script> -- <object> <game folder>
Both re-export paths are checked in memory; no BMD or scene is written.
"""
import sys
from pathlib import Path

import addon_utils
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from BMDBattle.blender import export_bmd, export_mod
from BMDBattle.blender.uv_values import game_uv
from BMDBattle.bmd.geometry import build_mesh_data
from BMDBattle.bmd.parser import BMDFile

name, game = sys.argv[sys.argv.index('--') + 1:]
assert bpy.app.background and bpy.data.filepath
assert addon_utils.enable('BMDBattle', default_set=True)
ctx = bpy.context
ctx.preferences.addons['BMDBattle'].preferences.game_directory = game
obj = bpy.data.objects[name]
assert export_bmd.can_rebuild_static(obj)
for op in (bpy.ops.bmdbattle.export_bmd, bpy.ops.bmdbattle.export_mod, bpy.ops.bmdbattle.preflight_bmd):
    assert not op.get_rna_type().properties['rebuild_static'].default
assert not export_bmd.preflight_bmd(ctx, obj, 'AUTO')['ok']
assert export_bmd.preflight_bmd(ctx, obj, 'AUTO', rebuild_static=True)['ok']
source = Path(obj['bmd_source_path'])
doc, data, textures = export_mod.build_payload(ctx, obj, source.name, rebuild_static=True)
assert doc.origin.source_path == source
decoded = build_mesh_data(BMDFile.from_bytes(source.name, data))
mesh = obj.data
mesh.calc_loop_triangles()
for point, v in zip(decoded.vertices, mesh.vertices, strict=True):
    assert max(abs(a-b) for a,b in zip(point, v.co)) <= 0.501/511
for tri, face, uvs, colors in zip(mesh.loop_triangles, decoded.faces, decoded.face_uvs,
                                  decoded.face_colors, strict=True):
    assert tuple(tri.vertices) == face
    for loop, uv, color in zip(tri.loops, uvs, colors, strict=True):
        assert max(abs(a-b) for a,b in zip(uv, game_uv(mesh.uv_layers['BMD_UV'], loop))) < 1e-6
        assert max(abs(a-b) for a,b in zip(color, mesh.color_attributes['BMD_Color'].data[loop].color)) <= 0.501/255
print(f'Validated {len(decoded.vertices)} vertices, {len(decoded.faces)} triangles, UVs and colors; '
      f'textures: {decoded.material_textures}; {len(textures)} sidecar(s). No output written.')
