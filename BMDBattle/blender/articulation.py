"""Rigid source-owner armature and single encoded CAD poses for Blender.

The evaluated modifier is checked against native droid_f12/9 vertices. Bone tails
are display helpers, not authored lengths; keyframes/timing are not inferred.
See docs/BLENDER_ARTICULATION.md. No runtime process access is used by the addon.
"""
import hashlib
import json
import math
from pathlib import Path

from ..bmd.parser import BMDFile
from ..cad.parser import CADFile, HuffmanTables
from ..cad.pose import decode_pose, node_angles, node_transforms, rotation
from .bone_basis import ORIENTED, REST_AXES, SCHEMA, is_joint, matrix_values, orient_edit_bones, pose_bases, pose_quaternion


def bone_name(index, node):
    # Index prefix remains unique even when original names repeat or truncate.
    return f'BMD_{index:03d}_{node.name}'[:63]


def prepare_pose(bmd, cad_filepath, global_id, block, huffman_directory=''):
    path = Path(cad_filepath)
    cad = CADFile.read(path)
    tables = HuffmanTables.read(Path(huffman_directory) if huffman_directory else path.parent)
    frame = decode_pose(cad, global_id, block, tables)
    node_transforms(bmd, frame['vectors'])  # Refuse absent vectors before scene edits.
    return frame, hashlib.sha256(cad.data).hexdigest(), tables.sha256


def create_armature(context, name, bmd, rest):
    import bpy
    from mathutils import Vector

    root = bpy.data.objects.new(f'{name}_Model', None)
    context.collection.objects.link(root)
    root.empty_display_type, root.empty_display_size = 'PLAIN_AXES', 0.15
    root.rotation_euler.x = math.pi / 2  # [x,y,z] game -> [x,-z,y] Blender.
    root['bmd_coordinate_system'] = 'Y-up game /511; model root converts to Blender Z-up'
    armature = bpy.data.armatures.new(f'{name}_Hierarchy')
    rig = bpy.data.objects.new(f'{name}_Rig', armature)
    context.collection.objects.link(rig)
    rig.parent = root
    rig.show_in_front = True
    armature.display_type = 'STICK'
    for selected in context.selected_objects:
        selected.select_set(False)
    rig.select_set(True)
    context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    try:
        bones = {}
        joints = set()
        for si in bmd.node_order():
            node = bmd.submeshes[si]
            bone = armature.edit_bones.new(bone_name(si, node))
            bone.head = rest[si][1]
            bone.tail = bone.head + Vector((0, 0.08, 0))
            parent = bmd.parent_by_index.get(si)
            if parent is not None:
                bone.parent = bones[parent]
            bone.inherit_scale = 'FULL'  # Descendants inherit witnessed uniform local scales.
            bones[si] = bone
            if is_joint(node.name, node.node_type_bone, node.has_geometry()):
                joints.add(bone.name)
        # Only roots receive CAD translation; the runtime reader refuses
        # descendant translation overrides. Roots have no parent to connect.
        orient_edit_bones({bone.name: bone for bone in bones.values()}, joints, Vector((0, 1, 0)))
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')
    for si, node in enumerate(bmd.submeshes):
        name = bone_name(si, node)
        bone = armature.bones[name]
        bone['bmd_submesh'] = si
        bone['bmd_joint_id'] = node.bone_id
        bone['bmd_node_word'] = node.node_type_bone
        bone['bmd_translation'] = node.bone_pos
        bone[REST_AXES] = matrix_values(bone.matrix_local.to_3x3())
        bone['bmd_tail_role'] = 'Blender presentation axes; no BMD length or orientation authored'
    rig[SCHEMA] = ORIENTED
    rig['bmd_model_root'] = root
    context.view_layer.update()
    return rig


def bind_armature(context, obj, bmd, mesh_data, rest):
    rig = create_armature(context, obj.name, bmd, rest)
    obj.parent = rig['bmd_model_root']
    owners = {}
    for vi, (owner, local) in enumerate(mesh_data.vertex_sources):
        owners.setdefault(owner, []).append(vi)
    for si, node in enumerate(bmd.submeshes):
        name = bone_name(si, node)
        if si in owners:
            obj.vertex_groups.new(name=name).add(owners[si], 1.0, 'REPLACE')
    modifier = obj.modifiers.new('BMD_SourceOwner', 'ARMATURE')
    modifier.object = rig
    modifier.use_deform_preserve_volume = False
    modifier.use_vertex_groups = True
    modifier.use_bone_envelopes = False
    obj['bmd_armature'] = rig
    rig['bmd_source_path'] = str(Path(bmd.filepath).resolve())
    rig['bmd_source_sha256'] = hashlib.sha256(bmd.data).hexdigest()
    rig['bmd_rig_schema'] = 1
    rig['bmd_binding'] = 'Exactly one weight1 per source owner; ordinary rigid render path'
    context.view_layer.update()
    return rig


def apply_vectors(context, rig, bmd, vectors, cad_filepath, cad_hash, global_id, block, table_hashes, node_scales=None):
    from mathutils import Vector

    # Preflight the complete hierarchy before mutating any bone.
    node_transforms(bmd, vectors, node_scales)
    names = [bone_name(si, node) for si, node in enumerate(bmd.submeshes)]
    bases = pose_bases(rig, names)
    if node_scales and any(rig.data.bones[name].inherit_scale != 'FULL' for name in names):
        raise ValueError('Runtime local scale requires full bone scale inheritance')
    if rig.animation_data and rig.animation_data.action:
        raise ValueError('Use an armature without an active Action for this single-pose operation')
    if node_scales and ((rig.animation_data and (rig.animation_data.nla_tracks or rig.animation_data.drivers))
                        or any(b.constraints for b in rig.pose.bones)):
        raise ValueError('Runtime local scale requires an unconstrained rig without NLA or drivers')
    translation = Vector(tuple(x / 511 for x in vectors[0]['values']))
    for si in bmd.node_order():
        bone = rig.pose.bones[names[si]]
        bone.rotation_mode = 'QUATERNION'
        bone.rotation_quaternion = pose_quaternion(bases[si], rotation(node_angles(bmd.submeshes[si], vectors)))
        bone.location = (bases[si].inverted() @ translation
                         if si not in bmd.parent_by_index else (0, 0, 0))
        # A supported positive uniform scale commutes with the basis change.
        bone.scale = node_scales.get(si, (1, 1, 1)) if node_scales else (1, 1, 1)
    rig.data.pose_position = 'POSE'
    rig['cad_source_path'] = str(Path(cad_filepath).resolve())
    rig['cad_source_sha256'] = cad_hash
    rig['cad_huffman_sha256'] = json.dumps(table_hashes, sort_keys=True)
    rig['cad_global_id'] = global_id
    rig['cad_encoded_block'] = block
    rig['cad_pose_scope'] = 'Single encoded pose; block is not a displayed frame or a timestamp'
    for key in list(rig.keys()):
        if key.startswith('runtime_pose_') or key in ('runtime_authored_vector_count', 'runtime_used_tail_vectors'):
            del rig[key]
    context.view_layer.update()


def apply_cad_pose(context, obj, cad_filepath, global_id, block, huffman_directory=''):
    """Apply one bounded CAD block to an existing imported mesh/armature."""
    rig = obj if obj.type == 'ARMATURE' else obj.get('bmd_armature')
    if rig is None or rig.get('bmd_rig_schema') != 1:
        raise ValueError('Select a BMDBattle articulated mesh or its armature')
    bmd = BMDFile(rig['bmd_source_path'])
    if hashlib.sha256(bmd.data).hexdigest() != rig['bmd_source_sha256']:
        raise ValueError('Source BMD hash differs from the imported armature')
    frame, cad_hash, hashes = prepare_pose(bmd, cad_filepath, global_id, block, huffman_directory)
    apply_vectors(context, rig, bmd, frame['vectors'], cad_filepath, cad_hash, global_id, block, hashes)
    return rig


def apply_runtime_pose(context, obj, witness_filepath, cad_filepath, slot, sample_index=0, huffman_directory='', bracket_filepath=''):
    """Apply an exact CAD prefix plus an explicitly measured persistent joint tail."""
    from ..cad.runtime import read_runtime_pose

    if context.mode != 'OBJECT':
        raise ValueError('Apply a saved runtime pose in Object mode')
    rig = obj if obj.type == 'ARMATURE' else obj.get('bmd_armature')
    if rig is None or rig.get('bmd_rig_schema') != 1:
        raise ValueError('Select a BMDBattle articulated mesh or its armature')
    bmd = BMDFile(rig['bmd_source_path'])
    if hashlib.sha256(bmd.data).hexdigest() != rig['bmd_source_sha256']:
        raise ValueError('Source BMD hash differs from the imported armature')
    path = Path(cad_filepath or rig.get('cad_source_path', ''))
    cad = CADFile.read(path)
    tables = HuffmanTables.read(Path(huffman_directory) if huffman_directory else path.parent)
    raw = Path(witness_filepath).read_bytes()
    bracket = Path(bracket_filepath).read_bytes() if bracket_filepath else None
    pose = read_runtime_pose(bmd, cad, json.loads(raw), slot, tables, sample_index,
                             json.loads(bracket) if bracket is not None else None)
    apply_vectors(context, rig, bmd, pose.vectors, path, hashlib.sha256(cad.data).hexdigest(),
                   pose.global_id, pose.block, tables.sha256, pose.node_scales)
    rig['runtime_pose_source_path'] = str(Path(witness_filepath).resolve())
    rig['runtime_pose_sha256'] = hashlib.sha256(raw).hexdigest()
    rig['runtime_pose_slot'] = slot
    rig['runtime_pose_sample_index'] = sample_index
    rig['runtime_pose_utc'] = pose.utc
    rig['runtime_pose_read_consistency_scope'] = pose.read_consistency_scope
    if bracket is not None:
        rig['runtime_pose_bracket_path'] = str(Path(bracket_filepath).resolve())
        rig['runtime_pose_bracket_sha256'] = hashlib.sha256(bracket).hexdigest()
    rig['runtime_authored_vector_count'] = pose.authored_vector_count
    rig['runtime_used_tail_vectors'] = json.dumps(pose.used_tail_vector_indices)
    rig['runtime_pose_local_scales_json'] = json.dumps(pose.node_scales, sort_keys=True)
    rig['runtime_pose_buffer_offset'] = pose.buffer_offset
    rig['runtime_pose_persistent_tween_level'] = pose.persistent_tween_level
    rig['cad_pose_scope'] = 'Saved runtime pose: exact CAD prefix plus observed tail and positive uniform local scales; asynchronous, no cadence proof'
    return rig, pose
