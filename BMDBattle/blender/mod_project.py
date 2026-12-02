"""Preferences and per-scene settings for a portable PowerBattle mod."""
from pathlib import Path
import re
import stat

import bpy


PACKAGE = __package__.rsplit('.', 1)[0]
RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(10)),
            *(f'lpt{i}' for i in range(10))}


def absolute(value):
    if value.startswith('//') and not bpy.data.filepath:
        raise ValueError('Enregistrer le projet avant d’utiliser un chemin relatif //.')
    result = Path(bpy.path.abspath(value))
    if not result.is_absolute():
        raise ValueError('Choisir un dossier absolu ou relatif au projet //.')
    return result


def game_root(context):
    addon = context.preferences.addons.get(PACKAGE)
    setting = addon.preferences.game_directory if addon and addon.preferences else ''
    return absolute(setting).resolve() if setting else None


def game_folder(context, relative):
    root = game_root(context)
    path = root / relative if root else None
    return path if path is not None and path.is_dir() else None


def target_filename(value):
    name = value.strip().lower()
    if name.endswith('.bmd'):
        name = name[:-4]
    if not re.fullmatch(r'[a-z0-9_][a-z0-9_-]{0,62}', name) or name in RESERVED:
        raise ValueError('Indiquer le nom du BMD cible, sans dossier (ex. obi_wan.bmd).')
    return name + '.bmd'


def mod_root(context):
    value = context.scene.bmdbattle_mod_directory
    if not value:
        raise ValueError('Choisir un dossier de mod distinct du dossier du jeu.')
    root = absolute(value)
    if root.name.casefold() in {'res', 'model', 'tga', 'files'}:
        raise ValueError('Choisir la racine du mod, au-dessus de res/MODEL.')
    if root != root.resolve():
        raise ValueError('Choisir un chemin de mod sans lien ni segment relatif.')
    for path in (root, *root.parents):
        if path.exists() and getattr(path.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('Les jonctions ne sont pas prises en charge pour le dossier du mod.')
        if (path / 'game.exe').is_file():
            raise ValueError('Le dossier du mod doit rester en dehors du jeu.')
    game = game_root(context)
    if game is not None and (root.is_relative_to(game) or game.is_relative_to(root)):
        raise ValueError('Le dossier du mod doit être séparé du dossier du jeu.')
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError('Le dossier de mod doit être vide. Pour une mise à jour, choisir un nouveau dossier.')
    if not root.parent.is_dir():
        raise ValueError('Choisir un dossier dont le dossier parent existe.')
    return root


class BMDBATTLE_AP_mod_project(bpy.types.AddonPreferences):
    bl_idname = PACKAGE

    game_directory: bpy.props.StringProperty(
        name='Dossier du jeu (lecture)', subtype='DIR_PATH',
        description='Racine de l’installation ; modèles, textures et CAD sont lus à cet endroit')

    def draw(self, _context):
        self.layout.prop(self, 'game_directory')


def register():
    bpy.utils.register_class(BMDBATTLE_AP_mod_project)
    bpy.types.Scene.bmdbattle_mod_directory = bpy.props.StringProperty(
        name='Dossier du mod', subtype='DIR_PATH',
        description='Racine vide du dossier à donner au gestionnaire')
    bpy.types.Scene.bmdbattle_mod_target = bpy.props.StringProperty(
        name='BMD cible', description='Nom du modèle à remplacer dans le jeu')


def unregister():
    del bpy.types.Scene.bmdbattle_mod_target
    del bpy.types.Scene.bmdbattle_mod_directory
    bpy.utils.unregister_class(BMDBATTLE_AP_mod_project)
