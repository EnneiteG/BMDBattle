"""Static remaster FBX preview and dependency inventory for a JPB level.

The J3D supplies gameplay, not the remaster's render mesh. CAM, both PWR
layouts are inventoried; a legacy JPX supplies the preview if FBX is absent. Textures are
linked, not packed. No animation, visibility passes or visual writes.
"""
import hashlib
import json
from pathlib import Path

import bpy
import numpy as np

from .visual_fbx import read_fbx
from .visual_jpx import read_jpx
from .visual_validation import fingerprint
from ..blender.level_pwr import records as powerups


def _find(parent, name):
    path = parent / name
    if path.exists() or not parent.is_dir():
        return path
    return next((p for p in parent.iterdir() if p.name.casefold() == name.casefold()), path)


def _record(path):
    entry = {'path': str(path), 'present': path.is_file()}
    if entry['present']:
        with path.open('rb') as stream:
            entry['sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
        entry['size'] = path.stat().st_size
    return entry


def _material(name, mid, image_path, images, warnings):
    mat = bpy.data.materials.new(name or 'Untextured')
    mat['j3d_material_id'] = str(mid)
    mat.use_nodes = True
    tree = mat.node_tree
    tree.nodes.clear()
    out = tree.nodes.new('ShaderNodeOutputMaterial')
    emission = tree.nodes.new('ShaderNodeEmission')
    tree.links.new(emission.outputs[0], out.inputs['Surface'])
    if image_path:
        if image_path not in images:
            try:
                images[image_path] = bpy.data.images.load(str(image_path), check_existing=True)
            except RuntimeError as exc:
                warnings.append(f'Texture unreadable: {image_path}: {exc}')
                images[image_path] = None
        if images[image_path]:
            tex = tree.nodes.new('ShaderNodeTexImage')
            tex.image = images[image_path]
            color = tree.nodes.new('ShaderNodeVertexColor')
            color.layer_name = 'Level Color'
            lighting = tree.nodes.new('ShaderNodeMixRGB')
            lighting.blend_type = 'LIGHTEN'
            lighting.inputs[0].default_value = 1
            lighting.inputs[2].default_value = (.1, .1, .1, 1)
            tree.links.new(color.outputs['Color'], lighting.inputs[1])
            multiply = tree.nodes.new('ShaderNodeMixRGB')
            multiply.blend_type = 'MULTIPLY'
            multiply.inputs[0].default_value = 1
            tree.links.new(tex.outputs['Color'], multiply.inputs[1])
            tree.links.new(lighting.outputs[0], multiply.inputs[2])
            tree.links.new(multiply.outputs[0], emission.inputs['Color'])
    return mat


def _populate(collection, mesh_rows, materials):
    for row in mesh_rows:
        mesh = bpy.data.meshes.new(row.name)
        obj = bpy.data.objects.new(row.name, mesh)
        collection.objects.link(obj)
        obj['j3d_visual_id'] = row.identity
        mesh.vertices.add(len(row.points))
        mesh.vertices.foreach_set('co', row.points.astype('f').ravel())
        mesh.loops.add(len(row.indices))
        mesh.loops.foreach_set('vertex_index', row.indices.astype('i'))
        mesh.polygons.add(len(row.ends))
        mesh.polygons.foreach_set('loop_start', np.r_[0, row.ends[:-1] + 1].astype('i'))
        for mid in row.slots:
            mesh.materials.append(materials[mid])
        mesh.polygons.foreach_set('material_index', row.material_ids)
        if row.uv is not None:
            mesh.uv_layers.new(name='Level UV').uv.foreach_set('vector', row.uv.ravel())
        if row.colors is not None:
            attr = mesh.color_attributes.new(name='Level Color', type='FLOAT_COLOR', domain='CORNER')
            attr.data.foreach_set('color', row.colors.ravel())
        if row.strip_offsets is not None:
            attr = mesh.attributes.new('j3d_strip_offset', 'INT', 'FACE')
            attr.data.foreach_set('value', row.strip_offsets)
        mesh.update(calc_edges=True)


def build_visual(data, source_path, collection) -> list[str]:
    """Populate an empty visual collection; missing sidecars permit collision work."""
    if collection.objects or collection.children:
        raise ValueError('A dedicated empty visual collection is required')
    source = Path(source_path).resolve()
    level = source.stem.lower()
    root = source.parent.parent if source.parent.name.lower() == 'w3d' else source.parent
    jpx = _find(root, 'jpx')
    folder = _find(jpx, level)
    files = {'fbx': _find(folder, level + '.fbx'), 'jpx': _find(folder, level + '.jpx'),
             'cam': _find(_find(root, 'CAMERAS'), level + '.cam')}
    for key, suffix in [('pwr_1p', '.pwr'), ('pwr_2p', '2.pwr')]:
        files[key] = _find(_find(root, 'powerups'), level + suffix)
    inventory = {'j3d': {'path': str(source), 'size': len(data),
                          'sha256': hashlib.sha256(data).hexdigest()}}
    warnings = []
    for key, path in files.items():
        if not path.is_file():
            adjacent = _find(source.parent, path.name)
            if adjacent.is_file():
                files[key] = path = adjacent
        entry = inventory[key] = _record(path)
        if not entry['present']:
            warnings.append(f'Missing {key}: {path}')
        elif key.startswith('pwr'):
            try:
                entry['records'] = len(powerups(path.read_bytes()))
            except ValueError as exc:
                warnings.append(f'{path.name}: {exc}')
    textures = inventory['textures'] = {}
    fbx = files['fbx']
    visual = fbx if fbx.is_file() else files['jpx']
    if visual.is_file():
        known = ('arena core corus1 corus2 fed hangar marsh mini1 mini2 mini3 mini4 '
                 'palace ruins streets tato theed train1 train2 train3 train4 train5 train6 train7').split()
        if level not in known:
            warnings.append(f'No retail visual placement for {level}; preview omitted')
        else:
            stores = (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.images)
            before = [set(store) for store in stores]
            try:
                if visual == fbx:
                    definitions, mesh_rows = read_fbx(fbx, level, warnings)
                else:
                    warnings.append('Using legacy JPX visual geometry')
                    definitions, mesh_rows = read_jpx(visual, level)
                materials, images = {}, {}
                for mid, (name, filename) in definitions.items():
                    if filename and filename not in textures:
                        stem = Path(filename).stem
                        locations = [visual.parent, _find(jpx, 'fed')] if level == 'arena' else [visual.parent]
                        locations.append(_find(root, '3ds'))
                        choices = [_find(loc, leaf) for loc in locations for leaf in (filename, stem + '.tga')]
                        path = next((p for p in choices if p.is_file()), choices[0])
                        textures[filename] = _record(path)
                        if not textures[filename]['present']:
                            warnings.append(f'Missing texture: {filename}')
                    tex = textures.get(filename, {})
                    image_path = tex.get('path') if tex.get('present') else None
                    materials[mid] = _material(name, mid, image_path, images, warnings)
                _populate(collection, mesh_rows, materials)
            except Exception as exc:
                for store, original in zip(stores, before):
                    for block in set(store) - original:
                        store.remove(block)
                warnings.append(f'Visual preview omitted ({visual.name}): {exc}')
    collection['j3d_dependencies'] = json.dumps(inventory, ensure_ascii=False, sort_keys=True)
    collection['j3d_visual_baseline'] = fingerprint(collection)
    return warnings


def validate_visual(collection):
    """Raise for changed geometry, surface bindings, membership or placement."""
    try:
        current = fingerprint(collection)
    except (AttributeError, RuntimeError, TypeError) as exc:
        raise ValueError(f'Unsupported change to read-only J3D visual: {exc}') from exc
    if collection.get('j3d_visual_baseline') != current:
        raise ValueError('Read-only J3D visual geometry, placement, material or source reference changed')
