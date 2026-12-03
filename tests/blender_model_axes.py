"""blender -b --factory-startup --python-exit-code 1 -P <this file> -- <res/MODEL folder>"""
import sys
import tempfile
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from BMDBattle.blender import export_bmd, import_bmd

assert bpy.app.background and not bpy.data.filepath
folder = Path(sys.argv[sys.argv.index('--') + 1]).resolve()
import_bmd.register()
with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    renamed = work / 'arbitrary.bmd'
    renamed.write_bytes((folder / 'check.bmd').read_bytes())
    paths = [folder / f'{name}.bmd' for name in ('check', 'force_1', 'gate', 'adi')] + [renamed]
    for path in paths:
        assert bpy.ops.bmdbattle.import_bmd(filepath=str(path), texture_directory=str(folder / 'tga')) == {'FINISHED'}
        assert bpy.context.active_object.name == path.stem
    scene = str(work / 'axes.blend')
    bpy.ops.wm.save_as_mainfile(filepath=scene)
    bpy.ops.wm.open_mainfile(filepath=scene)
    for path in paths:
        obj = bpy.data.objects[path.stem]
        up = obj.matrix_world.to_3x3() @ Vector((0, 1, 0))
        assert (up - Vector((0, 0, 1))).length < 1e-6
        assert obj.parent.users_collection == obj.users_collection
        rig = obj.get('bmd_armature')
        assert (rig is not None) == (path.stem == 'adi')
        if rig:
            assert rig.parent == obj.parent
        assert export_bmd.source_mesh(bpy.context, obj, auto=True).serialize() == path.read_bytes()
        print(path.name, 'world up', tuple(up), 'byte-identical')

    # A new Blender mesh must also return upright after its first BMD export.
    points = [(0, 0, 0), (0.25, 0, 0), (0, 0, 0.75)]
    mesh = bpy.data.meshes.new('triangle')
    mesh.from_pydata(points, [], [(0, 1, 2)])
    obj = bpy.data.objects.new('triangle', mesh)
    bpy.context.collection.objects.link(obj)
    source = work / 'triangle.bmd'
    source.write_bytes(export_bmd.source_mesh(bpy.context, obj, auto=True).serialize())
    imported, _ = import_bmd.import_bmd(bpy.context, str(source))
    for v, point in zip(imported.data.vertices, points, strict=True):
        assert (imported.matrix_world @ v.co - Vector(point)).length <= 0.5 / 511
