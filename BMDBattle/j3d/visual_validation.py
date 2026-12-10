"""Fingerprint persistent visual content; viewport selection and names are free."""
import hashlib
import json
from pathlib import Path

import bpy
import numpy as np


def _surface(material):
    if not material or not material.node_tree or material.animation_data:
        raise ValueError('Missing or animated read-only visual material')
    tree = material.node_tree
    if tree.animation_data:
        raise ValueError('Animated read-only visual shader')
    nodes = []
    for node in tree.nodes:
        inputs = []
        for socket in node.inputs:
            if hasattr(socket, 'default_value'):
                value = socket.default_value
                inputs.append(tuple(value) if hasattr(value, '__iter__') else value)
        image = getattr(node, 'image', None)
        binding = None
        if image:
            if image.is_dirty:
                raise ValueError(f'Edited read-only visual texture: {image.name}')
            binding = (str(Path(bpy.path.abspath(image.filepath)).resolve()), image.source,
                       image.colorspace_settings.name, image.alpha_mode)
        settings = [getattr(node, key, None) for key in
                    ('extension', 'interpolation', 'projection', 'layer_name', 'blend_type')]
        nodes.append((node.name, node.bl_idname, node.mute, inputs, binding, settings))
    links = sorted((link.from_node.name, link.from_socket.identifier,
                    link.to_node.name, link.to_socket.identifier) for link in tree.links)
    return (material.get('j3d_material_id'), material.diffuse_color[:],
            material.surface_render_method, sorted(nodes), links)


def fingerprint(collection):
    digest = hashlib.sha256()

    def field(value):
        digest.update(json.dumps(value, separators=(',', ':')).encode() + b'\0')

    def array(items, key, dtype, width=1):
        buf = np.empty(len(items) * width, dtype=dtype)
        items.foreach_get(key, buf)
        field(buf.size)
        digest.update(buf)

    if collection.children:
        raise ValueError('Unexpected subcollection in read-only visual geometry')
    field(collection.get('j3d_dependencies'))
    seen = set()
    surfaces = {}
    for obj in sorted(collection.objects, key=lambda o: str(o.get('j3d_visual_id'))):
        identity = obj.get('j3d_visual_id')
        if (not identity or identity in seen or obj.type != 'MESH' or obj.parent
                or obj.modifiers or obj.constraints or obj.animation_data or obj.vertex_groups
                or obj.data.shape_keys or obj.data.animation_data or obj.mode != 'OBJECT'):
            raise ValueError(f'Unsupported change to read-only J3D visual: {obj.name}')
        seen.add(identity)
        field((identity, [list(row) for row in obj.matrix_basis]))
        mesh = obj.data
        array(mesh.vertices, 'co', 'f', 3)
        array(mesh.edges, 'vertices', 'i', 2)
        array(mesh.loops, 'vertex_index', 'i')
        array(mesh.polygons, 'loop_start', 'i')
        array(mesh.polygons, 'material_index', 'i')
        array(mesh.polygons, 'use_smooth', '?')
        field(sorted((a.name, a.domain, a.data_type) for a in mesh.attributes
                     if not a.name.startswith(('.select_', '.hide_'))))
        for layer in mesh.uv_layers:
            field((layer.name, layer.active_render))
            array(layer.uv, 'vector', 'f', 2)
        for attr in mesh.color_attributes:
            array(attr.data, 'color', 'f', 4)
        if 'j3d_strip_offset' in mesh.attributes:
            array(mesh.attributes['j3d_strip_offset'].data, 'value', 'i')
        for slot in obj.material_slots:
            mat = slot.material
            if mat not in surfaces:
                surfaces[mat] = _surface(mat)
            field((slot.link, surfaces[mat]))
    return digest.hexdigest()
