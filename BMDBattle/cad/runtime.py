"""Read a saved, guarded runtime pose with exact CAD prefix and measured joint tail.

No process access or absent-joint fallback. Fixed layouts are guarded by the EXE
hash used for acquisition. Special duplicate-ID nodes stay distinct BMD entries.
Consumer: docs/DESTROYE_BLENDER.md; paused reads remain asynchronous witnesses.
"""
from dataclasses import dataclass
import struct
from pathlib import Path

from .parser import CADError
from .pose import decode_pose, node_angles, node_transforms

EXE_SHA256 = '88932504124d58315030c4ce8d03b5b6ac02ab57e90bb84a8bc7d1f0ce1ae05f'


@dataclass
class RuntimePose:
    vectors: list
    scene: dict
    global_id: int
    block: int
    authored_vector_count: int
    used_tail_vector_indices: list
    node_checks: list
    utc: str
    read_consistency_scope: str
    node_scales: dict
    buffer_offset: int
    persistent_tween_level: int


def runtime_node_scale(node, raw, flags):
    """Bounded Mnode+80 consumer for bit0x400000; all other flags stay guarded."""
    if len(raw) != 152 or struct.unpack_from('<I', raw, 144)[0] != flags:
        raise CADError(f'{node.name}: runtime flags disagree with preserved bytes')
    if flags & ~(0x20000 | 0x400000):
        raise CADError(f'{node.name}: runtime flags require a separate visibility/transform consumer')
    if not flags & 0x400000:
        return (1.0, 1.0, 1.0), None
    fixed = struct.unpack_from('<3i', raw, 80)
    if fixed[0] <= 0 or fixed[0] != fixed[1] or fixed[1] != fixed[2]:
        raise CADError(f'{node.name}: only positive uniform runtime local scale is supported')
    return tuple(v/4096 for v in fixed), fixed


def read_runtime_pose(bmd, cad, witness, slot, tables, sample_index=0, bracket_witness=None):
    """Resolve one saved pose; every referenced ordinary joint must be observed."""
    if witness.get('exe_sha256') != EXE_SHA256:
        raise CADError('Runtime witness executable hash is unsupported')
    samples = witness.get('samples', [])
    if not 0 <= sample_index < len(samples):
        raise CADError('Runtime sample index outside saved witness')
    sample = samples[sample_index]
    state = sample.get('state', sample)
    if state.get('errors'):
        raise CADError('Runtime witness contains acquisition errors')
    scenes = [s for s in state['scenes'] if s['slot'] == slot]
    if len(scenes) != 1 or scenes[0].get('model_name') != Path(bmd.filepath).stem:
        raise CADError('Runtime scene slot does not identify this BMD')
    scene = scenes[0]
    animation = scene['animation_state']
    rechecks = [animation.get(k+'_bytes_unchanged_during_read') for k in ('context', 'sequence', 'frame')]
    consistency = 'Context, sequence and frame rechecked inside saved read; asynchronous'
    if not all(rechecks):
        # Old idle acquisition predates intra-read rechecks. Accept it only with
        # an explicitly supplied matching second witness, keeping this weaker
        # provenance visible. Never turn a failed recheck into bracket acceptance.
        if rechecks != [None, None, None] or bracket_witness is None:
            raise CADError('Runtime animation changed during acquisition or lacks explicit bracket evidence')
        if bracket_witness.get('exe_sha256') != EXE_SHA256 or not bracket_witness.get('samples'):
            raise CADError('Runtime bracket executable or samples differ')
        companion = bracket_witness['samples'][0]
        companion = companion.get('state', companion)
        matches = [s for s in companion['scenes'] if s['slot'] == slot]
        if len(matches) != 1 or companion.get('errors'):
            raise CADError('Runtime bracket scene absent or contains errors')
        other = matches[0]
        for key in ('raw_hex', 'model_raw_hex', 'registered_nodes'):
            if scene[key] != other.get(key):
                raise CADError('Runtime bracket scene/model/node bytes differ')
        for key in ('raw_hex', 'sequence_raw_hex', 'template_raw_hex', 'frame', 'motion'):
            if animation[key] != other['animation_state'].get(key):
                raise CADError('Runtime bracket context/sequence/frame/Motion bytes differ')
        consistency = 'Two byte-identical saved bracket reads; historical witness has no intra-read recheck'
    context = bytes.fromhex(animation['raw_hex'])
    if len(context) != 0x9C0 or struct.unpack_from('<i', context, 0x510)[0] != animation['frame_index_fixed12']:
        raise CADError('Runtime counter disagrees with preserved context bytes')
    pointer = struct.unpack_from('<Q', context, 32)[0]
    offset = pointer-animation['address']
    # CreateTweenFrame level1 already has remaining0. Conversely, the level can
    # persist after returning to an ordinary buffer. Only the actual pointer,
    # embedded bytes and remaining count establish which consumer is required.
    if (offset not in (0xB0, 0x2E0) or context[0x549] or context[0x548] > 16):
        raise CADError('Runtime tween consumer is unresolved for this pose reader')
    if pointer != animation['current_frame']:
        raise CADError('Runtime frame pointer disagrees with preserved context')
    motion = bytes.fromhex(animation['motion']['raw_hex'])
    if len(motion) != 100 or struct.unpack_from('<I', motion)[0] & 0x20:
        raise CADError('Runtime Motion requires another CAD context')
    global_id = struct.unpack_from('<H', motion, 6)[0]
    if global_id != animation['motion']['global_id']:
        raise CADError('Runtime Motion globalID disagrees with preserved bytes')
    block = (animation['frame_index_fixed12'] >> 12)-1
    frame = decode_pose(cad, global_id, block, tables)
    raw = bytes.fromhex(animation['frame']['raw_hex'])
    if len(raw) != 560:
        raise CADError('Runtime frame is not a complete 560-byte buffer')
    if raw != context[offset:offset+560]:
        raise CADError('Runtime frame differs from the preserved internal ordinary buffer')
    template = bytes.fromhex(animation['template_raw_hex'])
    sequence = cad.sequences[global_id]
    if template != cad.data[sequence.record_offset:sequence.record_offset+32]:
        raise CADError('Runtime template differs from original CAD')
    vectors = []
    for i in range(33):
        x, y, z, metadata = struct.unpack_from('<3hH', raw, i*8)
        vectors.append({'vector_index': i, 'values': [x, y, z], 'metadata_u16': metadata})
    for expected, actual in zip(frame['vectors'], vectors):
        if expected['values'] != actual['values'] or expected['metadata_u16'] != actual['metadata_u16']:
            raise CADError(f'Runtime CAD prefix differs at vector {expected["vector_index"]}')
    model = bytes.fromhex(scene['model_raw_hex'])
    if len(model) != 104 or model[24:56].split(b'\0', 1)[0].decode('ascii') != scene['model_name']:
        raise CADError('Runtime model identity differs from preserved bytes')
    scene_raw = bytes.fromhex(scene['raw_hex'])
    if (len(scene_raw) != 152 or list(struct.unpack_from('<3h', scene_raw, 64)) != scene['angle']
            or list(struct.unpack_from('<3h', scene_raw, 72)) != scene['position']):
        raise CADError('Runtime instance transform disagrees with preserved bytes')
    checks, used_tail, scales = [], set(), {}
    registered = scene['registered_nodes']
    hierarchy = scene.get('hierarchy_nodes')
    if any(n['flags'] & 0x400000 for n in registered):
        if (not hierarchy or not scene.get('hierarchy_bytes_unchanged')
                or not scene.get('model_bytes_unchanged') or not state.get('scene_array_unchanged_during_read')):
            raise CADError('Runtime local scale requires a complete unchanged hierarchy/model/scene read')
    if hierarchy is not None:
        if (len(hierarchy) != len(bmd.submeshes) or len({n['node_word'] for n in hierarchy}) != len(hierarchy)
                or {n['node_word'] for n in hierarchy} != {n.node_type_bone for n in bmd.submeshes}):
            raise CADError('Runtime complete hierarchy: missing or repeated full runtime node words')
        if any(n['flags'] & 0x400000 for n in hierarchy):
            if len({n['address'] for n in hierarchy}) != len(hierarchy):
                raise CADError('Runtime scaled hierarchy has repeated node addresses')
            by_word = {n['node_word']: n for n in hierarchy}
            for si, node in enumerate(bmd.submeshes):
                native = by_word[node.node_type_bone]
                raw = bytes.fromhex(native['raw_hex'])
                if len(raw) != 152:
                    raise CADError('Runtime scaled hierarchy node is truncated')
                count = struct.unpack_from('<h', raw, 118)[0]
                children = struct.unpack_from('<Q', raw, 120)[0]
                expected = [by_word[bmd.submeshes[i-1].node_type_bone]['address']
                            for i in node.children[:node.child_count]]
                if (count != node.child_count or native['child_addresses'] != expected
                        or expected != [children+i*152 for i in range(count)]):
                    raise CADError(f'{node.name}: runtime scaled hierarchy child links differ')
                parent = bmd.parent_by_index.get(si)
                if native['traversal_parent_address'] != (by_word[bmd.submeshes[parent].node_type_bone]['address']
                                                         if parent is not None else None):
                    raise CADError(f'{node.name}: runtime scaled hierarchy traversal parent differs')
    for si, node in enumerate(bmd.submeshes):
        matches = [n for n in registered if n['node_word'] == node.node_type_bone]
        # 0x8000 nodes are not indexed independently in maNodes. Do not alias the
        # ordinary node carrying the same low joint ID; retain their BMD pivot.
        if node.node_type_bone & 0x8000 and not matches:
            checks.append({'submesh': si, 'name': node.name, 'joint_id': node.bone_id,
                           'registered': False, 'scope': 'Special node; BMD transform only, not aliased by low ID'})
            continue
        if len(matches) != 1:
            raise CADError(f'{node.name}: runtime node word is absent or ambiguous')
        native = matches[0]
        if hierarchy is not None:
            complete = next(n for n in hierarchy if n['node_word'] == node.node_type_bone)
            if native['address'] != complete['address'] or native['raw_hex'] != complete['raw_hex']:
                raise CADError(f'{node.name}: registered node bytes differ from complete hierarchy')
        r = bytes.fromhex(native['raw_hex'])
        if len(r) != 152 or struct.unpack_from('<I', r)[0] != node.node_type_bone:
            raise CADError(f'{node.name}: runtime node bytes disagree with identity')
        if (struct.unpack_from('<I', r, 144)[0] != native['flags']
                or struct.unpack_from('<Q', r, 136)[0] != native['geometry']):
            raise CADError(f'{node.name}: runtime node fields disagree with preserved bytes')
        if struct.unpack_from('<3h', r, 28) != tuple(node.bone_pos):
            raise CADError(f'{node.name}: runtime translation override is unresolved')
        expected_angles = tuple(node_angles(node, vectors))
        if struct.unpack_from('<3h', r, 4) != expected_angles:
            raise CADError(f'{node.name}: runtime rotation override is unresolved')
        scale, fixed_scale = runtime_node_scale(node, r, native['flags'])
        if fixed_scale is not None:
            scales[si] = scale
        vector_index = None if node.node_type_bone & 0xA000 else node.bone_id+1
        if vector_index is not None and vector_index >= len(frame['vectors']):
            used_tail.add(vector_index)
        checks.append({'submesh': si, 'name': node.name, 'joint_id': node.bone_id,
                       'registered': True, 'runtime_address': native['address'], 'geometry': native['geometry'],
                        'rotation': expected_angles, 'translation': node.bone_pos,
                        'runtime_flags': native['flags'], 'local_scale': scale,
                        'local_scale_fixed12': fixed_scale,
                       'cad_vector_index': vector_index,
                       'angle_source': ('special_identity' if vector_index is None else
                                        'decoded_CAD' if vector_index < len(frame['vectors']) else 'measured_runtime_tail')})
    # Special unregistered nodes are distinct entries, not aliases. If a complete
    # hierarchy is available their flags/scales must be checked too.
    if hierarchy is not None:
        by_word = {n['node_word']: n for n in hierarchy}
        for si, node in enumerate(bmd.submeshes):
            native = by_word[node.node_type_bone]
            raw = bytes.fromhex(native['raw_hex'])
            if len(raw) != 152 or struct.unpack_from('<I', raw)[0] != node.node_type_bone:
                raise CADError(f'{node.name}: complete runtime node identity differs')
            if (tuple(struct.unpack_from('<3h', raw, 28)) != tuple(node.bone_pos)
                    or tuple(struct.unpack_from('<3h', raw, 4)) != tuple(node_angles(node, vectors))):
                raise CADError(f'{node.name}: complete runtime translation/rotation override is unresolved')
            scale, fixed = runtime_node_scale(node, raw, native['flags'])
            if fixed is not None:
                if (not scene.get('hierarchy_bytes_unchanged') or not scene.get('model_bytes_unchanged')
                        or not state.get('scene_array_unchanged_during_read')):
                    raise CADError('Runtime local scale requires a complete unchanged hierarchy/model/scene read')
                scales[si] = scale
                check = next(c for c in checks if c['submesh'] == si)
                check.update(runtime_flags=native['flags'], local_scale=scale, local_scale_fixed12=fixed)
    node_transforms(bmd, vectors, scales)
    return RuntimePose(vectors, scene, global_id, block, len(frame['vectors']),
                       sorted(used_tail), checks, state.get('utc', sample.get('utc', '')), consistency, scales,
                       offset, context[0x548])
