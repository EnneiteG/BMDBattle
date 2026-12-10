"""Installed extension in background Blender; pass the path to stock ruins.j3d after --."""
from collections import Counter
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import addon_utils
import bmesh
import bpy


assert bpy.app.background and not bpy.data.filepath
assert addon_utils.enable('bl_ext.user_default.bmdbattle', default_set=True)
from bl_ext.user_default.bmdbattle.j3d import collision
from bl_ext.user_default.bmdbattle.blender import j3d_tags

source = Path(sys.argv[sys.argv.index('--') + 1]).resolve()
assert bpy.ops.bmdbattle.import_j3d(filepath=str(source)) == {'FINISHED'}
obj = bpy.context.active_object
mesh = obj.data
bank = {10890, 11226, 11227, 11240, 11241, 12047, 12048, 12071, 12077, 12078,
        12529, 12530, 12543, 12544}
water = 13357
changes = {(mesh.attributes['j3d_instance'].data[n].value,
            mesh.attributes['j3d_triangle'].data[n].value): 0 for n in bank}
assert all(mesh.attributes['j3d_flags'].data[n].value == 0x10000 for n in bank)
assert mesh.attributes['j3d_flags'].data[water].value == 0x22005
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_mode(type='FACE')
bpy.ops.mesh.select_all(action='DESELECT')
bm = bmesh.from_edit_mesh(mesh)
for f in bm.faces:
    if f.index in bank or f.index == water:
        f.select_set(True)
bmesh.update_edit_mesh(mesh)


def panel_strings():
    strings = []
    class Layout:
        def box(self): return self
        def row(self, **kw): return self
        def prop(self, *args, **kw): strings.append(kw['text'])
        def label(self, **kw): strings.append(kw['text'])
        def operator(self, op, **kw):
            strings.append(kw['text'])
            return SimpleNamespace()
    j3d_tags.draw(Layout(), bpy.context)
    return strings


view = bpy.context.preferences.view
view.language = 'fr_FR'
view.use_translate_interface = True
strings = panel_strings()
assert 'Glissade de pente   14/15' in strings and 'Surface liquide   1/15' in strings
assert 'Activer sur toutes' in strings and 'Retirer de toutes' in strings
bpy.context.window_manager.bmdbattle_j3d_tag_details = True
assert '0x00022005 × 1' in panel_strings()

def set_tag(tag, enabled):
    assert bpy.ops.bmdbattle.set_j3d_face_tag(tag=tag, enabled=enabled) == {'FINISHED'}

set_tag('SLOPE', True)  # Mixed: now also on the water face.
set_tag('SLOPE', False)
bm = bmesh.from_edit_mesh(mesh)
layer = bm.faces.layers.int['j3d_flags']
bm.faces.ensure_lookup_table()
assert bm.faces[water][layer] == 0x22005
assert all(bm.faces[n][layer] == 0 for n in bank)
assert 'Glissade de pente   0/15' in panel_strings()
bpy.ops.object.mode_set(mode='OBJECT')
with tempfile.TemporaryDirectory() as temp:
    target = Path(temp) / 'bank.j3d'
    assert bpy.ops.bmdbattle.export_j3d(filepath=str(target)) == {'FINISHED'}
    def slope_faces(path):
        return sum(bool(t.flags & 0x10000) for inst in collision.decode(path.read_bytes())
                   for t in inst.triangles)
    assert slope_faces(source) - slope_faces(target) == 14
bpy.ops.object.mode_set(mode='EDIT')
assert bpy.ops.bmdbattle.select_j3d_face_tag(tag='LIQUID') == {'FINISHED'}
bm = bmesh.from_edit_mesh(mesh)
layer = bm.faces.layers.int['j3d_flags']
assert all(f.select == bool(f[layer] & 0x20000) for f in bm.faces)

# Explicitly turn liquid off on a new, unmarked face over this water surface.
bpy.ops.mesh.select_all(action='DESELECT')
bm = bmesh.from_edit_mesh(mesh)
points = ((220.64,-126.56,25.76), (220.96,-126.56,25.76), (220.64,-126.88,25.76))
new = bm.faces.new([bm.verts.new(p) for p in points])
new.select_set(True)
bmesh.update_edit_mesh(mesh)
set_tag('LIQUID', False)
bpy.ops.object.mode_set(mode='OBJECT')

def surfaces(data, overrides=None):
    result = Counter()
    for inst in collision.decode(data):
        for t in inst.triangles:
            pts = tuple(tuple(a+b for a,b in zip(p, inst.placement)) for p in t.vertices)
            flags = (overrides or {}).get((inst.instance_id, t.index), t.flags)
            result[pts, inst.normal, flags] += 1
    return result

with tempfile.TemporaryDirectory() as temp:
    blend = Path(temp) / 'local-tags.blend'
    assert bpy.ops.wm.save_as_mainfile(filepath=str(blend)) == {'FINISHED'}
    assert bpy.ops.wm.open_mainfile(filepath=str(blend)) == {'FINISHED'}
    target = Path(temp) / 'local-tags.j3d'
    assert bpy.ops.bmdbattle.export_j3d(filepath=str(target)) == {'FINISHED'}
    expected = surfaces(source.read_bytes(), changes)
    actual = surfaces(target.read_bytes())
    assert not (expected - actual), 'A face, flag or original normal changed unexpectedly'
    extra = actual - expected
    assert sum(extra.values()) == 1
    assert next(iter(extra))[2] == 0x2005, extra
    print('PASS: 14 local slope tags removed; all neighbors and normals preserved; '
          'new face inherited unknown bits, not liquid; export after reopening without rebuild option')
