"""Translate an authored Blender surface into ordinary BMD corner records."""

import math

from ..bmd import authored_static
from ..bmd.rebuild import Triangle
from .uv_values import game_uv
from .model_axes import world_to_game


def build(obj, attribute_loop_request, *, origin=None, texture_plan=None):
    mesh = obj.data
    mesh.calc_loop_triangles()
    if any(edge.is_loose for edge in mesh.edges):
        raise ValueError('Static BMD requires faces; remove loose edges')

    # Native BMD binds one texture per packet. Do not silently flatten multiple
    # materials or pretend that Blender shader graphs are portable.
    materials = {poly.material_index for poly in mesh.polygons}
    if texture_plan is None and len(materials) > 1:
        raise ValueError('A static BMD mesh must use one surface material')
    index = next(iter(materials), 0)
    material = obj.material_slots[index].material if index < len(obj.material_slots) else None
    texture = material.get('bmd_texture_name', '') if material is not None else ''
    if not isinstance(texture, str):
        raise ValueError('BMD texture binding must be a filename')
    diffuse = tuple(material.diffuse_color) if material is not None else (1.0, 1.0, 1.0, 1.0)
    uv = mesh.uv_layers.get('BMD_UV') or mesh.uv_layers.active
    colors = mesh.color_attributes.get('BMD_Color') or mesh.color_attributes.active_color
    if colors is not None and (colors.domain not in ('POINT', 'CORNER')
                               or colors.data_type not in ('FLOAT_COLOR', 'BYTE_COLOR')):
        raise ValueError('BMD vertex colors must use a point or face-corner color attribute')

    # Fresh models use scene coordinates, including the authored object transform.
    # On a reimport, outer scene placement remains separate from BMD coordinates.
    matrix = world_to_game() @ obj.matrix_world if origin is None else None
    points, quantization = [], []
    for vertex in mesh.vertices:
        coord = matrix @ vertex.co if matrix is not None else vertex.co
        rel = tuple(x*511 for x in coord)
        if not all(map(math.isfinite, rel)):
            raise ValueError(f'Vertex {vertex.index+1}: nonfinite position')
        xyz = tuple(math.floor(x+.5) if x >= 0 else math.ceil(x-.5) for x in rel)
        if any(not -512 <= v <= 511 for v in xyz):
            raise ValueError(f'Vertex {vertex.index+1}: position exceeds the signed10 BMD grid; resize or move the mesh')
        points.append(xyz)
        quantization.append(dict(position=vertex.index, encoded_packed=xyz,
                                 max_error_packed_units=max(abs(a-b) for a, b in zip(rel, xyz))))

    requests, triangles, references = {}, [], []
    for tri in mesh.loop_triangles:
        if texture_plan is not None:
            surface = obj.material_slots[tri.material_index].material if tri.material_index < len(obj.material_slots) else None
            references.append(texture_plan.binding(surface, surface.get('bmd_texture_name', '') if surface else ''))
            if references[-1] and uv is None:
                raise ValueError('Ajouter une carte UV au maillage avant l’export du mod.')
            diffuse = tuple(surface.diffuse_color) if surface is not None else (1.0, 1.0, 1.0, 1.0)
        for loop, point in zip(tri.loops, tri.vertices, strict=True):
            if loop in requests:
                continue
            rgba = (tuple(colors.data[point if colors.domain == 'POINT' else loop].color)
                    if colors is not None else diffuse)
            coords = game_uv(uv, loop, flip_other_layers=texture_plan is not None)
            attribute_loop_request(requests, loop, coords, rgba)
        rows = [requests[loop] for loop in tri.loops]
        triangles.append(Triangle(tuple(tri.vertices), tuple(r['uv'] for r in rows),
                                  tuple(r['rgb'] for r in rows)))
    if requests:
        quantization.append(dict(max_rgb_quantization_error=max(
             r['max_rgb_quantization_error'] for r in requests.values())))
    if references:
        texture = references[0]
        if len(set(references)) > 1:
            texture, triangles = texture_plan.compose(triangles, references)
    return authored_static.build(points, triangles, texture, origin=origin, quantization=quantization)
