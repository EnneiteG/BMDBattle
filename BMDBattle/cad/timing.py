"""Bounded ordinary CAD playback at the nominal30 pose/s timebase.

Rates are fixed12; samples are held between scheduler advances. Loops carry
their accumulator. No tween, queue selection or runtime override is invented.
Consumers: Blender Actions, tools/analyze_cad_timing.py, ANIMATION_TIMEBASE.md.
"""
import math
import struct

from .parser import CADError

RATE_MULTIPLIER = struct.unpack('<f', struct.pack('<f', 1.1))[0]


def initial_rate(motion):
    speed = 4096 if motion['speed'] == -1 else motion['speed']
    rate = int(struct.unpack('<f', struct.pack('<f', speed * RATE_MULTIPLIER))[0])
    if motion['damage']:
        rate = int(struct.unpack('<f', struct.pack('<f', rate * RATE_MULTIPLIER))[0])
    return rate


def trace_motion(cad, motion_index, updates=120, global_rate=2048):
    """Ordinary zero-start call trace; update0 is built immediately at entry."""
    motions = cad.motion_records()
    if not 0 <= motion_index < len(motions):
        raise CADError('Motion index out of range')
    m = motions[motion_index]
    si = m['sequence_index']
    if si is None:
        raise CADError('Motion uses an external or unavailable sequence context')
    sequence = cad.sequences[si]
    tween_active = m['twin'] > 0 and not m['motion_flags'] & 0x10000000
    if sequence.start_frame != 0 or tween_active or any(m[k] for k in ('cutin', 'cutout', 'disp')):
        raise CADError('Trace supports zero-start ordinary motions without tween/cut/disp only')
    if m['speed_acc'] < 0:
        raise CADError('Negative SpeedAcc / unbounded rate growth is outside the trace scope')
    if not 1 <= updates <= 10000 or not 1 <= global_rate <= 8192:
        raise CADError('Trace bounds: 1..10000 updates and global rate 1..8192')
    rate = initial_rate(m)
    if rate <= 0:
        raise CADError('Nonpositive speed is outside the trace scope')
    counter, accumulator, displayed = 0, (global_rate * rate) >> 12, None
    rows = []
    for update in range(updates):
        increment = (global_rate * rate) >> 12
        action = 'ordinary'
        if counter >= sequence.end_frame:
            if m['motion_flags'] & 0x04000000:
                action = 'hold_end'
                accumulator = 0
            elif m['motion_flags'] & 0x80000000:
                action = 'loop_restart'
                counter = 0
            else:
                rows.append({'update': update, 'action': 'successor_or_recovery_required',
                             'counter': counter, 'displayed_block': displayed, 'decoded_blocks': []})
                break
        decoded = []
        if action != 'hold_end':
            steps = min(1 if counter == 0 else accumulator >> 12, sequence.end_frame - counter)
            accumulator -= steps << 12
            if steps > 0:
                decoded = list(range(counter, counter + steps))
                counter += steps
                displayed = decoded[-1]
            accumulator += increment
        rows.append({'update': update, 'action': action, 'counter': counter,
                     'displayed_block': displayed, 'decoded_blocks': decoded,
                     'accumulator': accumulator, 'rate_q12': rate, 'increment_q12': increment})
        if rate > 4096 and m['speed_acc']:
            rate = max(4096, rate - m['speed_acc'])
    return {'motion': m, 'sequence': si, 'global_rate_q12': global_rate,
            'initial_rate_q12': initial_rate(m), 'updates': rows,
            'scope': 'Static ordinary-path call trace; no measured FPS, transitions or successor simulation.',
            'evidence': ['anim_ForceNextAnimSeq 0x17E74..0x17EBE',
                         'anim_GetAnimFrame 0x180B5..0x1812A and 0x184456',
                         'anim_GoNextAnimFrame 0x186D2..0x1887F']}


def ordinary_timeline(cad, motion_index, tables=None, cycles=1, base_pose_hz=30, global_rate=2048):
    """Compile finite pose samples and an exclusive end, preserving loop carry.

    The timebase is nominal. Measured wall-clock brackets are separate evidence;
    this does not pretend every execution uses exactly the same interval.
    """
    if not isinstance(cycles, int) or not 1 <= cycles <= 100:
        raise CADError('Use1..100 finite cycles')
    if not math.isfinite(base_pose_hz) or not 1 <= base_pose_hz <= 120:
        raise CADError('Nominal pose timebase must be1..120Hz')
    trace = trace_motion(cad, motion_index, updates=10000, global_rate=global_rate)
    motion = trace['motion']
    if motion['motion_flags'] & 0x04000000:
        raise CADError('Indefinite end holding requires an explicit observed duration')
    looping = bool(motion['motion_flags'] & 0x80000000)
    if not looping and cycles != 1:
        raise CADError('Only loop Motion can request multiple cycles')
    decoded = cad.decode_sequence(trace['sequence'], tables)
    if decoded['errors'] or not decoded['coverage']['complete']:
        raise CADError('Timed Action requires a completely decoded CAD sequence')
    dt = global_rate / 4096 / base_pose_hz
    samples, boundaries = [], [0]
    for row in trace['updates']:
        if row['action'] == 'loop_restart':
            boundaries.append(row['update'])
            if len(boundaries) == cycles + 1:
                break
        elif row['action'] == 'successor_or_recovery_required':
            boundaries.append(row['update'])
            break
        block = row['displayed_block']
        if block is None or not 0 <= block < len(decoded['frames']):
            raise CADError('Scheduler selected an unavailable CAD block')
        post_rate = (max(4096, row['rate_q12']-motion['speed_acc'])
                     if row['rate_q12'] > 4096 and motion['speed_acc'] else row['rate_q12'])
        samples.append(dict(row, rate_q12=post_rate, time_seconds=row['update'] * dt, block=block,
                            vectors=decoded['frames'][block]['vectors']))
    if len(boundaries) != cycles + 1 or not samples:
        raise CADError('Requested action exceeds the10000-update bound')
    return {'scope': 'Nominal ordinary CAD playback; constant pose holds, original Motion rate and loop accumulator carry.',
            'timing_mode': 'NOMINAL', 'motion_index': motion_index, 'global_id': trace['sequence'],
            'motion_name': motion['name'], 'base_pose_hz': base_pose_hz, 'global_rate_q12': global_rate,
            'samples': samples, 'end_seconds': boundaries[-1] * dt,
            'cycle_intervals': [b-a for a, b in zip(boundaries, boundaries[1:])],
            'cycle_durations_seconds': [(b-a) * dt for a, b in zip(boundaries, boundaries[1:])]}
