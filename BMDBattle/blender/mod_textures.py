"""Images explicitly selected for export, and immutable game texture resources."""
from array import array
from hashlib import sha256
import math
from pathlib import Path
from struct import pack

import bpy

from ..bmd import materials
from ..bmd.authored_static import DEFAULT_PC_TEXTURE, _texture_bytes
from ..bmd.rebuild import Triangle
from . import mod_project, texture_atlas


def texture_resource(reference):
    if not reference or '\\' in reference or Path(reference).name != reference:
        raise ValueError(f'Nom de ressource invalide : {reference!r}.')
    return mod_project.target_filename(Path(reference).stem)[:-4] + '.tga'


def selected_image(material):
    if material is None:
        return None
    if material.bmdbattle_image is not None:
        return material.bmdbattle_image
    nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else ()
    images = [node.image for node in nodes if node.type == 'TEX_IMAGE' and node.image]
    if material.get('bmd_material_schema') == 2 and len(images) == 1:
        return images[0]
    if images:
        raise ValueError(f'{material.name} : choisir explicitement une Image BMD ; les shaders ne sont pas exportés.')
    return None


def pixels(image):
    width, height = image.size
    if (image.source not in {'FILE', 'GENERATED'} or image.type != 'IMAGE'
            or not width or not height or max(width, height) > 4096 or image.channels not in {3, 4}
            or image.alpha_mode not in {'STRAIGHT', 'NONE'}):
        raise ValueError(f'{image.name} : utiliser une image RGB/RGBA simple, alpha droit, au plus 4 096 px.')
    values = array('f', [0]) * len(image.pixels)
    if len(values) != 4 * width * height:
        raise ValueError(f'{image.name} : les pixels RGBA ne sont pas disponibles.')
    image.pixels.foreach_get(values)
    # Byte buffers expose encoded channel values. Float buffers expose linear
    # colors (unless explicitly numerical); recover the standard sRGB bytes.
    space = image.colorspace_settings.name
    if space not in {'sRGB', 'Non-Color', 'Linear Rec.709'}:
        raise ValueError(f'{image.name} : choisir sRGB, Linéaire Rec.709 ou Non-Color.')
    encode = space == 'Linear Rec.709' or (image.is_float and space == 'sRGB')
    out = bytearray(len(values))
    for i, value in enumerate(values):
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f'{image.name} : conversion HDR non prise en charge.')
        if i % 4 == 3:
            if image.alpha_mode == 'NONE':
                value = 1
        elif encode:
            value = 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
        out[(i // 4) * 4 + (2 - i % 4 if i % 4 < 3 else 3)] = math.floor(value * 255 + 0.5)
    stride = width * 4
    return width, height, tuple(bytes(out[i:i + stride]) for i in range(len(out) - stride, -1, -stride))


def encode_tga(raster):
    width, height, rows = raster
    return (pack('<BBB9xHHBB', 0, 0, 2, width, height, 32, 8)
            + b''.join(reversed(rows)) + texture_atlas._FOOTER)


def read_image(path):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        image.colorspace_settings.name = 'Non-Color'
        image.alpha_mode = 'STRAIGHT'
        return pixels(image)
    finally:
        bpy.data.images.remove(image)


class TexturePlan:
    def __init__(self, game_textures):
        self.game_textures = game_textures
        self.bindings = {}
        self.rasters = {}
        self.dependencies = {}
        self.stock = {}

    def game_texture(self, name):
        if name not in self.stock:
            candidates = ([path for path in self.game_textures.iterdir()
                           if path.name.casefold() == name and path.is_file()]
                          if self.game_textures else [])
            if len(candidates) > 1:
                raise ValueError(f'Plusieurs textures du jeu portent le nom {name}.')
            self.stock[name] = next(iter(candidates), None)
        return self.stock[name]

    def add(self, name, data):
        previous = self.dependencies.setdefault(name, data)
        if previous != data:
            raise ValueError(f'Deux images différentes portent le même nom : {name}.')
        game = self.game_texture(name)
        if game and game.read_bytes() != data:
            raise ValueError(f'L’image personnalisée entrerait en conflit avec le jeu : {name}.')

    def binding(self, material, reference):
        # A plain new mesh still uses the established stock texture, but only
        # if the selected game supplies it. Other named references are resolved
        # through the model's imported image or the game texture folder.
        reference = reference or DEFAULT_PC_TEXTURE
        key = (material, reference)
        if key in self.bindings:
            return self.bindings[key]
        name = texture_resource(reference)
        image = selected_image(material)
        game = self.game_texture(name)
        result = reference
        if image is None:
            if game is None:
                label = material.name if material else 'Surface'
                raise ValueError(f'{label} : texture {name} absente ; choisir une Image BMD ou le dossier du jeu.')
        else:
            raster = self.rasters.get(image)
            if raster is None:
                raster = self.rasters[image] = pixels(image)
            if game is None or raster != read_image(game):
                packed = bytes(image.packed_file.data) if image.packed_file and not image.is_dirty else None
                token = materials.atlas_token(reference)
                if packed and token and sha256(packed).hexdigest().startswith(token):
                    self.add(name, packed)
                else:
                    data = encode_tga(raster)
                    stem = 'bmd_i_' + sha256(data).hexdigest()[:20]
                    result = stem + '.bmp'
                    self.add(stem + '.tga', data)
        self.bindings[key] = result
        if image is not None:
            self.rasters[result] = raster
        return result

    def compose(self, triangles, references):
        sources = {}
        for ref in sorted(set(references)):
            raster = self.rasters.get(ref)
            if raster is None:
                raster = read_image(self.game_texture(texture_resource(ref)))
            sources[ref] = raster
        rows = [(ref, tuple(zip(tri.points, tri.uvs, tri.rgb, strict=True)))
                for tri, ref in zip(triangles, references, strict=True)]
        name, data, mapped = texture_atlas.pack_tiles(sources, rows)
        self.add(name, data)
        return name[:-4] + '.bmp', [Triangle(*map(tuple, zip(*row))) for _, row in mapped]

    @staticmethod
    def uv(uv, index):
        if uv is None:
            return (0.0, 0.0)
        u, v = uv.data[index].uv
        return (u, 1.0 - v) if uv.name != 'BMD_UV' else (u, v)


def rewrite_native(model, by_reference, data):
    """Change only the external name in the native packet headers."""
    updated = bytearray(data)
    for node in model.submeshes:
        reference = node.texture
        if node.C0 and reference in by_reference and by_reference[reference] != reference:
            start = node.entry_offset + 0x48
            updated[start:start + 32] = _texture_bytes(by_reference[reference]).ljust(32, b'\0')
    return bytes(updated)
