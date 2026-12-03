"""Preferences and per-scene settings for a portable PowerBattle mod."""
from pathlib import Path
import re
import stat
import os
from contextlib import contextmanager
from tempfile import TemporaryDirectory

import bpy
from bpy.app.translations import pgettext_iface as iface


PACKAGE = __package__.rsplit('.', 1)[0]
RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(10)),
            *(f'lpt{i}' for i in range(10))}


def absolute(value):
    if value.startswith('//') and not bpy.data.filepath:
        raise ValueError(iface('Save the project before using a // path.'))
    result = Path(bpy.path.abspath(value))
    if not result.is_absolute():
        raise ValueError(iface('Choose an absolute folder or a // path relative to the project.'))
    return result


def game_root(context):
    addon = context.preferences.addons.get(PACKAGE)
    setting = addon.preferences.game_directory if addon and addon.preferences else ''
    return absolute(setting).resolve() if setting else None


def game_folder(context, relative):
    root = game_root(context)
    path = root / relative if root else None
    return path if path is not None and path.is_dir() else None


def game_basename(value):
    name = value.strip().lower()
    if not re.fullmatch(r'[a-z0-9_][a-z0-9_-]{0,62}', name) or name in RESERVED:
        raise ValueError(iface('Enter a filename without a path. Use letters, digits, hyphens or underscores.'))
    return name


def target_filename(value):
    return game_basename(value.strip().lower().removesuffix('.bmd')) + '.bmd'


def mod_root(context):
    value = context.scene.bmdbattle_mod_directory
    if not value:
        raise ValueError(iface('Choose a mod output folder outside the game installation.'))
    root = absolute(value)
    if root.name.casefold() in {'res', 'model', 'tga', 'files'}:
        raise ValueError(iface('Choose the mod folder that will contain res.'))
    if root != root.resolve():
        raise ValueError(iface('The mod folder must not contain links.'))
    for path in (root, *root.parents):
        if path.exists() and getattr(path.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(iface('The mod folder must not contain links.'))
        if (path / 'game.exe').is_file():
            raise ValueError(iface('Choose a mod output folder outside the game installation.'))
    game = game_root(context)
    if game is not None and (root.is_relative_to(game) or game.is_relative_to(root)):
        raise ValueError(iface('Choose a mod output folder outside the game installation.'))
    if root.exists() and (not root.is_dir() or any(p.name != 'res' for p in root.iterdir())):
        raise ValueError(iface('Choose an empty mod folder or one containing only its res folder.'))
    if not root.parent.is_dir():
        raise ValueError(iface('The parent of the mod folder must already exist.'))
    return root


@contextmanager
def staged_resources(root):
    """Build off to the side; never replace existing game or mod files."""
    with TemporaryDirectory(prefix='.bmdbattle-', dir=root.parent) as stage:
        ready = Path(stage) / 'res'
        ready.mkdir()
        yield ready
        root.mkdir(exist_ok=True)
        if root.resolve() != root or any(p.name != 'res' for p in root.iterdir()):
            raise ValueError(iface('Choose an empty mod folder or one containing only its res folder.'))
        dest = root / 'res'
        if not dest.exists():
            ready.rename(dest)
            return
        # A mod can contain several exports. Publish only new files, rolling
        # this batch back if a name is taken. Shared identical images can stay.
        files = []
        for src in ready.rglob('*'):
            if not src.is_file():
                continue
            target = dest / src.relative_to(ready)
            if target != target.resolve() or not target.resolve().is_relative_to(root):
                raise ValueError(iface('The mod folder must not contain links.'))
            if target.is_file() and target.parent == dest / 'MODEL/tga' and target.read_bytes() == src.read_bytes():
                continue
            if target.exists():
                raise FileExistsError(iface('File already exists: {path}').format(path=target))
            files.append((src, target))
        added = []
        created = []
        try:
            for src, target in files:
                for parent in reversed(target.parents):
                    if parent.is_relative_to(dest) and not parent.exists():
                        parent.mkdir()
                        created.append(parent)
                if os.name == 'nt':
                    src.rename(target)  # Windows rename never replaces an existing file.
                else:
                    os.link(src, target)
                added.append(target)
        except OSError:
            for path in reversed(added):
                path.unlink()
            for path in reversed(created):
                if not any(path.iterdir()):
                    path.rmdir()
            raise


class BMDBATTLE_AP_mod_project(bpy.types.AddonPreferences):
    bl_idname = PACKAGE

    game_directory: bpy.props.StringProperty(
        name='Game installation folder', subtype='DIR_PATH',
        description='Choose the game folder containing res; BMDBattle reads the original assets here')

    def draw(self, _context):
        self.layout.prop(self, 'game_directory')


def register():
    bpy.utils.register_class(BMDBATTLE_AP_mod_project)
    bpy.types.Scene.bmdbattle_mod_directory = bpy.props.StringProperty(
        name='Mod output folder', subtype='DIR_PATH',
        description='Export game files under res in this folder')
    bpy.types.Scene.bmdbattle_mod_target = bpy.props.StringProperty(
        name='BMD filename', description='Filename of the game model to replace, for example obi_wan.bmd')


def unregister():
    del bpy.types.Scene.bmdbattle_mod_target
    del bpy.types.Scene.bmdbattle_mod_directory
    bpy.utils.unregister_class(BMDBATTLE_AP_mod_project)
