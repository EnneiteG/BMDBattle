"""Ordinary CAD articulation recouped against native droid_f12/9 GPU vertices.

Game Y-up coordinates, display positions /511, rotations in 4096 units/turn.
No missing-joint fallback or runtime override. See docs/DROID_F_TRANSFORMS.md.
"""
import math

from .parser import CADError


def multiply(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def apply(matrix, vector):
    return [sum(a * b for a, b in zip(row, vector)) for row in matrix]


def rotation(angles, model=False):
    # Analytical double arithmetic using the engine's approximate radian divisor.
    x, y, z = [a * (360.0 / 4096) / 57.2957 for a in angles]
    sx, cx, sy, cy, sz, cz = math.sin(x), math.cos(x), math.sin(y), math.cos(y), math.sin(z), math.cos(z)
    rx = [[1, 0, 0], [0, cx, -sx], [0, sx, cx]]
    ry = [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]
    rz = [[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]]
    return multiply(multiply(rx, ry), rz) if model else multiply(multiply(rz, ry), rx)


def node_angles(node, vectors):
    if node.node_type_bone & 0xA000:
        return (0, 0, 0)
    vector_index = node.bone_id + 1
    if vector_index >= len(vectors):
        raise CADError(f'{node.name}: missing CAD vector {vector_index}; runtime buffer state unresolved')
    return vectors[vector_index]['values']


def validated_node_scales(bmd, node_scales=None):
    """Explicit positive uniform local scales; anisotropic/sheared rigs refused.

    These are runtime context, not authored BMD/CAD fields. No implicit scale is
    decoded from absent flags/data. Identity remains the CAD-only default.
    """
    scales = {} if node_scales is None else dict(node_scales)
    if any(type(i) is not int or not 0 <= i < len(bmd.submeshes) for i in scales):
        raise CADError('Local scale refers to an absent source node')
    for i, values in scales.items():
        if (len(values) != 3 or any(not math.isfinite(v) or v <= 0 for v in values)
                or values[0] != values[1] or values[1] != values[2]):
            raise CADError(f'{bmd.submeshes[i].name}: only positive uniform local scale is supported')
    return scales


def node_transforms(bmd, vectors, node_scales=None):
    """Identity outer instance, /511 translations; optional witnessed local scale.

    Engine fScaleMatrix scales columns AFTER node rotation. Its own pivot stays
    unchanged, descendants inherit the scaled matrix for their offsets/geometry.
    """
    if not vectors:
        raise CADError('Missing CAD root vector')
    transforms = {}
    scales = validated_node_scales(bmd, node_scales)
    for index in bmd.node_order():
        node = bmd.submeshes[index]
        parent = bmd.parent_by_index.get(index)
        parent_matrix, parent_pivot = (transforms[parent] if parent is not None else
                                       (rotation((0, 0, 0)), [x / 511 for x in vectors[0]['values']]))
        pivot = list(parent_pivot)
        if node.bone_id != 0:
            offset = apply(parent_matrix, [x / 511 for x in node.bone_pos])
            pivot = [a + b for a, b in zip(pivot, offset)]
        matrix = multiply(parent_matrix, rotation(node_angles(node, vectors)))
        scale = scales.get(index, (1, 1, 1))
        transforms[index] = ([[row[k] * scale[k] for k in range(3)] for row in matrix], pivot)
    return transforms


def rest_transforms(bmd):
    """Neutral rig with authored pivots, skipping ID0's BMD offset as in the engine."""
    count = max(n.bone_id for n in bmd.submeshes) + 2
    return node_transforms(bmd, [{'values': (0, 0, 0)} for _ in range(count)])


def decode_pose(cad, global_id, block, tables):
    """Select an encoded block by globalID, never a Motion row or Seq field."""
    decoded = cad.decode_sequence(global_id, tables)
    if not decoded['coverage']['complete'] or decoded['errors']:
        raise CADError(f'Incomplete CAD sequence {global_id}: {decoded["errors"]}')
    if not 0 <= block < len(decoded['frames']):
        raise CADError(f'CAD block {block} outside sequence {global_id}')
    return decoded['frames'][block]
