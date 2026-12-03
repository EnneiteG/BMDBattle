"""Recognize Blender's native Delete Vertices result by imported provenance."""
import re
import struct

from ..bmd.vertex_delete import prepare_deletion, require
from .uv_values import game_uv


def _f32(values):
    return struct.pack('<' + len(values)*'f', *values)


def _keys(mesh, elements, domain, names):
    layers = [mesh.attributes.get(name) for name in names]
    for name, layer in zip(names, layers):
        require(layer is not None and layer.domain == domain and layer.data_type == 'INT',
                'Missing BMD source attribute: '+name)
    return [tuple(layer.data[el.index].value for layer in layers) for el in elements]


def _edges(rows):
    return {frozenset((face[i-1], v)) for face in rows for i, v in enumerate(face)}


def prepare_export(obj, bmd, document, expected):
    mesh = obj.data
    require(obj.get('bmd_armature') is None, 'articulated source is unsupported')
    require(not obj.modifiers and not mesh.shape_keys, 'Additional modifiers or shape keys are unsupported')
    require(not expected.warnings, 'source import omitted or misdecoded command triangles')
    require(len(mesh.vertices) == len(expected.vertices)-1, 'requires exactly one deleted position')
    sources = _keys(mesh, mesh.vertices, 'POINT', ('bmd_owner', 'bmd_position'))
    faces = _keys(mesh, mesh.polygons, 'FACE', ('bmd_submesh', 'bmd_face', 'bmd_triangle'))
    uv, colors = mesh.uv_layers.get('BMD_UV'), mesh.color_attributes.get('BMD_Color')
    require(uv is not None and colors is not None and colors.domain == 'CORNER'
            and colors.data_type == 'FLOAT_COLOR', 'Missing original BMD_UV / BMD_Color corner attributes')

    original = dict(zip(expected.vertex_sources, expected.vertices))
    require(len(set(sources)) == len(sources) and original.keys() >= set(sources),
            'unknown or duplicated position provenance')
    missing, = original.keys() - set(sources)
    require(all(_f32(vertex.co) == _f32(original[source]) for vertex, source in zip(mesh.vertices, sources)),
            'surviving position changed')
    candidate = prepare_deletion(bmd, document, missing)

    original_faces = {}
    for key, face, uvs, rgba, material in zip(expected.face_sources, expected.faces,
                                              expected.face_uvs, expected.face_colors, expected.face_material_indices):
        keys = tuple(expected.vertex_sources[i] for i in face)
        original_faces[key] = (keys, uvs, rgba, material)
    wanted = original_faces.keys() - candidate.removed_faces
    require(len(set(faces)) == len(faces) and wanted == set(faces),
            'face provenance differs from the surviving triangles of native vertex deletion')
    for poly, source in zip(mesh.polygons, faces):
        keys, uvs, rgba, material = original_faces[source]
        current = tuple(sources[i] for i in poly.vertices)
        require(len(current) == 3 and current[0] in keys, 'surviving face has different point identities')
        start = keys.index(current[0])
        order = tuple((start+i) % 3 for i in range(3))
        require(current == tuple(keys[i] for i in order), 'surviving face orientation or point identities changed')
        require(poly.material_index == material and material < len(mesh.materials)
                and mesh.materials[material] is not None, 'surviving material changed')
        slot = mesh.materials[material]
        require(slot.get('bmd_texture_name', expected.material_textures[material]) == expected.material_textures[material]
                and ('bmd_texture_name' in slot or slot.name == expected.material_names[material]
                     or re.sub(r'\.\d{3}$', '', slot.name) == expected.material_names[material]),
                'surviving texture association changed')
        for loop, i in zip(poly.loop_indices, order):
            require(_f32(game_uv(uv, loop)) == _f32(uvs[i]) and _f32(colors.data[loop].color) == _f32(rgba[i]),
                    'surviving UV or color changed')
    old_edges = _edges(row[0] for row in original_faces.values())
    surviving_edges = _edges(original_faces[key][0] for key in wanted)
    current_edges = {frozenset(sources[i] for i in edge.vertices) for edge in mesh.edges}
    # Native vertex deletion can leave wire edges between surviving points.
    # BMD has no wire-edge records. Allow existing edges, never newly added ones.
    require(len(current_edges) == len(mesh.edges) and surviving_edges <= current_edges <= old_edges,
            'unexpected wire edges or edges missing from surviving faces')
    return candidate
