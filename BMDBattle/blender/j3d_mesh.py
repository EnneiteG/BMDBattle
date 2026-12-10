"""Editable collision faces with stable source identities in Blender mesh attributes."""
from array import array
import math
from struct import unpack_from

import bpy
from mathutils import Matrix

from ..j3d.axes import from_blender, to_blender
from ..j3d.collision import vertex_steps
from ..j3d.seams import weld


def _layout(instances):
    vertices, offsets, faces, records = [], [], [], []
    for instance in instances:
        indices = {}
        for triangle in instance.triangles:
            face = []
            # A quad is a pair of strip triangles; coincident but independently
            # encoded corners must remain distinct vertices in Edit Mode.
            corners = (0, 1, 2) if triangle.index == 0 else (3, 2, 1)
            for corner, local, offset in zip(corners, triangle.vertices, triangle.vertex_offsets):
                if corner not in indices:
                    indices[corner] = len(vertices)
                    vertices.append(tuple(a + b for a, b in zip(instance.placement, local)))
                    offsets.append(-1 if offset is None else offset)
                face.append(indices[corner])
            faces.append(tuple(face))
            records.append((instance, triangle))
    return vertices, offsets, faces, records


def _identity(instance, triangle):
    return (instance.instance_id, triangle.index, instance.descriptor_id,
            instance.face_offset, instance.entry_offset)


_IDS = ('j3d_instance', 'j3d_triangle', 'j3d_descriptor', 'j3d_face_offset', 'j3d_entry_offset')


def _signed(value):
    return value - 2**32 if value >= 2**31 else value


def build(instances, collection, source=None, weld_seams=False):
    vertices, offsets, faces, records = _layout(instances)
    # These are distinct engine tests, not a visual-material classification.
    def query_bits(instance):
        if source is None:
            return 0
        if instance.part_offset is None:
            return unpack_from('<I', source, instance.face_offset)[0] & 0x40000000
        return unpack_from('<I', source, instance.face_offset + 4)[0] & 0xe0000000

    queries = [query_bits(i) for i, _ in records]
    skip = [bool(q & 0xc0000000) for q in queries]
    liquid = [bool(t.flags & 0x20000) for i, t in records]
    if weld_seams:
        def part_class(i):
            if i.part_offset is None:
                return 'direct'
            if source and unpack_from('<I', source, i.part_offset)[0] & 0x20000000:
                return i.placement, i.entry_offset
            return 'static'
        roles = [(t.flags, q, part_class(i)) for (i, t), q in zip(records, queries)]
        kept, faces = weld(vertices, faces, roles)
        vertices = [vertices[n] for n in kept]
    mesh = bpy.data.meshes.new('JONCHUNK')
    obj = bpy.data.objects.new('J3D Collision', mesh)
    collection.objects.link(obj)
    mesh.from_pydata([to_blender(point) for point in vertices], [], faces)
    mesh.update()
    if weld_seams:
        obj['j3d_welded'] = True
    else:
        mesh.attributes.new('j3d_vertex_offset', 'INT', 'POINT').data.foreach_set('value', array('i', offsets))
    for name, mask in [('j3d_source_liquid', liquid), ('j3d_source_skips_raycast', skip)]:
        mesh.attributes.new(name, 'BOOLEAN', 'FACE').data.foreach_set('value', mask)
    values = [(*_identity(i, t), t.flags) for i, t in records]
    for col, key in enumerate((*_IDS, 'j3d_flags')):
        attr = mesh.attributes.new(key, 'INT', 'FACE')
        attr.data.foreach_set('value', array('i', (_signed(row[col]) for row in values)))
    obj.display_type = 'WIRE'
    obj.color = (0.25, 0.9, 0.35, 1)
    return obj


def _local_edit(index, world, instance, offset, snap):
    label = f'Collision vertex {index}'
    if offset is None:
        raise ValueError(f'{label}: implicit corners and direct quad vertices are read-only')
    local = tuple(x - origin for x, origin in zip(world, instance.placement))
    max_height = min(instance.cell_top, 256 * instance.height_units)
    for axis, value, limit in zip(('X', 'Z', 'Y'), local, (256, max_height, 256)):
        if not -0.004 <= value <= limit + 0.004:
            raise ValueError(f'{label} ({offset:#x}): outside its source cell on Blender {axis}; '
                             'move it back inside the original cell')
    steps = vertex_steps(instance.height_units)
    nearest = tuple(round(v / step) * step for v, step in zip(local, steps))
    if not snap and any(abs(v - n) >= 0.004 for v, n in zip(local, nearest)):
        raise ValueError(f'{label} ({offset:#x}): Blender grid steps X/Y 0.16, '
                         f'Z {steps[1] / 100:g}; enable "Snap edits to collision grid" or align the vertex')
    return nearest


def check_object(obj):
    if (obj.type != 'MESH' or obj.mode != 'OBJECT' or obj.parent or obj.modifiers
            or obj.constraints or obj.animation_data or obj.data.shape_keys
            or obj.data.animation_data or obj.matrix_world != Matrix.Identity(4)):
        raise ValueError('Edit collision vertices in Edit Mode; remove transforms, animation and modifiers before export')


def read_edits(obj, instances, snap=False):
    check_object(obj)
    mesh = obj.data
    vertices, offsets, faces, records = _layout(instances)
    if (len(mesh.vertices) != len(vertices) or len(mesh.polygons) != len(faces)
            or any(e.is_loose for e in mesh.edges)):
        raise ValueError('Collision topology changed: enable "Rebuild edited collision surfaces" in the export dialog')
    packed = mesh.attributes.get('j3d_vertex_offset')
    if not packed or packed.domain != 'POINT' or packed.data_type != 'INT':
        raise ValueError('Missing source vertex offsets')
    actual = array('i', [0]) * len(vertices)
    packed.data.foreach_get('value', actual)
    if actual != array('i', offsets):
        raise ValueError('Collision vertex identities changed')
    fields = {}
    for key in (*_IDS, 'j3d_flags'):
        attr = mesh.attributes.get(key)
        if not attr or attr.domain != 'FACE' or attr.data_type != 'INT':
            raise ValueError(f'Missing or incompatible collision attribute: {key}')
        values = array('i', [0]) * len(faces)
        attr.data.foreach_get('value', values)
        fields[key] = values
    changed = {}
    for index, (vertex, original) in enumerate(zip(mesh.vertices, vertices)):
        raw = from_blender(vertex.co)
        if not all(math.isfinite(x) for x in raw):
            raise ValueError(f'Collision vertex {index}: non-finite position')
        if any(abs(x - y) >= 0.004 for x, y in zip(raw, original)):
            changed[index] = raw
    edits = {}
    for n, (inst, tri) in enumerate(records):
        if (tuple(mesh.polygons[n].vertices) != faces[n] or
                tuple(fields[k][n] for k in _IDS) != _identity(inst, tri)):
            raise ValueError(f'Collision face {n}: source identity, order or topology changed')
        edit = {}
        if any(v in changed for v in faces[n]):
            points = tuple(_local_edit(v, changed[v], inst, offset, snap) if v in changed else local
                           for v, local, offset in zip(faces[n], tri.vertices, tri.vertex_offsets))
            if points != tri.vertices:
                edit['vertices'] = points
        flags = fields['j3d_flags'][n] & 0xFFFFFFFF
        if flags != tri.flags:
            edit['flags'] = flags
        if edit:
            edits[inst.instance_id, tri.index] = edit
    return edits
