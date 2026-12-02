"""Encode bounded joint edits with the native producer/reader schedule."""
from collections import Counter
from struct import pack, unpack_from

from .grouped_prefix import BoundCommand, BoundPacket, compile_prefixes
from .normals import normal_word
from .rebuild import HALVES, ORDINARY, Reconstruction, STREAMS, require
from .writer import _normal, packed_xyz


def _padding(bmd, node, packet, active_starts):
    """Recognize the direct command-word array and its zero corner-capacity tail."""
    want = dict(sect2_off=4*packet.c4, idx_off=8*len(packet.commands),
                data_off=32*len(packet.commands),
                post_off=sum(len(r.rgba) for r in packet.commands),
                sect3_off=sum(len(r.rgba) for r in packet.commands))
    for role, _ in STREAMS:
        offset = getattr(node, role)
        sizes = (want[role], 12*packet.c4) if role == 'sect2_off' else (want[role],)
        require(active_starts[offset] == 1 and bmd.stream_spans.get(offset) in sizes,
                f'{node.name}: {role} has an unresolved native window')
    start = bmd.resource_offset(node.sect3_off)
    require(not any(bmd.data[start+len(packet.s3):start+want['sect3_off']]),
            f'{node.name}: S3 has an opaque nonzero tail')


def serialize_edits(bmd, document, physical, bindings, prefixes, rows, dirty,
                    positions, tokens, coords, pivots, attribute_request, loss, omitted):
    words = {w.token: w.word for ws in positions.values() for w in ws}
    old_words = {w.token: w.word for p in bindings.values() for w in p.positions}
    changed = {}
    seen = set()
    active_starts = Counter(getattr(node, role) for node in bmd.submeshes if node.C0
                            for role, _ in STREAMS if role != 'sect2_off' or node.C4)
    for owner in sorted(dirty):
        node = bmd.submeshes[owner]
        require(node.bone_id and node.node_type_bone & ~0xfff == ORDINARY and owner in bindings,
                f'{node.name}: a changed packet is protected')
        require(not any(i == owner for i, _, _ in omitted),
                f'{node.name}: a changed packet has hidden or unresolved command halves')
        _padding(bmd, node, physical.packets[owner], active_starts)
        old = bindings[owner]
        commands, s3 = [], []
        for ci, half, vertices, original, samples in sorted(rows[owner], key=lambda row: row[:2]):
            donor = old.commands[ci]
            targets = tuple(tokens[v] for v in vertices)
            require(len(set(targets)) == 3, 'a face has repeated author point identities')
            old_order = tuple(donor.corners[j][0] for j in HALVES[half])
            require(original == old_order, 'face donor disagrees with physical index order')
            oriented = tuple(targets[i:]+targets[:i] for i in range(3))
            exact_half = tuple(t for t in targets if t in old_words) == targets
            require(old_order in oriented if exact_half else
                    any(t[:2] in tuple(zip(old_order, old_order[1:]+old_order[:1]))
                        and t[2] not in old_words for t in oriented),
                    'face has no oriented source boundary')
            require(all(t[0] == owner or t in prefixes[owner] for t in targets),
                    'a face reads a producer outside its verified prefix')
            seen.update(targets)
            exact = {}
            for j in HALVES[half]:
                t, negative = donor.corners[j]
                exact[t] = negative, donor.rgba[4*j+3]
            own = {(sign, fourth) for t, (sign, fourth) in exact.items() if t[0] == owner}
            target_corners, color = [], []
            for index, (t, (uv, rgba)) in enumerate(zip(targets, samples, strict=True)):
                if t in exact:
                    negative, fourth = exact[t]
                else:
                    require(t[0] == owner and len(own) == 1, 'new corner has ambiguous sign or fourth byte')
                    negative, fourth = next(iter(own))
                request = {}
                attribute_request(request, index, uv, rgba)
                target_corners.append((t, negative))
                color.append(bytes((*request[index]['rgb'], fourth)))
            corners = tuple(u for u, _ in samples)
            unused = donor.uv[-8:] if len(donor.corners) == 3 else pack('<2f', *corners[-1])
            commands.append(BoundCommand(tuple(target_corners),
                                         pack('<6f', *(c for uv in corners for c in uv))+unused,
                                         b''.join(color)))
            geom = tuple(tuple(a+round(p*511) for a,p in zip(packed_xyz(words[t]), pivots[t[0]]))
                         for t in targets)
            quantized = _normal(geom)
            authored = _normal(tuple(coords[v] for v in vertices))
            require(sum(a*b for a,b in zip(quantized, authored)) > 0,
                    'changed triangle collapses or reverses after quantization')
            source_word = unpack_from('<I', old.s3, 4*ci)[0]
            if exact_half and all(words[t] == old_words[t] for t in targets):
                s3.append(source_word)
            else:
                # The existing direct neutral-grid policy is geometric rest
                # evidence only. Keep the donor high bits and zero mixed words.
                mixed = any(t[0] != owner for t in targets)
                s3.append(0 if mixed and source_word == 0 else
                          normal_word(geom) | (source_word & 0xc0000000))
        require(commands and commands[0].rgba[3] & 2 == old.commands[0].rgba[3] & 2,
                f'{node.name}: changed first command would change texture-loader mode')
        require(node.shared_verts + 3*len(positions[owner]) <= 3072,
                f'{node.name}: rebuilt scratch writes exceed capacity')
        changed[owner] = BoundPacket(tuple(positions[owner]), tuple(commands),
                                     pack(f'<{len(s3)}I', *s3))
    require(words.keys()-old_words.keys() <= seen, 'a new point has no BMD face')
    # Protect unattested old words, including native loose points elsewhere.
    for owner in bindings.keys()-dirty:
        require(tuple(positions[owner]) == bindings[owner].positions,
                'outside producer words changed')
    plan = compile_prefixes(physical, changed, preserve_direct_interference=True, ordered_direct=True)
    require(plan.edits.keys() <= dirty, 'joint edit would change an unrelated packet schedule')
    payload, _ = physical.serialize(plan.edits, command_s3_padding=True)
    return Reconstruction(document, payload, tuple(sorted(plan.edits)), tuple(loss))
