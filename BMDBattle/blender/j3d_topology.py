"""Map editable Blender polygons back to placed JON surfaces, not vertex IDs."""
from collections import defaultdict
from math import isfinite

from mathutils.kdtree import KDTree

from ..j3d.axes import from_blender
from ..j3d.rebuild import world_triangle
from .j3d_mesh import check_object
from .j3d_tags import MASK_LAYER


def _cyclic(points):
    return min(points[i:] + points[:i] for i in range(3))


def _position(co):
    world = from_blender(co)
    if not all(isfinite(x) for x in world):
        raise ValueError('Non-finite collision vertex')
    return tuple(round(x) if abs(x-round(x)) < 0.004 else x for x in world)


def replacements(obj, instances):
    check_object(obj)
    mesh = obj.data
    fields = {}
    for name in ('j3d_instance', 'j3d_descriptor', 'j3d_face_offset', 'j3d_entry_offset', 'j3d_flags'):
        attr = mesh.attributes.get(name)
        if not attr or attr.domain != 'FACE' or attr.data_type != 'INT':
            raise ValueError(f'Missing source face attribute: {name}')
        fields[name] = attr.data
    positions = [_position(v.co) for v in mesh.vertices]
    original = [[(world_triangle(i, t), t.flags) for t in i.triangles] for i in instances]
    current = defaultdict(list)
    edited_mask = mesh.attributes.get(MASK_LAYER)
    if edited_mask and (edited_mask.domain != 'FACE' or edited_mask.data_type != 'INT'):
        raise ValueError('Incompatible J3D tag mask')
    nearest = None
    mesh.calc_loop_triangles()
    used = set()
    for tri in mesh.loop_triangles:
        face = tri.polygon_index
        idx = fields['j3d_instance'][face].value
        points = tuple(positions[v] for v in tri.vertices)
        used.update(tri.vertices)
        refs = tuple(fields[k][face].value for k in ('j3d_descriptor', 'j3d_face_offset', 'j3d_entry_offset'))
        if refs == (0, 0, 0):
            # Blender initializes custom face attributes to zero on a brand new face.
            if nearest is None:
                nearest = KDTree(sum(map(len, original)))
                for i, triangles in enumerate(original):
                    for corners, _ in triangles:
                        nearest.insert(tuple(sum(p)/3 for p in zip(*corners)), i)
                nearest.balance()
            _, idx, _ = nearest.find(tuple(sum(p)/3 for p in zip(*points)))
            if idx is None:
                raise ValueError('New face has no nearby source surface to inherit')
        elif not (0 <= idx < len(instances) and refs == (instances[idx].descriptor_id,
                  instances[idx].face_offset, instances[idx].entry_offset)):
            raise ValueError(f'Face {face} has incompatible J3D source references')
        flags = fields['j3d_flags'][face].value
        if refs == (0, 0, 0):
            mask = edited_mask.data[face].value if edited_mask else 0
            inherited = instances[idx].triangles[0].flags
            if mask:
                flags = (inherited & ~mask) | flags
            elif flags == 0:
                flags = inherited
        current[idx].append((points, flags))
    if len(used) != len(positions) or any(e.is_loose for e in mesh.edges):
        raise ValueError('J3D stores surfaces: connect or remove loose vertices and edges')
    def signature(triangles):
        return sorted((_cyclic(p), f) for p, f in triangles)
    return {i: current[i] for i, triangles in enumerate(original)
            if signature(current[i]) != signature(triangles)}
