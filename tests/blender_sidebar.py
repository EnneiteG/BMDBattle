"""Run with blender -b --factory-startup -P tests/blender_sidebar.py after installation."""
import bpy
import addon_utils
import struct
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

addon = 'bl_ext.user_default.bmdbattle'
assert bpy.app.background and not bpy.data.filepath, 'Use a fresh background session'
assert addon_utils.enable(addon, default_set=True)
assert addon_utils.check(addon) == (True, True)
ui = sys.modules[addon + '.blender.ui']
scene = bpy.context.scene
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    game = root / 'game'
    game.mkdir()
    bpy.context.preferences.addons[addon].preferences.game_directory = str(game)
    scene.bmdbattle_mod_directory = str(root / 'mod')
    scene.bmdbattle_mod_target = 'test_cube.bmd'
    cube = bpy.context.active_object
    mat = bpy.data.materials.new('Test')
    cube.data.materials.clear()
    cube.data.materials.append(mat)
    image = bpy.data.images.new('cube', width=8, height=8)
    image.filepath_raw = str(root / 'cube.png')
    image.file_format = 'PNG'
    image.save()
    image = bpy.data.images.load(image.filepath_raw, check_existing=False)
    image.alpha_mode = 'STRAIGHT'
    mat.bmdbattle_image = image
    assert bpy.ops.bmdbattle.export_mod() == {'FINISHED'}
    res = root / 'mod/res'
    model = res / 'MODEL/test_cube.bmd'
    orig = model.read_bytes()
    assert orig and list((res/'MODEL/tga').glob('*.tga'))
    assert bpy.ops.bmdbattle.export_level_fbx(to_mod=True, level_name='fed') == {'FINISHED'}
    assert (res / 'level/jpx/fed/fed.fbx').read_bytes().startswith(b'Kaydara FBX')
    path = root / 'fed.pwr'
    path.write_bytes(struct.pack('<IhhhH', 0, 0, 0, 0, 0))
    assert bpy.ops.bmdbattle.import_pwr(filepath=str(path), previews=False) == {'FINISHED'}
    assert bpy.ops.bmdbattle.export_pwr(to_mod=True) == {'FINISHED'}
    assert (res / 'level/powerups/fed.pwr').read_bytes() == path.read_bytes()
    assert model.read_bytes() == orig and not list(game.iterdir())
    try:
        bpy.ops.bmdbattle.export_pwr(to_mod=True)
    except RuntimeError as err:
        assert 'fed.pwr' in str(err)
    else:
        raise AssertionError('duplicate output accepted')

    calls = []
    class Layout:
        def box(self): return self
        def prop(self, obj, key, **kw): calls.append(key)
        def label(self, **kw): calls.append(kw['text'])
        def operator(self, op, **kw):
            calls.append(op)
            return SimpleNamespace()
    ui.BMDBATTLE_PT_open.draw(SimpleNamespace(layout=Layout()), bpy.context)
    assert calls[:2] == ['game_directory','bmdbattle_mod_directory'], calls
    assert [calls.index(i) for i in ('BMD','FBX','.pwr','Armatures')] == sorted(calls.index(i) for i in ('BMD','FBX','.pwr','Armatures'))
    assert bpy.ops.bmdbattle.create_humanoid() == {'FINISHED'}
    rig = bpy.context.active_object
    cube.select_set(True)
    bpy.context.view_layer.objects.active = cube
    assert bpy.ops.bmdbattle.prepare_humanoid_mesh() == {'FINISHED'}
    assert any(mod.object == rig for mod in cube.modifiers if mod.type == 'ARMATURE')
    assert cube.vertex_groups and not any(vertex.groups for vertex in cube.data.vertices)
    view = bpy.context.preferences.view
    for locale, wanted in [('fr_FR','Dossier de sortie du mod'), ('en_US','Mod output folder')]:
        view.language = locale
        view.use_translate_interface = True
        translated = bpy.app.translations.pgettext_iface('Mod output folder')
        print(locale,bpy.app.translations.locale,translated)
        assert translated == wanted
        assert bpy.app.translations.pgettext_iface('Export BMD to mod', 'Operator') == (
            'Exporter le BMD vers le mod' if locale == 'fr_FR' else 'Export BMD to mod')
    print('PASS: sidebar, languages, BMD with texture, level FBX and PWR in one mod, duplicate refused')
