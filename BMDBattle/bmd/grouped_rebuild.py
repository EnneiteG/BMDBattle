"""Encode the shared mesh edit records as provenance-bound grouped packets."""
from dataclasses import dataclass, replace
from pathlib import Path
from collections import Counter, defaultdict
import struct

from . import prefix_tags
from .grouped_codec import (GroupedDocument, compact_corner_order, compact_s3_donors, encode_s3,
                            require, s3_compact_corner_rows, s3_word_rows)
from .grouped_prefix import BoundCommand, BoundPacket, OwnedWord, compile_prefixes, source_bindings
from .normals import normal_word
from .rebuild import HALVES, ManualCornerDonors, Reconstruction, _same_ray, _uniform, explicit_corner
from .writer import _normal, packed_xyz


def _float2(uv):
    return struct.pack('<2f', *uv)


def _compact_grid(value, invert):
    """Recover byte-grid intent after Blender's exact float32 display cast."""
    q = round((1-value if invert else value)*255)
    if 0 <= value <= 1 and 0 <= q <= 255:
        decoded = 1-q/255 if invert else q/255
        if _float2((value, 0)) == _float2((decoded, 0)):
            return decoded
    return value


def _words(old, edit, suffix=False, edge_tags=None, *, local_edge_tag=None):
    retained = [p for p, _ in edit.points if p is not None]
    require(len(set(retained)) == len(retained) and
            all(0 <= p < len(old.positions) for p in retained),
            'invalid position provenance')
    # A duplicated face can be disconnected from every retained vertex. Its
    # ordered source half still identifies each original word if the three
    # new positions are an exact oriented translation on the encoded grid.
    copied_tags = {}
    owner = old.positions[0].token[0] if old.positions else None
    words = {p.token: p.word for p in old.positions}
    for tri in edit.triangles:
        require(len(tri.explicit_corners) == 3, 'invalid explicit corner assignment count')
        if tri.donor is None or not all(type(i) is int and edit.points[i][0] is None for i in tri.points):
            continue
        ci, half = tri.donor
        keys = tuple(old.commands[ci].corners[j][0] for j in HALVES[half])
        if any(k[0] != owner or k not in words for k in keys):
            continue
        target = tuple(edit.points[i][1] for i in tri.points)
        if not any(_normal(target)):
            continue
        rotations = []
        for j in range(3):
            row = keys[j:]+keys[:j]
            if len({tuple(a-b for a, b in zip(pos, packed_xyz(words[k])))
                    for pos, k in zip(target, row)}) == 1:
                rotations.append(row)
        if len(rotations) == 1:
            for i, k in zip(tri.points, rotations[0]):
                copied_tags.setdefault(i, set()).add(words[k] & 0xc0000000)
    result = []
    for i, (p, xyz) in enumerate(edit.points):
        if p is None:
            neighbors = {edit.points[k][0] for tri in edit.triangles if i in tri.points
                         for k in tri.points if type(k) is int and edit.points[k][0] is not None}
            if edge_tags and i in edge_tags:
                tags = edge_tags[i]
            elif suffix:
                tags = 0
            else:
                donors = copied_tags.get(i) or {old.positions[k].word & 0xc0000000
                                               for k in (neighbors or range(len(old.positions)))}
                if len(donors) != 1 and not copied_tags.get(i) and local_edge_tag and local_edge_tag(i):
                    tags = 0
                else:
                    tags = _uniform(donors, 'new grouped position has no unique packed high-bit donor')
            token = (old.positions[0].token[0], len(old.positions)+i)
        else:
            token = old.positions[p].token
            tags = old.positions[p].word & 0xc0000000
        require(len(xyz) == 3 and all(type(v) is int and -512 <= v <= 511 for v in xyz),
                'position outside signed10')
        result.append(OwnedWord(token, tags | sum((v & 1023) << (10*k) for k, v in enumerate(xyz))))
    return tuple(result)


def _encode(physical, owner, old, edit, loss, positions, previous, current, shared_edges, ancestry,
            *, automatic_s3=False, fixed_repeated_move=False, fixed_direct_move=False,
            extended_growth=False):
    codec = physical.codec
    direct = physical.bmd.position_count_mode == 'direct'
    pivots = None

    def rest_geom(tokens, words):
        nonlocal pivots
        if pivots is None:
            from ..cad.pose import rest_transforms
            pivots = {i: tuple(round(x*511) for x in pos)
                      for i, (_, pos) in rest_transforms(physical.bmd).items()}
        return tuple(tuple(x+y for x, y in zip(packed_xyz(words[t]), pivots[t[0]])) for t in tokens)
    if not edit.triangles and not edit.carry:
        require(not positions, 'a packet with no faces cannot retain own positions')
        return BoundPacket((), (), b'', old.rgba_tail)

    # Distinguish S3 only if we actually reorder/remove commands or need a
    # new normal; position/UV edits with stable rays need not guess its layout.
    s3 = None

    def source_s3():
        nonlocal s3
        if s3 is None:
            packet = physical.packets[owner]
            if direct:
                s3 = ('direct', tuple(w for w, in struct.iter_unpack('<I', packet.s3)), ())
                return s3
            try:
                style, words = s3_word_rows(packet)
                s3 = (style, words, ())
            except ValueError:
                if not codec.compact:
                    raise
                rows, supported = s3_compact_corner_rows(packet)
                s3 = ('compact_corner', rows, compact_s3_donors(packet, rows, supported))
        return s3

    def new_normal(geom, donors):
        style, words, _ = source_s3()
        require(style != 'compact_corner', 'new or moved face needs an unproven compact corner S3 rule')
        bits = _uniform((words[i] & 0xc0000000 for i in donors),
                        'new grouped face has no unique normal high bits')
        require(any(_normal(geom)), 'new or changed face collapses after quantization')
        return normal_word(geom) | bits

    def command(corners, uv, rgba, donor=None):
        n = len(corners)
        if donor is not None and len(donor.corners) == n and all(
                _float2(a) == _float2(b) for a, b in zip(uv, codec.decode_uv(donor.uv, n))):
            raw = donor.uv
        else:
            # Exact float32 display of ANY compact grid value must map back
            # to that grid point, including for newly interpolated loops.
            if codec.compact:
                uv = tuple((_compact_grid(u, False), _compact_grid(v, True)) for u, v in uv)
            unused = b''
            if n == 3:
                unused = (donor.uv[-codec.uv_size//4:] if donor and len(donor.corners) == 3
                          else codec.encode_uv((uv[-1],)*4, b'')[-codec.uv_size//4:])
            raw = codec.encode_uv(uv, unused)
        if codec.compact:
            error = max(abs(a-b) for before, after in zip(uv, codec.decode_uv(raw, n))
                        for a, b in zip(before, after))
            if error > 1e-7:
                loss.append(dict(owner=owner, max_uv_quantization_error=error))
        return BoundCommand(corners, raw, b''.join(rgba))

    authored, generated, translated = {}, [], set()
    explicit_recompute = set()
    edge_donors = None
    source_corners = None
    for i in edit.carry:
        corners = old.commands[i].corners
        if any(current.get(t) != previous[t] for t, _ in corners):
            from .rebuild import zero_s3_repeated_triangle
            raw = physical.packets[owner].commands[i].indices
            require(fixed_repeated_move and all(t in current for t, _ in corners)
                    and len(raw) == 3 and zero_s3_repeated_triangle(
                        physical.bmd.submeshes[owner], (*raw, codec.sentinel),
                        source_s3()[1][i], bound=True),
                    'shared or hidden source command uses a removed or moved own position')
        # Cross-packet inherited moves are checked again by compile_prefixes.
    from .folded_quad import folded
    def fold_source(ci, half):
        donor = old.commands[ci]
        if len(donor.corners) != 4 or any(t[0] != owner or neg for t,neg in donor.corners):
            return None
        style, words, _ = source_s3()
        if style != 'command_zero_tail':
            return None
        return (tuple(t[1] for t,_ in donor.corners), tuple(packed_xyz(previous[t]) for t,_ in donor.corners),
                tuple(donor.rgba[3::4]), words[ci])
    folds = {} if codec.compact or direct else folded(edit, fold_source)
    quad_halves = {}
    for row in edit.triangles:
        if row.quad_id is not None:
            quad_halves.setdefault(row.quad_id, []).append(row)

    def resolve(points):
        return tuple(positions[k].token if type(k) is int else k for k in points)

    def native_source_sibling(tri, source):
        halves = quad_halves.get(tri.quad_id, ())
        if len(halves) != 2:
            return False
        return any(other is not tri and not other.native_edge_half and other.donor == tri.donor
                   and any(resolve(other.points) == source[i:]+source[:i] for i in range(3))
                   for other in halves)

    used_source_commands = set(edit.carry) | {tri.donor[0] for tri in edit.triangles if tri.donor is not None}
    for ordinal, tri in enumerate(edit.triangles):
        if ordinal in folds:
            if folds[ordinal] is not None:
                lanes, samples, word = folds[ordinal]
                uv, rgba = zip(*samples)
                cmd = BoundCommand(tuple((positions[i].token, False) for i in lanes),
                                   b''.join(uv), b''.join(rgba))
                generated.append((cmd,None,word))
            continue
        tokens = resolve(tri.points)
        require(all(t in current for t in tokens), 'unknown face position token')
        geom = tuple(packed_xyz(current[t]) for t in tokens)
        require(len(set(tokens)) == 3, 'repeated triangle point')
        mixed = any(t[0] != owner for t in tokens)
        rgb = tuple(map(bytes, tri.rgb))
        donor, slots, matched = None, (), None
        if tri.donor is not None:
            ci, half = tri.donor
            donor = old.commands[ci]
            slots = HALVES[half]
            original = tuple(donor.corners[j][0] for j in slots)
            matched = next((slots[k:]+slots[:k] for k in range(3)
                            if tokens == original[k:]+original[:k]), None)
        zero_mixed = (direct and mixed and donor is not None and
                      source_s3()[1][ci] == 0)
        author_s3 = tri.author_s3
        # Keep the established zero-word direct path and exact shared-edge split
        # ahead of the automatic fallback. Otherwise copy a bound physical word
        # for a proved donor, without interpreting it as an engine normal.
        moved_parent = donor is not None and any(
            (direct or t[0] != owner) and t in current and current[t] != previous[t] for t in original)
        automatic_copy = (automatic_s3 and not author_s3 and not zero_mixed and mixed
                          and not codec.compact and moved_parent and not fixed_direct_move)
        local_s3 = author_s3 or int(automatic_copy)
        if local_s3:
            require(mixed and donor is not None and
                    len({t for t, _ in donor.corners}) == len(donor.corners),
                    'S3 choice needs an unambiguous mixed source triangle')
            if direct:
                require(not zero_mixed, 'direct S3 choice requires a nonzero source word')
            else:
                require(not codec.compact and source_s3()[0] in ('command_zero_tail', 'corner_repeated'),
                        'grouped S3 choice requires a proven physical command word')
            geom = rest_geom(tokens, current)
            before = _normal(rest_geom(original, previous))
            require(sum(a*b for a,b in zip(before, _normal(geom))) > 0,
                     'S3 choice cannot repair a collapsed or reversed triangle')
            if automatic_copy:
                loss.append(dict(owner=owner, source_command=ci, source_half=half,
                                 mixed_s3='physical donor copied', word=f'{source_s3()[1][ci]:08x}'))
        if matched is not None:
            require(not any(tri.explicit_corners),
                    'explicit corner source cannot replace an original face corner')
            unchanged = all(current[t] == previous[t] for t in tokens)
            if (fixed_repeated_move or fixed_direct_move) and not unchanged:
                before = _normal(rest_geom(tokens, previous))
                after = _normal(rest_geom(tokens, current))
                require(sum(a*b for a,b in zip(before, after)) > 0,
                        'fixed shared move collapses or reverses a source half at rest')
            require(not author_s3 or not unchanged, 'unchanged triangle needs no S3 choice')
            require(not mixed or unchanged or zero_mixed or local_s3 or fixed_direct_move,
                    f'changed mixed source {owner}:{ci}:{half} needs a local S3 choice')
            if local_s3:
                same = local_s3 > 0
                if not same:
                    explicit_recompute.add(tri.donor)
            else:
                same = (unchanged or zero_mixed or fixed_direct_move
                        or _same_ray(_normal(tuple(packed_xyz(previous[t]) for t in tokens)), _normal(geom)))
            values = dict(zip(matched, ((donor.corners[j], uv, r+donor.rgba[4*j+3:4*j+4])
                                        for j, uv, r in zip(matched, tri.uvs, rgb))))
            require(tri.donor not in authored, 'duplicate source half')
            authored[tri.donor] = values, same, geom
        else:
            require(not fixed_direct_move, 'fixed direct move needs every original oriented half')
            candidates = (ci,) if donor is not None else range(len(old.commands))
            if direct and tri.replacement_commands and not mixed:
                # The Blender pass proved a unique oriented rim of fully removed
                # triangles. Unrelated mixed commands cannot supply its sign or
                # opaque bytes. Recheck the physical donor contract before use.
                replaced = tri.replacement_commands
                require(donor is None and not any(tri.explicit_corners)
                        and len(set(replaced)) > 1 and not used_source_commands.intersection(replaced)
                        and all(type(i) is int and 0 <= i < len(old.commands) for i in replaced),
                        'replacement patch must use only fully removed own commands')
                require(all(len(old.commands[i].corners) == 3
                            and all(t[0] == owner and not negative for t, negative in old.commands[i].corners)
                            for i in replaced), 'replacement patch requires unsigned own triangles')
                candidates = replaced
            cmds = tuple(old.commands[j] for j in candidates)
            split_edge = None
            if local_s3 or zero_mixed:
                require(oriented_descendant(tokens, original, ancestry),
                        "mixed S3 choice lacks an oriented parent")
                if author_s3:
                    unchanged_edge = [t for t in tokens if t not in previous]
                    # An exact ordinary edge split already has a proven
                    # inherited word. It must not become user-overridable.
                    if len(unchanged_edge) == 1 and unchanged_edge[0] in shared_edges:
                        midpoint, = unchanged_edge
                        edge = shared_edges[midpoint]
                        if set(edge) <= set(original) and all(current.get(t) == previous[t] for t in original):
                            m = packed_xyz(current[midpoint])
                            a, b = (packed_xyz(previous[t]) for t in edge)
                            require(any(abs(2*x-y-z) > 1 for x, y, z in zip(m, a, b)),
                                    'proven original edge split needs no S3 choice')
            elif mixed:
                introduced = [t for t in tokens if t not in previous]
                require(donor is not None and len(introduced) == 1 and introduced[0] in shared_edges,
                         f'new mixed face needs a proven shared edge or a local S3 choice ({tri.donor})')
                midpoint, = introduced
                split_edge = shared_edges[midpoint]
                require(set(split_edge) <= set(original)
                        and all(current.get(t) == previous[t] for t in original),
                        'mixed split changed a donor position')
                m = packed_xyz(current[midpoint])
                a, b = (packed_xyz(previous[t]) for t in split_edge)
                require(all(abs(2*x-y-z) <= 1 for x, y, z in zip(m, a, b)),
                        'mixed split leaves its quantized midpoint')
                order = next(j for j in range(3) if
                             {original[j], original[(j+1)%3]} == set(split_edge))
                u, v, w = original[order:]+original[:order]
                require(any(tokens == child[j:]+child[:j]
                            for child in ((u, midpoint, w), (midpoint, v, w)) for j in range(3)),
                        'mixed split is not an oriented child of its donor')
            local = {}
            if donor is None and tri.manual_edges:
                if edge_donors is None:
                    edge_donors = ManualCornerDonors(
                        tuple((t, neg, row.rgba[4*k+3]) for k, (t, neg) in enumerate(row.corners))
                        for row in old.commands)
                local = edge_donors.for_polygon(tri.manual_edges)
            corner_rows = []
            for token, color, ref in zip(tokens, rgb, tri.explicit_corners):
                exact = ([local[token]] if token in local else
                          [(neg, row.rgba[4*k+3]) for row in cmds
                           for k, (t, neg) in enumerate(row.corners) if t == token])
                if ref is not None:
                    if source_corners is None:
                        source_corners = tuple(tuple((t, neg, row.rgba[4*k+3])
                                                     for k, (t, neg) in enumerate(row.corners))
                                               for row in old.commands)
                    sign, extra = explicit_corner(owner, token, token in previous, ref, source_corners)
                    require(len(set(exact)) != 1 or exact[0] == (sign, extra),
                            'explicit corner source contradicts the proven grouped corner')
                elif exact:
                    sign, extra = _uniform(exact, 'ambiguous original grouped corner sign or fourth byte')
                elif (zero_mixed or local_s3) and token in ancestry:
                    parents = ancestry[token]
                    sign = token[0] != owner
                    cues = [(neg, donor.rgba[4*k+3]) for k, (t, neg) in enumerate(donor.corners)
                            if k in slots and t in parents]
                    compatible = [aux for neg, aux in cues if neg == sign]
                    extra = _uniform(compatible, "mixed S3 split has no compatible donor corner")
                elif split_edge and token == midpoint:
                    sign, extra = _uniform(
                        ((neg, donor.rgba[4*k+3]) for k, (t, neg) in enumerate(donor.corners)
                         if k in slots and t in split_edge),
                        'shared midpoint has ambiguous endpoint sign or fourth byte')
                else:
                    # In converted direct packets, a new own position is not
                    # evidence for a signed inherited lane. Compare the source
                    # incidences of its own class, without changing any of the
                    # surviving signed indices or guessing a negative own one.
                    own_corner = extended_growth and direct and not mixed and token not in previous
                    signs = {neg for row in cmds for t, neg in row.corners
                             if not own_corner or t[0] == owner}
                    require(signs == {False} if own_corner else True not in signs,
                            'new grouped corner has ambiguous sign')
                    sign = False
                    extra = _uniform((e for row in cmds for e in row.rgba[3::4]),
                                     'new grouped corner has no unique fourth byte donor')
                corner_rows.append(((token, sign), color+bytes((extra,))))
            corners, rgba = zip(*corner_rows)
            style, corner_words, proven = source_s3()
            if style == 'compact_corner':
                require(donor is not None and all(t not in previous for t in tokens)
                        and ci in proven,
                        'new or moved face needs an unproven compact corner S3 rule')
                row = compact_corner_order(corner_words[ci])
                donor_slots = tuple(donor.corners[j][0] for j in slots)
                source = tuple(packed_xyz(previous[t]) for t in donor_slots)
                shifts = [(slots[k:]+slots[:k], {tuple(a-b for a, b in zip(geom[j], source[(j+k)%3]))
                                                for j in range(3)})
                          for k in range(3)]
                matches = [rotation for rotation, delta in shifts if len(delta) == 1]
                require(len(matches) == 1 and any(_normal(geom)),
                        'compact corner S3 permits only an exact translation of a rigid donor face')
                translated.update(tokens)
                generated.append((command(corners, tri.uvs, rgba, donor), None,
                                  tuple(row[j] for j in matches[0])))
            elif (direct and tri.native_edge_half and not mixed and donor is not None
                  and len(donor.corners) == 3 and not any(_normal(geom))
                  and native_source_sibling(tri, original)
                  and native_edge_on_grid(tokens, original, previous, current, ancestry)):
                # Three distinct indices already form a line in Blender.
                # Preserve the actual loop triangle; no area or normal is invented.
                loss.append(dict(owner=owner, native_zero_area_half=tri.donor))
                generated.append((command(corners, tri.uvs, rgba, donor), ci, None))
            elif zero_mixed or split_edge or local_s3 > 0:
                # Preserve the physical donor word, including zero.
                generated.append((command(corners, tri.uvs, rgba, donor), ci, None))
            else:
                generated.append((command(corners, tri.uvs, rgba, donor), None,
                                  new_normal(geom, candidates)))

    rows = []
    for ci, donor in enumerate(old.commands):
        if ci in edit.carry:
            rows.append((donor, ci, None))
            continue
        first, second = (authored.get((ci, h)) for h in range(2))
        if first and second and first[1] and second[1] and all(
                first[0][k] == second[0][k] for k in (1, 2)):
            values = first[0] | second[0]
            corners, uv, rgba = zip(*(values[k] for k in range(4)))
            rows.append((command(corners, uv, rgba, donor), ci, None))
        else:
            for index, (slots, half) in enumerate(zip(HALVES, (first, second))):
                if half is None:
                    continue
                values, same, geom = half
                corners, uv, rgba = zip(*(values[k] for k in slots))
                keep = same and len(donor.corners) == 3
                if any(t[0] != owner for t, _ in corners):
                    require(same or (ci, index) in explicit_recompute,
                            'mixed surviving half changed its positions')
                    rows.append((command(corners, uv, rgba, donor), ci if same else None,
                                 None if same else new_normal(geom, (ci,))))
                    continue
                if (not keep and same and len(donor.corners) == 4
                        and all(current.get(t) == previous[t] for t, _ in corners)
                        and source_s3()[0] in ('corner_repeated', 'command_zero_tail')):
                    from .essai_s3 import compatible_ray
                    keep = compatible_ray(source_s3()[1][ci], geom)
                # Same ray permits preserving the original S3 exactly. A
                # surviving half of a quad has its own quantized face normal,
                # or retains its original corner words in the compact layout.
                if not keep and source_s3()[0] == 'compact_corner':
                    _, corner_rows, proven = source_s3()
                    raw_slots = physical.packets[owner].commands[ci].indices
                    require(len(raw_slots) == 4
                            and ci in proven
                            and all(current.get(t) == previous[t] for t, _ in corners),
                            'half-quad has no unchanged, proven compact corner S3 donor')
                    row = compact_corner_order(corner_rows[ci])
                    rows.append((command(corners, uv, rgba, donor), None, tuple(row[k] for k in slots)))
                    continue
                rows.append((command(corners, uv, rgba, donor), ci if keep else None,
                              None if keep else new_normal(geom, (ci,))))
    rows.extend(generated)
    commands = tuple(cmd for cmd, _, _ in rows)
    sizes = tuple(len(cmd.corners) for cmd in commands)
    if sizes == tuple(len(cmd.corners) for cmd in old.commands) and tuple(
            ci for _, ci, _ in rows) == tuple(range(len(old.commands))):
        output_s3 = old.s3
    else:
        style, words, _ = source_s3()
        selected = tuple(words[ci] if ci is not None else word for _, ci, word in rows)
        if style == 'compact_corner':
            require(all(previous.get(t) == word or t in translated for t, word in current.items()),
                    'new or moved point needs an unproven compact corner S3 rule')
            output_s3 = b''.join(struct.pack(f'<{n}I', *row) for n, row in zip(sizes, selected))
        elif style == 'direct':
            output_s3 = struct.pack(f'<{len(selected)}I', *selected)
        else:
            output_s3 = encode_s3(style, sizes, selected)
    return BoundPacket(positions, commands, output_s3, old.rgba_tail)


def plan_shared_prefixes(physical, bound, changed, shared_edges):
    if not shared_edges:
        return compile_prefixes(physical, changed)
    require(len(shared_edges) == 1, 'simultaneous new shared edges have unproven placement')
    token, = shared_edges
    owner = token[0]
    order = physical.order
    readers = [i for i, pkt in changed.items()
               if i != owner and any(t == token for row in pkt.commands for t, _ in row.corners)]
    start = order.index(owner)
    require(readers and all(order.index(i) > start for i in readers),
            'shared split reader occurs before its producer')
    last = max(order.index(i) for i in readers)
    forwarding = {i: (token,) for i in order[start+1:last+1]}
    positions = changed[owner].positions
    midpoint, = (word for word in positions if word.token == token)
    retained = tuple(word for word in positions if word.token != token)
    best = None
    first_error = None
    candidates = [retained[:slot]+(midpoint,)+retained[slot:]
                  for slot in range(len(retained), -1, -1)]
    candidates.extend(retained[:slot]+(midpoint,)+retained[slot+1:]+retained[slot:slot+1]
                      for slot in range(len(retained)-1))
    for arrangement in candidates:
        proposed = changed | {owner: replace(changed[owner], positions=arrangement)}
        try:
            plan = compile_prefixes(physical, proposed, forwarded=forwarding)
            require(not getattr(physical, "protected", set()) & plan.edits.keys(),
                    "protected direct packet bytes would change")
        except ValueError as error:
            if first_error is None:
                first_error = error
            continue
        remapped_rows = remapped_lanes = 0
        for i, pkt in bound.items():
            final = {t: j for j, t in enumerate(plan.pools.get(i, ()))}
            for raw, command in zip(physical.packets[i].commands, pkt.commands, strict=True):
                remapped = sum(t in final and abs(v) != final[t]
                               for v, (t, _) in zip(raw.indices, command.corners, strict=True))
                remapped_rows += bool(remapped)
                remapped_lanes += remapped
        score = remapped_rows, remapped_lanes
        if best is None or score < best[0]:
            best = score, plan
    if best is None:
        raise ValueError(f'no proven shared position placement: {first_error}')
    return best[1]


class InheritedMovementNeedsReview(ValueError):
    pass


def reconstruct(bmd, document, edits, quantization=(), *, shared_edges=None, ancestry=None,
                automatic_s3=False, fixed_repeated_move=False, fixed_direct_move=False,
                preserve_direct_interference=False, extended_growth=False):
    require(bmd.data == document.source_bytes, 'source changed during preparation')
    if bmd.position_count_mode == 'direct':
        from .direct_prefix import DirectDocument
        physical = DirectDocument(bmd)
    else:
        physical = GroupedDocument(bmd)
    require(not edits.keys() & physical.locked, 'opaque packet cannot be edited')
    bound, prefixes = source_bindings(physical)
    shared_edges = shared_edges or {}
    ancestry = ancestry or {}
    previous = {p.token: p.word for packet in bound.values() for p in packet.positions}
    current = dict(previous)
    loss = list(quantization)
    changed, certificates = {}, {}
    encoded_positions = {}
    inferred_partitions = set()
    if fixed_repeated_move or fixed_direct_move:
        require(bmd.position_count_mode == 'direct' and not shared_edges,
                'movement requires fixed direct position slots')
    if fixed_direct_move:
        require(not physical.protected & edits.keys() and not any(edit.carry for edit in edits.values()),
                'fixed direct movement cannot include a protected or unresolved reader')
    for owner, edit in edits.items():
        node = bmd.submeshes[owner]
        require(node.bone_id and node.node_type_bone & ~0xfff == 0x1000,
                f'node {owner}: protected ID0 or nonordinary packet')
        require(owner in bound, f'node {owner}: missing physical packet')
        require(bound[owner].positions or not edit.points,
                f'node {owner}: prefix-only packet has no own-position interval')
        try:
            certificates[owner] = prefix_tags.certificate(bmd,owner,edits)
            count = len(bound[owner].positions)
            if fixed_repeated_move or fixed_direct_move:
                require(tuple(p for p, _ in edit.points) == tuple(range(count)),
                        'movement changes position slot identities')
            tags = {token[1]-count: _uniform((previous[t] & 0xc0000000 for t in edge),
                                            'shared split endpoints have different position tags')
                    for token, edge in shared_edges.items() if token[0] == owner}
            partition = (bmd.position_count_mode == "direct" 
                         and exact_tag_partition(bmd, owner))
            local_edge_tag = None
            if bmd.position_count_mode == 'triplet_groups' and not physical.codec.compact and not physical.locked:
                def local_edge_tag(index):
                    if not local_edge_position(owner, index, edit, bound[owner], previous, ancestry):
                        return False
                    if not prefix_tags.exact_bound_partition(bound, prefixes, owner):
                        return False
                    inferred_partitions.add(owner)
                    return True
            positions = encoded_positions[owner] = _words(
                bound[owner], edit, certificates[owner] is not None or partition, tags,
                local_edge_tag=local_edge_tag)
            for word in bound[owner].positions:
                del current[word.token]
            current.update((word.token, word.word) for word in positions)
        except ValueError as error:
            raise ValueError(f'Grouped BMD: node {owner} ({node.name}): {error}') from error
    for owner, edit in edits.items():
        try:
            changed[owner] = _encode(physical, owner, bound[owner], edit, loss,
                                     encoded_positions[owner], previous, current, shared_edges, ancestry,
                                     automatic_s3=automatic_s3, fixed_repeated_move=fixed_repeated_move,
                                      fixed_direct_move=fixed_direct_move, extended_growth=extended_growth)
        except ValueError as error:
            node = bmd.submeshes[owner]
            raise ValueError(f'Grouped BMD: node {owner} ({node.name}): {error}') from error
    # A consumer also marked dirty may still have carried shared faces. Do not
    # mistake its presence in `changed` for a pose-aware review of those faces.
    moved = {v.token for i, pkt in changed.items() for v in pkt.positions
             if v.token[1] < len(bound[i].positions)
             and v.word != bound[i].positions[v.token[1]].word}
    if any(t in moved and t[0] != owner for owner, packet in bound.items() if owner not in changed
           for cmd in packet.commands for t, _ in cmd.corners):
        raise InheritedMovementNeedsReview('Grouped BMD: inherited movement requires explicit normal/pose review')
    if preserve_direct_interference:
        require(bmd.position_count_mode == 'direct' and not shared_edges,
                'direct growth proof requires unmodified inherited position ownership')
        plan = compile_prefixes(physical, changed, preserve_direct_interference=True)
    else:
        plan = plan_shared_prefixes(physical, bound, changed, shared_edges)
    if fixed_repeated_move or fixed_direct_move:
        for owner, packet in plan.edits.items():
            old = physical.packets[owner]
            require(packet.prefix == old.prefix and packet.c4 == old.c4
                    and len(packet.commands) == len(old.commands)
                    and all((a.indices, a.uv, a.rgba) == (b.indices, b.uv, b.rgba)
                            for a, b in zip(packet.commands, old.commands, strict=True)),
                    'movement changes command lanes, attributes or scratch footprint')
            require(not fixed_direct_move or packet.s3 == old.s3,
                    'fixed direct movement changes an original S3 word')
    if fixed_direct_move:
        loss.append(dict(mixed_s3='original physical words retained; engine pose/normal usage unverified'))
    # Scope the new physical layout to combined edits in one packet. Simple
    # copies and multi-packet remaps retain their existing serialization.
    detach = False
    if len(edits) == 1 and edits.keys() == plan.edits.keys():
        owner, = edits
        before = {v.token for v in bound[owner].positions}
        after = {v.token for v in changed[owner].positions}
        detach = bool(before-after and after-before)
    payload, _ = physical.serialize(plan.edits, detach_dormant=detach)
    if inferred_partitions:
        rebuilt = GroupedDocument(type(bmd).from_bytes(bmd.filepath, payload))
        written, written_prefixes = source_bindings(rebuilt)
        require(not rebuilt.locked and all(owner in written and prefix_tags.exact_bound_partition(
                written, written_prefixes, owner) for owner in inferred_partitions),
                'reconstructed S2 tags no longer match physical prefix and reader identities')
    for index, traced in certificates.items():
        if traced is not None:
            rebuilt = type(bmd).from_bytes(bmd.filepath,payload)
            prefix_tags.verify(bmd, rebuilt, index, edits[index], traced)
    if bmd.position_count_mode == 'direct':
        return Reconstruction(document, payload, tuple(sorted(plan.edits)), tuple(loss))
    return GroupedReconstruction(document, payload, tuple(sorted(plan.edits)), tuple(loss),
                                 tuple(sorted(physical.locked)))


@dataclass(frozen=True)
class GroupedReconstruction(Reconstruction):
    locked_packets: tuple = ()

    def report(self):
        report = super().report()
        return {**report, 'scope': 'Experimental grouped reconstruction; no game qualification.',
                'packet_layout': 'triplet_groups',
                'locked_opaque_packets': self.locked_packets,
                'changed_bytes': abs(len(self.payload)-len(self.document.source_bytes))
                + sum(a != b for a, b in zip(self.payload, self.document.source_bytes))}

    def write_new(self, destination):
        path = Path(destination)
        require(self.document.source_path.read_bytes() == self.document.source_bytes,
                'source changed before writing')
        created = False
        try:
            with path.open('xb') as handle:
                created = True
                handle.write(self.payload)
            if path.read_bytes() != self.payload:
                raise OSError('Grouped BMD written file differs from the validated bytes')
        except OSError:
            if created:
                path.unlink(missing_ok=True)
            raise
        return self.report()


def exact_tag_partition(before, owner):
    # No inference from vertex number or geometry; check the old physical use.
    from struct import unpack_from
    seen, read = set(), set()
    for i, pool in before.iter_position_pools():
        node = before.submeshes[i]
        seen.update(t[1] for t, _ in pool[:node.shared_verts] if t[0] == owner)
        for cmd in before.get_commands(node):
            if cmd.opaque or any(slot >= len(pool) for slot in cmd.indices):
                return False
            read.update(pool[slot][0][1] for slot in cmd.indices
                        if slot < node.shared_verts and pool[slot][0][0] == owner)
    node = before.submeshes[owner]
    words = unpack_from(f'<{node.C4}I', before.data,
                        before.resource_offset(node.sect2_off, 4*node.C4))
    return bool(seen) and seen == read and tuple(w >> 30 for w in words) == (
        (2,)*len(seen) + (0,)*(len(words)-len(seen))) and seen == set(range(len(seen)))


def local_edge_position(owner, index, edit, old, previous, ancestry):
    """A new own-only point must have an oriented split of a physical half."""
    count = len(old.positions)
    target = owner, count + index
    parents = ancestry.get(target, ())
    if len(set(parents)) != 2 or not all(t in previous for t in parents):
        return False

    def token(ref):
        if type(ref) is not int:
            return ref
        original, _ = edit.points[ref]
        return owner, original if original is not None else count + ref

    def oriented_child(point):
        endpoints = ancestry.get(token(point), ())
        for tri in edit.triangles:
            if point not in tri.points or tri.donor is None:
                continue
            command, half = tri.donor
            donor = old.commands[command]
            if len({t for t, _ in donor.corners}) != len(donor.corners):
                continue
            source = tuple(donor.corners[j][0] for j in HALVES[half])
            if set(endpoints) <= set(source) and oriented_descendant(tuple(map(token, tri.points)), source, ancestry):
                return True
        return False

    if oriented_child(index):
        return True
    return attached_edge_copy(index, edit, token, ancestry, oriented_child)


def attached_edge_copy(index, edit, token, ancestry, oriented_child):
    """Require a real quad wall with a common translation from a split edge."""
    quads = defaultdict(list)
    for tri in edit.triangles:
        if tri.quad_id is not None:
            quads[tri.quad_id].append(tri.points)

    def parents(point):
        if type(point) is int and edit.points[point][0] is None:
            return frozenset(ancestry.get(token(point), ()))
        return frozenset()

    def shift(base, copy):
        return tuple(b-a for a, b in zip(edit.points[base][1], edit.points[copy][1], strict=True))

    target = parents(index)
    witnesses = set()
    for rows in quads.values():
        if len(rows) != 2 or not any(index in row for row in rows):
            continue
        points = set().union(*rows)
        if len(points) != 4 or not all(type(p) is int for p in points):
            continue
        edges = Counter(frozenset((a, b)) for row in rows for a, b in zip(row, row[1:]+row[:1]))
        for base in points - {index}:
            if (edges[frozenset((base, index))] != 1 or parents(base) != target
                    or not oriented_child(base)):
                continue
            other, copy = sorted(points - {index, base})
            if edges[frozenset((base, other))] != 1:
                other, copy = copy, other
            if (edges[frozenset((base, other))] != 1 or edges[frozenset((index, copy))] != 1
                    or edges[frozenset((other, copy))] != 1
                    or len(parents(other)) != 2 or parents(other) != parents(copy)
                    or not oriented_child(other)):
                continue
            delta = shift(base, index)
            other_delta = shift(other, copy)
            # The same author translation can round to adjacent counts when
            # float32 subdivision places the two walls on different half ties.
            if any(delta) and any(other_delta) and all(
                    abs(a - b) <= 1 for a, b in zip(delta, other_delta, strict=True)):
                witnesses.add(base)
    return len(witnesses) == 1


def oriented_descendant(tokens, parent, ancestry):
    basis = dict(zip(parent, ((0, 0), (2, 0), (0, 2)), strict=True))
    coords = []
    for point in tokens:
        if point in basis:
            coords.append(basis[point])
        else:
            parents = ancestry.get(point, ())
            if len(parents) != 2 or not set(parents) <= basis.keys():
                return False
            a, b = map(basis.__getitem__, parents)
            coords.append(tuple((x+y)/2 for x, y in zip(a, b)))
    (x, y), (u, v), (a, b) = coords
    return (u-x)*(b-y) - (v-y)*(a-x) > 0


def native_edge_on_grid(tokens, parent, previous, current, ancestry):
    """Prove a new point inside an unchanged, mono-owner, oriented source edge."""
    if len(set(parent)) != 3 or len(set(tokens)) != 3 or len({t[0] for t in parent+tokens}) != 1:
        return False
    if any(current.get(t) != previous[t] for t in parent):
        return False
    if not any(_normal(tuple(packed_xyz(previous[t]) for t in parent))):
        return False
    for i, left in enumerate(parent):
        right = parent[(i+1)%3]
        for j in range(3):
            a, midpoint, b = tokens[j:]+tokens[:j]
            if (a,b) != (left,right) or midpoint in previous or set(ancestry.get(midpoint, ())) != {a,b}:
                continue
            x,m,y = (packed_xyz(current[t]) for t in (a,midpoint,b))
            edge = tuple(q-p for p,q in zip(x,y))
            along = tuple(q-p for p,q in zip(x,m))
            return not any(_normal((x,m,y))) and (
                0 < sum(p*q for p,q in zip(edge,along)) < sum(p*p for p in edge))
    return False
