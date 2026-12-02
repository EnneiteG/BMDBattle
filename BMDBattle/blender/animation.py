"""Create constant, sub-frame Blender Actions from validated CAD pose timelines.

Root motion stays on the root bones; the outer model instance remains separate.
No automatic missing-vector fallback, spline interpolation or infinite looping.
Consumer: docs/BLENDER_ANIMATION.md.
"""
import hashlib
import json
import math
from pathlib import Path
import struct

from ..bmd.parser import BMDFile
from ..cad.parser import CADFile, HuffmanTables
from ..cad.pose import node_angles, node_transforms, rotation
from ..cad.timing import ordinary_timeline
from .articulation import bone_name
from .bone_basis import pose_bases, pose_quaternion


def action_curves(action):
    """Blender4 legacy and Blender5 layered curves, without relying on UI state."""
    if not hasattr(action, 'layers') or getattr(action, 'is_action_legacy', False):
        yield from action.fcurves
    else:
        for layer in action.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    yield from bag.fcurves


def action_rig(obj):
    rig = obj if obj.type == 'ARMATURE' else obj.get('bmd_armature')
    if rig is None or rig.get('bmd_rig_schema') != 1:
        raise ValueError('Select a BMDBattle articulated mesh or its armature')
    bmd = BMDFile(rig['bmd_source_path'])
    if hashlib.sha256(bmd.data).hexdigest() != rig['bmd_source_sha256']:
        raise ValueError('Source BMD hash differs from the imported armature')
    return rig, bmd


def create_pose_action(context, obj, timeline, name, start_frame=1, provenance=None, _scale_context=None):
    """Write preflighted samples. Supplied persistent tails must carry provenance.

    The Action's end marker is exclusive; the final pose is held up to it. Key
    coordinates are explicitly rounded to Blender's float32 storage, including
    fractional frames. Existing animation is preserved by refusing replacement.
    """
    import bpy
    from mathutils import Vector

    if context.mode != 'OBJECT':
        raise ValueError('Create a CAD Action in Object mode')
    rig, bmd = action_rig(obj)
    if _scale_context is None and json.loads(rig.get('runtime_pose_local_scales_json', '{}')):
        raise ValueError('Runtime-scaled rig requires a separately witnessed Action scale context; CAD-only Action would erase it')
    if rig.animation_data and (rig.animation_data.action or rig.animation_data.nla_tracks or rig.animation_data.drivers):
        raise ValueError('Use an armature without existing animation for Action creation')
    samples = timeline['samples']
    end = timeline['end_seconds']
    if (not samples or samples[0]['time_seconds'] != 0 or not math.isfinite(end) or end <= samples[-1]['time_seconds']
            or not math.isfinite(start_frame)):
        raise ValueError('Action needs ordered samples from0 and a finite exclusive end')
    names = [bone_name(si, node) for si, node in enumerate(bmd.submeshes)]
    bases = pose_bases(rig, names)
    scales = {} if _scale_context is None else _scale_context['node_scales']
    if _scale_context is not None:
        if (_scale_context['bmd_sha256'] != rig['bmd_source_sha256']
                or any(rig.data.bones[n].inherit_scale != 'FULL' for n in names)
                or any(b.constraints for b in rig.pose.bones)):
            raise ValueError('Context Action requires the verified source and unconstrained full-inheritance rig')
        old_scales = {int(i):tuple(v) for i,v in json.loads(rig.get('runtime_pose_local_scales_json', '{}')).items()}
        if old_scales and old_scales != scales:
            raise ValueError('Current rig scale context differs from the supplied witness')
    roots = [i for i in bmd.node_order() if i not in bmd.parent_by_index]
    frames, transforms = [], []
    for sample in samples:
        t = sample['time_seconds']
        if not math.isfinite(t) or (frames and t <= samples[len(frames)-1]['time_seconds']):
            raise ValueError('Pose timestamps must increase strictly')
        vectors = sample['vectors']
        node_transforms(bmd, vectors, scales)
        transforms.append(([pose_quaternion(basis, rotation(node_angles(node, vectors)))
                            for basis, node in zip(bases, bmd.submeshes, strict=True)],
                           Vector(tuple(x/511 for x in vectors[0]['values']))))
        frames.append(struct.unpack('<f', struct.pack('<f', start_frame+t*30))[0])
    end_frame = struct.unpack('<f', struct.pack('<f', start_frame+end*30))[0]
    if any(b <= a for a, b in zip(frames, frames[1:]+[end_frame])):
        raise ValueError('Pose timestamps collide after float32 key storage')
    action = bpy.data.actions.new(name)
    previous_pose = [(p.rotation_mode, p.location.copy(), p.rotation_quaternion.copy(), p.scale.copy()) for p in rig.pose.bones]
    try:
        rig.animation_data_create().action = action
        for bone in rig.pose.bones:
            bone.rotation_mode = 'QUATERNION'
            bone.location = (0, 0, 0)
            bone.scale = (1, 1, 1)
        for frame, (quaternions, translation) in zip(frames+[end_frame], transforms+[transforms[-1]]):
            for si, bone_name_ in enumerate(names):
                bone = rig.pose.bones[bone_name_]
                bone.rotation_quaternion = quaternions[si]
                bone.keyframe_insert(data_path='rotation_quaternion', frame=frame, group=bone_name_)
                if _scale_context is not None:
                    # ALL scale channels are keyed: switching among contextual
                    # Actions cannot inherit an unkeyed scale from another clip.
                    bone.scale = scales.get(si, (1, 1, 1))
                    bone.keyframe_insert(data_path='scale', frame=frame, group=bone_name_)
                if si in roots:
                    bone.location = bases[si].inverted() @ translation
                    bone.keyframe_insert(data_path='location', frame=frame, group=bone_name_)
        for curve in action_curves(action):
            curve.extrapolation = 'CONSTANT'
            for point in curve.keyframe_points:
                point.interpolation = 'CONSTANT'
        action.use_fake_user = True
        action['cad_action_schema'] = 1
        action['cad_global_id'] = timeline['global_id']
        action['cad_motion_name'] = timeline['motion_name']
        action['cad_timing_mode'] = timeline['timing_mode']
        action['cad_scope'] = timeline['scope']
        action['cad_duration_seconds'] = end
        action['cad_end_exclusive_frame'] = end_frame
        action['cad_start_frame'] = frames[0]
        action['cad_timeline_fps'] = 30
        action['cad_model_root_motion'] = 'Root bones only; outer instance is not animated'
        action['cad_provenance_json'] = json.dumps(provenance or {}, sort_keys=True)
        action['cad_samples_json'] = json.dumps([{'frame': frame, 'time_seconds': row['time_seconds'],
                                                 'block': row['block'], 'metadata_u16':
                                                 [[i, v.get('metadata_u16', 0)] for i, v in enumerate(row['vectors'])
                                                  if v.get('metadata_u16', 0)],
                                                 **{k: row[k] for k in ('global_id', 'motion_index') if k in row}}
                                                for frame, row in zip(frames, samples)])
        if any('global_id' in row for row in samples):
            action['cad_global_ids_json'] = json.dumps(sorted({row.get('global_id', timeline['global_id']) for row in samples}))
        action['cad_max_key_time_rounding_seconds'] = max(abs((f-start_frame)/30-t) for f, t in
                                                        zip(frames+[end_frame], [s['time_seconds'] for s in samples]+[end]))
        if _scale_context is not None:
            action['cad_action_schema'] = 2
            action['cad_scale_context_json'] = json.dumps(_scale_context, sort_keys=True)
            action['cad_all_bone_scales_keyed'] = True
            action['cad_sample_evidence_json'] = json.dumps([{k:v for k,v in s.items() if k != 'vectors'} for s in samples], sort_keys=True)
            action['cad_raw_pose_vectors_json'] = json.dumps([s['vectors'] for s in samples], sort_keys=True)
    except Exception:
        rig.animation_data.action = None
        bpy.data.actions.remove(action)
        for bone, (mode, location, quaternion, scale) in zip(rig.pose.bones, previous_pose):
            bone.rotation_mode, bone.location, bone.rotation_quaternion, bone.scale = mode, location, quaternion, scale
        raise
    rig.data.pose_position = 'POSE'
    context.scene.render.fps, context.scene.render.fps_base = 30, 1
    context.scene.frame_start = math.floor(frames[0])
    context.scene.frame_end = max(context.scene.frame_start, math.ceil(end_frame)-1)
    context.scene.frame_set(math.floor(frames[0]), subframe=frames[0] % 1)
    if _scale_context is not None:
        for key in list(rig.keys()):
            if (key.startswith('runtime_pose_') or key in ('cad_global_id','cad_encoded_block',
                    'runtime_authored_vector_count','runtime_used_tail_vectors')):
                del rig[key]
        rig['runtime_pose_local_scales_json'] = json.dumps(scales, sort_keys=True)
        rig['cad_context_action_scope'] = timeline['scope']
        rig['cad_pose_scope'] = 'Contextual Action; static scale anchor is not a per-key runtime pose witness. See the active Action provenance.'
    context.view_layer.update()
    return action


def create_context_pose_action(context, obj, timeline, name, witness_filepath, cad_filepath,
                               slot=0, start_frame=1, huffman_directory='', provenance=None):
    """Explicit supplied timeline + freshly validated full-tree uniform scale.

    This is NOT the general CAD importer, nor a JSONL-to-runtime-pose bypass.
    The caller owns pose/timing evidence, reconstructed gaps and tail assumptions.
    Consumer: docs/BMD_PLAYER_ACTIONS.md.
    """
    from ..cad.runtime import read_runtime_pose
    rig, bmd = action_rig(obj)
    path = Path(cad_filepath);cad = CADFile.read(path)
    tables = HuffmanTables.read(Path(huffman_directory) if huffman_directory else path.parent)
    raw = Path(witness_filepath).read_bytes()
    pose = read_runtime_pose(bmd,cad,json.loads(raw),slot,tables)
    if not pose.scene.get('hierarchy_bytes_unchanged') or not pose.scene.get('hierarchy_nodes'):
        raise ValueError('Context Action requires a complete rechecked hierarchy witness')
    supplied = timeline.get('local_node_scales')
    if not isinstance(supplied,dict):
        raise ValueError('Context timeline must explicitly declare its local scales')
    scales = {int(i):tuple(v) for i,v in supplied.items()}
    if len(scales) != len(supplied) or scales != pose.node_scales:
        raise ValueError('Timeline scales differ from the validated witness')
    if timeline.get('context_profile') != 'PLAYER_BUFFER_CONTEXT_V1':
        raise ValueError('Explicit contextual timeline profile required')
    contract = {'node_scales':scales,'bmd_sha256':rig['bmd_source_sha256'],
                'cad_sha256':hashlib.sha256(cad.data).hexdigest(),
                'huffman_sha256':tables.sha256,
                'witness_path':str(Path(witness_filepath).resolve()),'witness_sha256':hashlib.sha256(raw).hexdigest(),
                'slot':slot,'scope':'Constant positive uniform local scale from a full-tree ordinary CPU witness; not per-key full runtime/GPU validation.'}
    return create_pose_action(context,obj,timeline,name,start_frame,provenance,_scale_context=contract)


def create_cad_action(context, obj, cad_filepath, motion_index, cycles=1, start_frame=1, huffman_directory=''):
    """Nominal ordinary Action from original CAD; missing vectors remain refused."""
    rig, _ = action_rig(obj)
    if rig.animation_data and (rig.animation_data.action or rig.animation_data.nla_tracks or rig.animation_data.drivers):
        raise ValueError('Use an armature without existing animation for Action creation')
    path = Path(cad_filepath)
    cad = CADFile.read(path)
    tables = HuffmanTables.read(Path(huffman_directory) if huffman_directory else path.parent)
    timeline = ordinary_timeline(cad, motion_index, tables, cycles)
    return create_pose_action(context, obj, timeline, timeline['motion_name']+'_Nominal30', start_frame,
                              {'cad_path': str(path.resolve()), 'cad_sha256': hashlib.sha256(cad.data).hexdigest(),
                               'huffman_sha256': tables.sha256, 'motion_index': motion_index,
                               'base_pose_hz': 30, 'global_rate_q12': 2048,
                               'cycle_intervals': timeline['cycle_intervals']})
