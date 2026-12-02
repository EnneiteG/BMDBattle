"""Blender presentation axes for a native BMD hierarchy with identity rest axes."""

SCHEMA = 'bmd_bone_basis_schema'
ORIENTED = 1
REST_AXES = 'bmd_display_rest_axes'


def is_joint(name, word, has_geometry):
    """Auxiliary and empty nodes keep short pivot markers."""
    return (has_geometry and not word & 0xA000
            and not name.lower().startswith(('s_', 'weapon', 'v_weapon', 'v_coll')))


def orient_edit_bones(bones, joints, up, size=1):
    """Aim each eligible bone at at most one child, without moving any head.

    The bones are in native traversal order. Prefer the straightest onward
    direction at a fork, then the longest joint chain, then traversal order.
    Pivots without a direction use a short stable axis.
    """
    children = {key: [] for key in bones}
    for key, bone in bones.items():
        if bone.parent is not None:
            children[bone.parent.name].append(key)
    eligible = {}
    depth = {}
    for key in reversed(bones):
        bone = bones[key]
        eligible[key] = [child for child in children[key]
                         if child in joints and (bones[child].head - bone.head).length > 1e-6]
        depth[key] = max((depth[child] + 1 for child in eligible[key]), default=0)

    for key, bone in bones.items():
        incoming = bone.head - bone.parent.head if bone.parent is not None else up
        if key in joints and eligible[key]:
            axis = incoming.normalized()
            child = max(eligible[key], key=lambda k: (
                round(axis.dot((bones[k].head - bone.head).normalized()), 6),
                depth[k]))
            bone.tail = bones[child].head
            # Only non-root children can enter here; the supported CAD/runtime
            # paths never translate them relative to their parent's transform.
            # The tail uses the exact stored edit-bone head, not an average.
            bones[child].use_connect = True
        else:
            axis = incoming.normalized() if incoming.length > 1e-6 and key in joints else up
            bone.tail = bone.head + axis * (0.055 if key in joints else 0.035) * size
        bone.roll = 0


def matrix_values(matrix):
    return tuple(value for row in matrix for value in row)


def _close(values, expected, tolerance=1e-6):
    return all(abs(a - b) <= tolerance for a, b in zip(values, expected, strict=True))


def rest_basis(rig, bone, *, fixed=False):
    """Checked armature-space basis; old imported Actions use the original axes."""
    from mathutils import Matrix

    schema = rig.get(SCHEMA, 0)
    identity = Matrix.Identity(3)
    matrix = bone.matrix_local.to_3x3()
    if schema == 0:
        if fixed and not _close(matrix_values(matrix), matrix_values(identity)):
            raise ValueError('Edited BMD rest hierarchy is outside no-change export')
        return identity
    if schema != ORIENTED:
        raise ValueError('Convention d’axes BMD inconnue')
    # Blender assembles these float32 matrices internally. Nearly antiparallel
    # rest axes can produce Gram residuals as high as 6.2e-5 on native rigs.
    # Check that they still describe a proper near-rotation before converting.
    if (not _close(matrix_values(matrix.transposed() @ matrix), matrix_values(identity), 1e-4)
            or abs(matrix.determinant() - 1) > 1e-4
            or not bone.use_inherit_rotation or not bone.use_local_location
            or bone.inherit_scale != 'FULL' or bone.bbone_segments != 1
            or (bone.use_connect and (bone.parent is None
                                      or (bone.head_local - bone.parent.tail_local).length > 2e-6))):
        raise ValueError(f'{bone.name}: repère de repos incompatible avec les transformations BMD')
    if fixed:
        expected = bone.get(REST_AXES)
        if expected is None or len(expected) != 9 or not _close(matrix_values(matrix), expected):
            raise ValueError(f'Edited BMD rest hierarchy: presentation axes changed on {bone.name}')
    return matrix


def pose_bases(rig, names):
    if any(name not in rig.pose.bones for name in names):
        raise ValueError('Armature does not match the source BMD hierarchy')
    return [rest_basis(rig, rig.data.bones[name]) for name in names]


def pose_quaternion(basis, native_rotation):
    from mathutils import Matrix

    # Blender composes parent_pose @ parent_rest^-1 @ child_rest @ delta.
    # With rest axes B and native local rotation R, delta is B^-1 R B;
    # the evaluated skinning matrix then cancels the presentation axes.
    axes = basis.to_quaternion().normalized().to_matrix()
    return (axes.transposed() @ Matrix(native_rotation) @ axes).to_quaternion()
