"""Private file writer for one unshared, converted, ordinary ID0 geometry packet."""
from collections import defaultdict
from struct import pack, pack_into, unpack_from

from .geometry import build_mesh_data
from .normals import normal_word
from .parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE
from .rebuild import HALVES, Reconstruction, require, _same_ray
from .writer import packed_xyz, _normal, _cross


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def unique(values, field):
    found = set(values)
    require(len(found) == 1, 'single packet has ambiguous ' + field)
    return next(iter(found))


def half_match(tri, original_ids, commands):
    if any(i is None for i in original_ids):
        return None
    require(tri.donor is not None, 'old-only contour has no authored command')
    j, half = tri.donor
    cmd = commands[j]
    lanes = HALVES[half]
    source = tuple(cmd.indices[k] for k in lanes)
    for offset in range(3):
        if original_ids == source[offset:] + source[:offset]:
            order = lanes[offset:] + lanes[:offset]
            require(tri.uvs == tuple(cmd.uvs[k] for k in order)
                    and tri.rgb == tuple(cmd.colors[k][:3] for k in order),
                    'single packet requires untouched old corner attributes')
            return j, half
    raise ValueError('Topology reconstruction: old-only contour is not an oriented source half')


def command_bytes(data, node, cmd, j):
    pos = PAYLOAD_BASE + node.sect3_off + j * 4
    return (data[pos:pos+4], data[cmd.uv_offset:cmd.uv_offset+32],
            data[cmd.offset:cmd.offset+8], b''.join(map(bytes, cmd.colors)))


def check_moved_half(source, target, word):
    if source == target:
        return
    # Keep the old orientation and plane, even when the authored packed
    # direction differs from the exact geometric normal. Never regenerate S3.
    before, after = _normal(source), _normal(target)
    require(any(before) and _same_ray(before, after), 'move changes an existing half normal')
    q = tuple((((word << shift) & 0xffffffff) ^ 0x80000000) - 0x80000000 for shift in (22,12,2))
    direction = tuple(component >> 19 for component in q)
    for a,b in zip(source,target):
        delta = tuple(v-u for u,v in zip(a,b))
        require(all(sum(d*x for d,x in zip(delta,n)) == 0 for n in (before,direction)),
                'move changes an existing half plane')


def fan_move_words(commands, source, target, words):
    """Recognize an apex-only move on a fixed, oriented four-triangle fan."""
    moved = {i for i, (a, b) in enumerate(zip(source, target, strict=True)) if a != b}
    incident = defaultdict(list)
    for j, cmd in enumerate(commands):
        for v in moved.intersection(cmd.indices):
            incident[v].append((j, cmd.indices))

    result = {}
    for apex in moved:
        faces = incident[apex]
        if len(faces) != 4 or any(len(ids) != 3 or set(ids) & moved != {apex} for _, ids in faces):
            return {}
        rim_next = {ids[(ids.index(apex)+1)%3]: ids[(ids.index(apex)+2)%3] for _, ids in faces}
        if len(rim_next) != 4 or rim_next.keys() != set(rim_next.values()):
            return {}
        a = next(iter(rim_next))
        b = rim_next[a]
        c = rim_next[b]
        d = rim_next[c]
        if len({a, b, c, d}) != 4 or rim_next[d] != a:
            return {}
        rim = tuple(source[i] for i in (a, b, c, d))
        plane = _normal(rim[:3])
        delta = lambda p: tuple(x-y for x, y in zip(p, rim[0]))
        if (not any(plane) or dot(plane, delta(rim[3])) != 0
                or any(dot(plane, _normal((rim[k-2], rim[k-1], rim[k]))) <= 0 for k in range(4))
                or dot(plane, delta(source[apex])) * dot(plane, delta(target[apex])) <= 0):
            return {}
        for j, ids in faces:
            before, after = (tuple(coords[i] for i in ids) for coords in (source, target))
            if (dot(_normal(before), _normal(after)) <= 0
                    or normal_word(before) != int.from_bytes(words[j], 'little')):
                return {}
            result[j] = normal_word(after)
    return result


def moved_triangle_patch_words(commands, source, target, records):
    """A fixed-topology patch with moved triangles and a stationary surround."""
    moved = {i for i, (a, b) in enumerate(zip(source, target, strict=True)) if a != b}
    interior = set()
    result = {}
    for j, cmd in enumerate(commands):
        ids = cmd.indices
        if moved.isdisjoint(ids):
            continue
        # A quad has only one S3 for both render halves. Never derive that
        # word from a triangle. Require the physical writer's triangle format.
        if (len(ids) != 3 or cmd.raw_indices[3] != 32767
                or records[j][1][-8:] != pack('<2f', -1, -1)):
            return None
        before, after = (tuple(points[i] for i in ids) for points in (source, target))
        if (dot(_normal(before), _normal(after)) <= 0
                or normal_word(before) != int.from_bytes(records[j][0], 'little')):
            return None
        result[j] = normal_word(after)
        if moved.issuperset(ids):
            interior.update(ids)
    # Each moved slot belongs to a moving triangle. Isolated apex moves
    # remain subject to the separate fan/side-of-plane proof.
    return result if interior == moved and result else None


def preserves_warped_quads(commands, source, target):
    """Keep authored S3 on an ordered position edit of existing warped quads."""
    moved = {i for i, (a, b) in enumerate(zip(source, target, strict=True)) if a != b}
    covered = set()
    for cmd in commands:
        if not moved.intersection(cmd.indices):
            continue
        before, after = (tuple(points[i] for i in cmd.indices) for points in (source, target))
        if not cmd.is_quad:
            return False
        covered.update(cmd.indices)
        first_before, second_before = _normal(before[:3]), _normal((before[2], before[1], before[3]))
        first_after, second_after = _normal(after[:3]), _normal((after[2], after[1], after[3]))
        if not all(value > 0 for value in (dot(first_before, second_before),
                                           dot(first_after, second_after),
                                           dot(first_before, first_after),
                                           dot(second_before, second_after))):
            return False
        if not all(dot(first, tuple(d-a for a, d in zip(corners[0], corners[3])))
                   for first, corners in ((first_before, before), (first_after, after))):
            return False
    return bool(moved) and moved <= covered


def rewrite_fixed_move(bmd, document, edit, positions, commands, old, high, offsets, quantization,
                       *, fan_move):
    node = bmd.submeshes[0]
    n = len(positions)
    # A fresh BMD carries no Blender operation history. First prove that
    # every slot, command, native half and stream survives in place.
    expected_halves = {(i, half) for i, cmd in enumerate(commands)
                       for half in range(len(cmd.indices)-2)}
    if (len(edit.points) != n or any(p != i for i, (p, _) in enumerate(edit.points))
            or len(edit.triangles) != len(expected_halves)
            or node.sect2_off+12*n > min(offsets)):
        return None
    matches = {half_match(tri, tri.points, commands) for tri in edit.triangles}
    if matches != expected_halves:
        return None
    source_xyz, target_xyz = tuple(map(packed_xyz, positions)), tuple(xyz for _, xyz in edit.points)
    if preserves_warped_quads(commands, source_xyz, target_xyz):
        # Preserve these authored words on the single-packet direct path.
        # The stock PC solid-enabled actor layouts checked for this class
        # have a separate collision packet; neither half gives an exact
        # plane for the existing warped command.
        normal_words = {}
    else:
        if not fan_move:
            return None
        normal_words = moved_triangle_patch_words(commands, source_xyz, target_xyz, old)
        if normal_words is None and not any(c.is_quad for c in commands):
            normal_words = fan_move_words(commands, source_xyz, target_xyz, tuple(row[0] for row in old))
        if not normal_words:
            return None
    raw = bmd.data
    for col, offset in enumerate(offsets):
        active = b''.join(row[col] for row in old)
        start = PAYLOAD_BASE+offset
        require(len(active) <= bmd.stream_spans[offset] and raw[start:start+len(active)] == active,
                'single packet command stream crosses its bound')
    result = bytearray(raw)
    s2, s3 = PAYLOAD_BASE+node.sect2_off, PAYLOAD_BASE+node.sect3_off
    for i, (before, after) in enumerate(zip(source_xyz, target_xyz, strict=True)):
        if before != after:
            pack_into('<I', result, s2+i*4,
                      high << 30 | sum((v & 1023) << (10*k) for k, v in enumerate(after)))
    for j, word in normal_words.items():
        pack_into('<I', result, s3+j*4, word)
    parsed = BMDFile.from_bytes(document.source_path, result)
    require(parsed.corner_encoding == bmd.corner_encoding
            and parsed.position_count_mode == bmd.position_count_mode
            and parsed.submeshes[0].position_count == n
            and tuple(map(packed_xyz, unpack_from(f'<{n}I', result, s2))) == target_xyz
            and parsed.get_commands(parsed.submeshes[0]) == commands
            and not build_mesh_data(parsed).warnings, 'single packet fixed move reparse differs')
    return Reconstruction(document, bytes(result), (0,), tuple(quantization))


def reconstruct(bmd, document, edit, anchors, quantization, *, fixed_move=False, fan_move=False):
    node = bmd.submeshes[0]
    grouped = bmd.position_count_mode == 'triplet_groups'
    logical = node.position_count
    commands = bmd.get_commands(node)
    raw = bmd.data
    n = len(edit.points)
    require(node.C4 and n and not edit.carry and len(anchors) == len(edit.triangles),
            'single packet has incomplete positions or command visibility')
    offsets = (node.sect3_off, node.data_off, node.idx_off, node.post_off)
    require(len(set((*offsets, node.sect2_off))) == 5 and
            node.sect2_off == (1+len(bmd.submeshes))*ENTRY_SIZE and all(o > node.sect2_off for o in offsets),
            'single packet streams are not independently bounded')
    require(all(o in bmd.stream_spans and o % 4 == 0 for o in (*offsets, node.sect2_off)),
            'single packet stream alignment or bound is unknown')
    span2 = bmd.stream_spans[node.sect2_off]
    # Tight input, or index-first layout with protected inherited words.
    # Check both physical reads on the old image: no padding a short file.
    protect_suffix = grouped or len(bmd.submeshes)>1 or span2 == 4*node.C4 or min(offsets) == node.idx_off
    bound = len(raw) - PAYLOAD_BASE - node.sect2_off if span2 == 4*node.C4 else span2
    c4 = (n+2)//3 if grouped else n
    if grouped:
        require(len(bmd.submeshes) == 1 and span2 == logical*4
                and node.sect3_off < node.data_off < node.idx_off < node.post_off
                and n >= logical,
                'single grouped packet requires independent ordered streams and nonshrinking positions')
        bound = len(raw) - PAYLOAD_BASE - node.sect2_off
    require((grouped or n <= 3*node.C4) and 3*max(c4, node.C4) <= 3072
            and 12*max(c4,node.C4) <= bound,
            'single packet transformed position window crosses its bound')
    for idle in bmd.submeshes[1:]:
        require(not (idle.C0 or idle.C4 or idle.shared_verts) and idle.sect2_off == node.sect2_off
                and all(p % 4 == 0 and node.sect2_off+12*max(c4,node.C4) <= p <= len(raw)-PAYLOAD_BASE-4
                        for p in (idle.sect3_off,idle.data_off,idle.idx_off,idle.post_off)),
                'inactive node has an exposed or unbounded stream anchor')
    require(all(not c.opaque and min(c.raw_indices) >= 0 and max(c.indices) < logical
                and len(set(c.indices)) == len(c.indices) for c in commands),
            'single packet contains unresolved, signed or repeated position references')
    words = unpack_from(f'<{logical}I', raw, PAYLOAD_BASE+node.sect2_off)
    high = unique((word >> 30 for word in words), 'position high bits')
    retained = {local for local, _ in edit.points if local is not None}
    require(retained <= set(range(n)), 'cannot retain surviving position ordinals')
    free = iter(sorted(set(range(n))-retained))
    slots = tuple(local if local is not None else next(free) for local, _ in edit.points)
    require(len(set(slots)) == n, 'surviving position ordinal conflict')
    if protect_suffix:
        used = {slots[i] for t in edit.triangles for i in t.points}
        require(set(range(logical,n)) <= used, 'surplus substitution has no edited corner')
    old = tuple(command_bytes(raw,node,c,j) for j,c in enumerate(commands))
    if fixed_move or fan_move:
        require(not grouped and len(bmd.submeshes) == 1 and node.bone_id == 0,
                 'fixed move requires a single direct ID0 packet')
        return rewrite_fixed_move(bmd, document, edit, words, commands, old, high, offsets,
                                  quantization, fan_move=fan_move)
    originals = defaultdict(dict)
    created = []
    walls = defaultdict(list)
    for tri, anchored in zip(edit.triangles, anchors, strict=True):
        orig = tuple(edit.points[i][0] for i in tri.points)
        match = half_match(tri, orig, commands)
        if match is not None:
            j, h = match
            require(h not in originals[j], 'duplicate surviving half')
            check_moved_half(tuple(packed_xyz(words[v]) for v in orig),
                             tuple(edit.points[i][1] for i in tri.points),
                             int.from_bytes(old[j][0], 'little'))
            originals[j][h] = tri
            continue
        require(anchored, 'new triangle does not begin at its native contour anchor')
        xyz = tuple(edit.points[i][1] for i in tri.points)
        word = normal_word(xyz)
        if tri.quad_id is not None:
            walls[tri.quad_id].append((tri, orig, word))
        else:
            require(tri.donor is not None, 'new triangle has no source command')
        created.append((tri, word))

    # Deleting entire commands needs no new corner or normal encoding.
    # Keep every position and stream anchor, the first command (texture
    # flags), and the order and bytes of all surviving commands.
    if (not grouped and len(bmd.submeshes) == 1 and not created
            and 0 in originals and len(originals) < len(commands)
            and all(len(halves) == len(commands[j].indices)-2 for j, halves in originals.items())
            and tuple(edit.points) == tuple(enumerate(map(packed_xyz, words)))
            and node.sect2_off + 12*node.C4 <= min(offsets)):
        kept = tuple(old[j] for j in sorted(originals))
        result = bytearray(raw)
        for col, offset in enumerate(offsets):
            active = b''.join(row[col] for row in old)
            start = PAYLOAD_BASE + offset
            require(len(active) <= bmd.stream_spans[offset] and raw[start:start+len(active)] == active,
                    'single packet command stream crosses its bound')
            retained_bytes = b''.join(row[col] for row in kept)
            result[start:start+len(retained_bytes)] = retained_bytes
        pack_into('<I', result, PAYLOAD_BASE + ENTRY_SIZE + 44, len(kept))
        parsed = BMDFile.from_bytes(document.source_path, result)
        packet = parsed.submeshes[0]
        require(parsed.corner_encoding == bmd.corner_encoding and parsed.position_count_mode == 'direct'
                and packet.position_count == logical and packet.C0 == len(kept)
                and tuple(command_bytes(result, packet, c, j)
                          for j, c in enumerate(parsed.get_commands(packet))) == kept
                and not build_mesh_data(parsed).warnings,
                'single packet deletion reparse changed layout or lost commands')
        return Reconstruction(document, bytes(result), (0,), tuple(quantization))

    # Only commands changed/removed, explicitly identified parents, and both
    # physical sides of each wall base can supply the newly written records.
    affected = {j for j,c in enumerate(commands)
                if len(originals.get(j, {})) != len(c.indices)-2}
    affected.update(tri.donor[0] for tri, _ in created if tri.donor is not None)
    for wall in walls.values():
        bases = {v for _, orig, _ in wall for v in orig if v is not None}
        require(len(wall) == 2 and len(bases) == 2 and len({w for _,_,w in wall}) == 1,
                'quad is not an anchored two-plane-matched extrusion wall')
        normals = [_normal(tuple(edit.points[v][1] for v in tri.points)) for tri,_,_ in wall]
        require(not any(_cross(*normals)), 'new quad does not have one physical plane')
        donors = []
        for j, cmd in enumerate(commands):
            v = cmd.indices
            perimeter = (v[0],v[1],v[3],v[2]) if cmd.is_quad else v
            for a,b in zip(perimeter,perimeter[1:]+perimeter[:1]):
                if {a,b} == bases:
                    donors.append((a,b))
                    affected.add(j)
        require(len(donors) == 2 and donors[0] == donors[1][::-1],
                'extrusion base is not a two-sided physical edge')

    # A value is evidenced for a physical command only if all its lanes agree.
    # Do not reinterpret within-command discontinuities or relax unrelated moves.
    command_fourth = [unique((col[3] for col in c.colors), 'fourth corner byte within a command')
                      for c in commands]
    if len(set(command_fourth))==1:
        fourth = command_fourth[0]
    else:
        require(created, 'nonuniform fourth corner bytes outside the demonstrated creation case')
        fourth = unique((command_fourth[j] for j in affected), 'fourth corner byte among affected commands')

    def triangle_bytes(tri, word):
        indices = tuple(slots[v] for v in tri.points)
        return (pack('<I',word), pack('<8f',*(x for uv in tri.uvs for x in uv),-1,-1),
                pack('<4h',*indices,32767), bytes(x for rgb in tri.rgb for x in (*rgb,fourth)))

    pinned = {}
    additions = []
    # Some submitters exchange color lanes 2/3 on physical quads but
    # not on triangles. Splitting a retained quad must be unambiguous
    # for both associations, without selecting a renderer by filename.
    inherited = {j for j, halves in originals.items() if len(halves) == 1}
    replacements = set()
    for tri, _ in created:
        if tri.donor is not None:
            (replacements if tri.replacement_face else inherited).add(tri.donor[0])
    ambiguous = {j for j in inherited | replacements
                 if commands[j].is_quad and commands[j].colors[2][:3] != commands[j].colors[3][:3]}
    require(not ambiguous.intersection(inherited), 'split quad has conflicting inherited color lanes')
    if ambiguous:
        # All new RGB samples come from loops. Their rim was authored against
        # the physical-order import; that rim is not faithful to a bonus quad.
        from .nominal_resources import excludes_powerup_donor
        require(not ambiguous.intersection(originals) and excludes_powerup_donor(document),
                'whole quad replacement needs a nominal donor outside the power-up bindings')
    for j, halves in originals.items():
        if len(halves) == len(commands[j].indices)-2:
            pinned[j] = old[j]
        else:
            require(set(halves) == {0}, 'standalone source half would change physical anchor')
            tri = halves[0]
            require(tuple(slots[v] for v in tri.points) == commands[j].indices[:3],
                    'standalone source half has rotated anchor')
            additions.append((j, triangle_bytes(tri, int.from_bytes(old[j][0], 'little'))))
    for tri, word in created:
        # Native walls may inherit an adjacent face marker. They do not replace it.
        j = len(commands) if tri.quad_id is not None else tri.donor[0]
        additions.append((j,triangle_bytes(tri,word)))
    additions.sort(key=lambda pair: pair[0])
    count = len(pinned)+len(additions)
    require(count > 0 and all(j < count for j in pinned), 'cannot retain surviving command ordinals')
    remaining = iter(row for _,row in additions)
    records = tuple(pinned[i] if i in pinned else next(remaining) for i in range(count))
    if grouped or len(bmd.submeshes)>1:
        require(old[0][3][3] & 2 == records[0][3][3] & 2,
                'single packet would change the first texture flag')
    s2 = PAYLOAD_BASE + node.sect2_off
    result = bytearray(raw[:s2]+bytes(4*n)) if grouped else bytearray(raw)
    if not grouped and protect_suffix and n > logical:
        # Move only bytes displaced by *used* new logical positions. All
        # subsequent surplus words stay at the old absolute slot addresses.
        result.extend(raw[s2+4*logical:s2+4*n])
    for i, (_, xyz) in zip(slots,edit.points,strict=True):
        x,y,z = xyz
        pack_into('<I',result,PAYLOAD_BASE+node.sect2_off+i*4,
                  high<<30 | (z&1023)<<20 | (y&1023)<<10 | (x&1023))
    entry = PAYLOAD_BASE + ENTRY_SIZE
    pack_into('<II',result,entry+44,count,c4)
    # Index-first images keep this lossless treatment on subsequent growth.
    columns = range(4) if grouped or not protect_suffix else (2,0,1,3)
    for col in columns:
        offset, field = offsets[col], (60,64,104,68)[col]
        active = b''.join(row[col] for row in old)
        start = PAYLOAD_BASE + offset
        span = bmd.stream_spans[offset]
        require(len(active) <= span and raw[start:start+len(active)] == active,
                'single packet command stream crosses its bound')
        pack_into('<I',result,entry+field,len(result)-PAYLOAD_BASE)
        result.extend(b''.join(row[col] for row in records))
        result.extend(raw[start+len(active):start+span])
    if grouped:
        # A final partial position triplet reads the following stream. A
        # change to one of those unaddressed words has no authored point.
        require(result[s2+4*n:s2+12*c4] == raw[s2+4*n:s2+12*c4],
                'single grouped packet would change an unassigned transformed slot')
    pack_into('<I',result,0,len(result)-PAYLOAD_BASE)
    parsed = BMDFile.from_bytes(document.source_path,result)
    require(parsed.corner_encoding == bmd.corner_encoding and parsed.position_count_mode == bmd.position_count_mode
            and parsed.submeshes[0].position_count == n
            and not build_mesh_data(parsed).warnings, 'single packet reparse changed layout or lost geometry')
    return Reconstruction(document,bytes(result),(0,),tuple(quantization))
