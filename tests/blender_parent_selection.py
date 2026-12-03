"""blender -b --factory-startup --python-exit-code 1 -P <this file> -- <res/MODEL folder>"""
import sys
import tempfile
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import BMDBattle
from BMDBattle.blender.export_bmd import scoped_meshes

assert bpy.app.background and not bpy.data.filepath
folder = Path(sys.argv[sys.argv.index('--') + 1]).resolve()
BMDBattle.register()
ctx = bpy.context
with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    for name in ('check', 'adi'):
        assert bpy.ops.bmdbattle.import_bmd(filepath=str(folder / (name + '.bmd'))) == {'FINISHED'}
        mesh = ctx.active_object
        root = mesh.parent
        root.name = 'Renamed display parent'
        bpy.ops.object.select_all(action='DESELECT')
        mesh.select_set(True)
        ctx.view_layer.objects.active = mesh
        reference = work / (name + '-mesh')
        ctx.scene.bmdbattle_mod_directory = str(reference)
        assert bpy.ops.bmdbattle.export_mod() == {'FINISHED'}
        root.select_set(True)
        ctx.view_layer.objects.active = root
        assert bpy.ops.bmdbattle.preflight_bmd.poll()
        for scope in ('ACTIVE', 'SELECTED'):
            ctx.scene.bmdbattle_export_scope = scope
            assert scoped_meshes(ctx) == [mesh]
        result = work / (name + '-parent')
        ctx.scene.bmdbattle_mod_directory = str(result)
        assert bpy.ops.bmdbattle.export_mod() == {'FINISHED'}
        assert ctx.active_object == root
        def contents(directory):
            return {p.relative_to(directory): p.read_bytes() for p in directory.rglob('*') if p.is_file()}
        assert (result / 'res/MODEL' / (name + '.bmd')).is_file()
        assert contents(result) == contents(reference)
        mesh.select_set(False)
        assert not bpy.ops.bmdbattle.export_mod.poll()
        bpy.data.objects['Cube'].select_set(True)
        assert not bpy.ops.bmdbattle.export_mod.poll()
        print(name, 'parent-active and mesh-active exports identical')
