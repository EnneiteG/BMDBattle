"""Append-only reconstruction of ordinary converted render packets.

Opaque source bytes stay in place. The scope is the known ordinary packet
path, not an assertion about external scratch consumers or game contacts.
"""
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import math
from pathlib import Path
import struct

from . import prefix_tags
from .normals import normal_word
from .parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE
from .writer import BMDDocument, packed_xyz, _normal, _cross


HALVES = ((0, 1, 2), (2, 1, 3))
STREAMS = (('sect2_off', 0x38), ('idx_off', 0x68), ('data_off', 0x40),
           ('post_off', 0x44), ('sect3_off', 0x3C))
ORDINARY = 0x1000
# The native pose traversal handles these words specially, but its admitted
# render packets use the same converted _RenderNode scratch writes/reads.
# This is a consumer allowlist, not permission to reconstruct these entries.
DIRECT_LOCKED_TYPES = frozenset((0x2000, 0x8000))


class ScratchReadConflict(ValueError):
    """An ordinary inherited reader may see changed scratch slots."""


class MixedWordNeedsBinding(ValueError):
    """An exact source half changed outside its proved pose-invariant plane."""


def require(condition, message):
    if not condition:
        raise ValueError('Topology reconstruction: ' + message)


@dataclass(frozen=True)
class CornerSource:
    packet: int
    command: int
    half: int
    slot: int
    token: tuple


def explicit_corner(owner, target, retained, ref, records):
    """Read the selected lane from the original packet, never from Blender values."""
    require(ref.packet == owner, 'explicit corner source crosses physical BMD packets')
    require(0 <= ref.command < len(records) and 0 <= ref.half < 2
            and ref.slot in HALVES[ref.half], 'invalid physical BMD corner source')
    row = records[ref.command]
    require(len(row) == 4 or (len(row) == 3 and not ref.half),
            'explicit corner source points to an unused physical lane')
    require(len({token for token, _, _ in row}) == len(row),
            'repeated command cannot donate an explicit corner')
    token, sign, extra = row[ref.slot]
    require(token == ref.token and token[0] == target[0] and (not retained or token == target),
            'explicit corner source contradicts physical point provenance')
    return sign, extra


@dataclass(frozen=True)
class Triangle:
    points: tuple     # oriented requested own indices, or inherited (owner, local) tokens
    uvs: tuple        # three actual float32 UV samples, in the same order
    rgb: tuple        # three explicitly quantized RGB samples
    donor: tuple | None = None  # optional (source command, half), not authority
    manual_edges: tuple = ()   # directed polygon-perimeter edges, in old owner tokens
    explicit_corners: tuple = (None, None, None)  # noninterpolated choices, in loop order
    manual: bool = False       # no original face ordinal on the Blender polygon
    copy_sources: tuple = ()   # corroborated own-position tokens, in loop order
    quad_id: int | None = None
    raw_flat: bool = False
    native_edge_half: bool = False  # exact zero-area loop triangle of a stamped subdivided edge
    author_s3: int = 0          # local choice: +1 copy bound word, -1 neutral-grid direction
    replacement_face: bool = False  # unmarked triangle in a proven whole-command replacement
    replacement_commands: tuple = ()  # fully removed, same-packet triangles proved by the rim


@dataclass(frozen=True)
class PacketEdit:
    points: tuple     # (source own index or None, quantized XYZ)
    triangles: tuple
    carry: tuple = () # commands the Blender view did not change or cannot fully represent
    position_edges: tuple = () # (new own index, pair of original own indices)


@dataclass(frozen=True)
class Record:
    indices: tuple
    uv: bytes
    rgba: bytes
    s3: int


@dataclass(frozen=True)
class Packet:
    window: tuple
    records: tuple


def packed_position(xyz, tags=0):
    return tags | sum((v & 1023) << (10*i) for i, v in enumerate(xyz))


def triangle_record(indices, uv, rgba, s3):
    return Record(indices + (32767,), b''.join(uv + uv[-1:]), b''.join(rgba), s3)


def packet_streams(packet):
    return (struct.pack(f'<{len(packet.window)}I', *packet.window),
            b''.join(struct.pack('<4h', *r.indices) for r in packet.records),
            b''.join(r.uv for r in packet.records), b''.join(r.rgba for r in packet.records),
            b''.join(struct.pack('<I', r.s3) for r in packet.records))


def _detached_copy_slots(tri, edit, original, owner, prefix, old_xyz, incidence):
    """Prove a direct half copied to three exclusive new points on the packed grid."""
    if not tri.copy_sources or tri.donor is None:
        return None
    ci, half = tri.donor
    if not (0 <= ci < len(original.records) and half in (0, 1) and ci not in edit.carry):
        return None
    if len(tri.points) != 3 or not all(type(i) is int and 0 <= i < len(edit.points)
                                      and incidence[i] == 1 and edit.points[i][0] is None
                                      for i in tri.points):
        return None
    record = original.records[ci]
    triangle = record.indices[3] == 32767
    lanes = tuple(abs(i) for i in (record.indices[:3] if triangle else record.indices))
    if (half and triangle) or len(set(lanes)) != len(lanes):
        return None
    slots = HALVES[half]
    selected = tuple(lanes[j]-prefix for j in slots)
    if not all(0 <= j < len(old_xyz) for j in selected):
        return None
    tokens = tuple((owner, i) for i in selected)
    xyz = tuple(edit.points[i][1] for i in tri.points)
    if not any(_normal(xyz)):
        return None
    for start in range(3):
        order = tuple((start+k) % 3 for k in range(3))
        if tuple(tokens[k] for k in order) != tri.copy_sources:
            continue
        shifts = {tuple(a-b for a, b in zip(pos, old_xyz[selected[k]]))
                  for pos, k in zip(xyz, order)}
        if len(shifts) == 1 and (0, 0, 0) not in shifts:
            return tuple(slots[k] for k in order)
    return None


def _packet(bmd, node):
    n, d = node.C0, node.C4
    pos = bmd.resource_offset(node.sect2_off, 12*d)
    uv = bmd.resource_offset(node.data_off, 32*n)
    s3 = bmd.resource_offset(node.sect3_off, 4*n)
    commands = bmd.get_commands(node)
    require(not any(cmd.opaque for cmd in commands), 'opaque command blocks the packet dependency proof')
    records = tuple(Record(cmd.raw_indices, bmd.data[uv+32*i:uv+32*(i+1)],
                           b''.join(map(bytes, cmd.colors)),
                           struct.unpack_from('<I', bmd.data, s3+4*i)[0])
                    for i, cmd in enumerate(commands))
    return Packet(struct.unpack_from(f'<{3*d}I', bmd.data, pos), records)


def _same_ray(a, b):
    return not any(_cross(a, b)) and (a == b or sum(x*y for x, y in zip(a, b)) > 0)


def _uniform(values, message):
    values = set(values)
    require(len(values) == 1, message)
    return next(iter(values))


class ManualCornerDonors:
    """Physical edge incidence for one packet (and therefore one material).

    Preserve an old corner only when the edited polygon opposes a source
    incidence and all source occurrences on that edge give the same pair of
    lane values. Neither the third source corner nor a quad's implicit
    triangulation diagonal is a donor for a new point.
    """

    def __init__(self, commands):
        self.edges = {}
        for row in commands:
            perimeter = (0, 1, 3, 2) if len(row) == 4 else (0, 1, 2)
            simple = len({token for token, _, _ in row}) == len(row)
            for i, j in zip(perimeter, perimeter[1:]+perimeter[:1]):
                a, *attr_a = row[i]
                b, *attr_b = row[j]
                if a != b:
                    self.edges.setdefault((a, b), []).append((tuple(attr_a), tuple(attr_b)) if simple else None)

    def for_polygon(self, edges):
        values = {}
        for a, b in edges:
            opposite = self.edges.get((b, a), ())
            if not opposite:
                continue
            same = self.edges.get((a, b), ())
            pair = _uniform([None if row is None else row[::-1] for row in opposite] + list(same),
                            'contradictory manual source edge corner donors')
            require(pair is not None, 'repeated command cannot donate a manual source edge')
            for token, attr in zip((a, b), pair):
                require(values.setdefault(token, attr) == attr,
                        'contradictory manual source edges for the same corner')
        return values


def _mixed_normal(donor, slots, old_bound, bound, *, allow_extrapolation=False,
                  manual_owner=None):
    """A mixed triangle may inherit S3 only with a pose-independent proof.

    Keep the same oriented plane under arbitrary independent producer
    transforms: each new corner must be an affine combination of donor
    corners within the *same* producer. Position coincidence across
    producers is deliberately not evidence.
    """
    require(donor is not None, 'mixed face needs an authored S3 donor')
    source = tuple(old_bound[abs(donor.indices[j])] for j in slots)

    def coordinates(token, xyz):
        coeff = [0, 0, 0]
        own = [(i, p) for i, (t, p) in enumerate(source) if t[0] == token[0]]
        exact = next((i for i, p in own if p == xyz and source[i][0] == token), None)
        if exact is not None:
            coeff[exact] = 1
        else:
            # An inherited lane can resolve to a different last writer when
            # a packet is omitted. Only the reader's own lanes may interpolate.
            require(manual_owner is None or token[0] == manual_owner,
                    'manual mixed face changes an inherited donor lane')
            require(len(own) == 2, 'mixed face changes its normal under independent owner poses')
            (i, a), (j, b) = own
            axis = next((k for k in range(3) if a[k] != b[k]), None)
            require(axis is not None, 'mixed face has a degenerate same-owner donor edge')
            f = Fraction(xyz[axis] - a[axis], b[axis] - a[axis])
            require((0 <= f <= 1 or (allow_extrapolation and any(token == source[k][0] for k, _ in own)))
                    and all(x == u + f*(v-u) for x, u, v in zip(xyz, a, b)),
                    'mixed face leaves its pose-invariant donor edge after quantization')
            coeff[i], coeff[j] = 1-f, f
        return coeff

    def orientation(corners):
        a, b, c = (coordinates(token, xyz) for token, xyz in corners)
        return (b[1]-a[1])*(c[2]-a[2]) - (b[2]-a[2])*(c[1]-a[1])

    if donor.indices[3] != 32767:
        other = HALVES[1] if slots == HALVES[0] else HALVES[0]
        require(orientation(tuple(old_bound[abs(donor.indices[j])] for j in other)) > 0,
                'mixed quad donor halves do not share one proven oriented plane')
    require(orientation(bound) > 0,
            'mixed face reverses or collapses its pose-invariant donor plane')
    return donor.s3


def _mixed_manual_sources(records, old_bound, bound, owner):
    """Return proofs from this physical packet, not from neighboring materials.

    The inherited slots must be identical; only the packet's own positions
    can be affine combinations. Preserve the entire authored word (including
    non-geometric bits), with no averaging or geometric regeneration.
    """
    owners = {token[0] for token, _ in bound}
    proofs = []
    for row in records:
        slots = tuple(i for i, v in enumerate(row.indices) if v != 32767)
        refs = tuple(old_bound[abs(row.indices[i])][0] for i in slots)
        if len(set(refs)) != len(slots):
            continue
        for half in HALVES[:len(slots)-2]:
            if {refs[i][0] for i in half} != owners:
                continue
            try:
                _mixed_normal(row, half, old_bound, bound, manual_owner=owner)
            except ValueError:
                continue
            proofs.append((row, half))
    require(proofs, 'manual mixed face lacks a pose-invariant oriented S3 donor')
    _uniform((row.s3 for row, _ in proofs), 'contradictory manual mixed S3 donors')
    return proofs


def _mixed_corner_values(donor, slots, old_bound, token, *, exact_only=False):
    entries = [(old_bound[abs(donor.indices[j])][0], (donor.indices[j] < 0, donor.rgba[4*j+3]))
               for j in slots]
    matching = [attr for t, attr in entries if t == token]
    return matching if matching or exact_only else [attr for t, attr in entries if t[0] == token[0]]


def zero_s3_repeated_triangle(node, indices, s3, *, bound=False):
    """Recognize a hidden triangle whose equal signed lanes stay equal in every pose."""
    return (node.bone_id != 0 and (node.node_type_bone & ~0xfff) == ORDINARY
            and (bound or (node.shared_verts == 0 and min(indices[:3]) >= 0))
            and len(indices) == 4 and indices[3] == 32767
            and len(set(indices[:3])) < 3 and s3 == 0)


def _encode_edit(node, original, edit, owner, prefix_bound=(), pivots=None, *, locked_move=False, suffix=False, extrusion_required=False):
    source_count = node.C4
    prefix = node.shared_verts
    old_xyz = tuple(map(packed_xyz, original.window[:source_count]))
    sources = tuple(old for old, _ in edit.points)
    require(len(set(edit.carry)) == len(edit.carry)
            and all(type(ci) is int and 0 <= ci < len(original.records) for ci in edit.carry),
            'invalid carried command provenance')
    positions = {source: xyz for source, xyz in edit.points if source is not None}
    moving_carried = frozenset(
        ci for ci in edit.carry if any(abs(i) >= prefix and
                positions.get(abs(i)-prefix) != old_xyz[abs(i)-prefix]
                for i in original.records[ci].indices if i != 32767))
    allowed_carried_moves = frozenset()
    if moving_carried and sources == tuple(range(source_count)) and all(
            zero_s3_repeated_triangle(node, original.records[ci].indices, original.records[ci].s3)
            for ci in moving_carried):
        allowed_carried_moves = moving_carried
    if locked_move or allowed_carried_moves:
        require(sources == tuple(range(source_count)) and all(type(p) is int for p in sources),
                'mixed packet types require fixed position identities and scratch footprint')
    retained = [p for p in sources if p is not None]
    require(len(set(retained)) == len(retained)
            and all(type(p) is int and 0 <= p < source_count for p in retained),
            'invalid or duplicated position provenance')
    if not edit.triangles:
        if edit.carry:
            require(edit.points or prefix, 'carried commands need an existing position pool')
        else:
            require(not locked_move, 'mixed packet types require unchanged index, UV and color records')
            require(not edit.points, 'a packet with no faces cannot retain own points')
            return Packet((), ())
    count = len(edit.points)
    require(prefix + 3*count <= 3072, 'position writes exceed the known scratch window')
    xyzs = tuple(xyz for _, xyz in edit.points)
    require(all(len(xyz) == 3 and all(type(v) is int and -512 <= v <= 511 for v in xyz) for xyz in xyzs),
            'position outside signed10')
    copies, copy_tags = {}, {}
    if any(tri.copy_sources for tri in edit.triangles):
        incidence = Counter(p for tri in edit.triangles for p in tri.points if type(p) is int)
        for i, tri in enumerate(edit.triangles):
            slots = _detached_copy_slots(tri, edit, original, owner, prefix, old_xyz, incidence)
            if slots is not None:
                donor = original.records[tri.donor[0]]
                copies[i] = slots
                for point, slot in zip(tri.points, slots):
                    copy_tags[point] = original.window[abs(donor.indices[slot])-prefix] & 0xC0000000
    proved_edges = dict(edit.position_edges)
    require(len(proved_edges) == len(edit.position_edges)
            and all(0 <= i < count and sources[i] is None and len(edge) == 2
                    and edge[0] != edge[1] and all(0 <= p < source_count for p in edge)
                    for i, edge in proved_edges.items()),
            'invalid proven position ancestry')
    words = []
    for index, (old, xyz) in enumerate(edit.points):
        # The upper bits are not geometry. Never assign a guessed tag.
        if old is None and suffix:
            tags = 0
        elif index in copy_tags:
            tags = copy_tags[index]
        elif index in proved_edges:
            tags = _uniform((original.window[p] & 0xC0000000 for p in proved_edges[index]),
                            'proven split endpoints have different packed high bits')
        elif old is None:
            nearby = {sources[p] for tri in edit.triangles if index in tri.points
                      for p in tri.points if type(p) is int and 0 <= p < count and sources[p] is not None}
            tags = _uniform((original.window[p] & 0xC0000000 for p in (nearby or range(source_count))),
                            'new position has no unique packed high-bit donor')
        else:
            tags = original.window[old] & 0xC0000000
        words.append(packed_position(xyz, tags))
    # Keep the old surplus word for each overlapping slot. Only newly
    # demanded scratch lanes use an explicit cyclic same-producer source donor.
    for j in range(count, 3*count):
        words.append(original.window[j % len(original.window)])

    old_bound = prefix_bound + tuple(((owner, i), xyz) for i, xyz in enumerate(old_xyz))
    prefix_slots = {token: i for i, (token, _) in enumerate(prefix_bound)}
    local_bound = tuple(((owner, old if old is not None else source_count+i), xyz)
                        for i, (old, xyz) in enumerate(edit.points))
    old_reads = _reads(original)
    from .folded_quad import folded
    def fold_source(ci, half):
        r = original.records[ci]
        if r.indices[3] == 32767 or any(v < prefix for v in r.indices):
            return None
        ids = tuple(v-prefix for v in r.indices)
        return ids, tuple(old_xyz[i] for i in ids), tuple(r.rgba[3::4]), r.s3
    folds = {} if locked_move or allowed_carried_moves else folded(edit, fold_source)
    authored, generated = {}, []
    edge_donors = None
    corner_rows = None
    used_source_commands = set(edit.carry) | {
        tri.donor[0] for tri in edit.triangles if tri.donor is not None}
    for ordinal, tri in enumerate(edit.triangles):
        if ordinal in folds:
            if folds[ordinal] is not None:
                lanes, samples, word = folds[ordinal]
                uv, rgba = zip(*samples)
                generated.append(Record(tuple(prefix+i for i in lanes), b''.join(uv), b''.join(rgba), word))
            continue
        points = tri.points
        require(len(points) == len(set(points)) == 3
                and all((0 <= i < count if type(i) is int else i in prefix_slots) for i in points),
                'repeated or unavailable face point')
        require(len(tri.uvs) == len(tri.rgb) == 3 and
                all(len(uv) == 2 and all(map(math.isfinite, uv)) for uv in tri.uvs) and
                all(len(rgb) == 3 and all(type(v) is int and 0 <= v <= 255 for v in rgb)
                    for rgb in tri.rgb), 'invalid corner attributes')
        indices = tuple(prefix+i if type(i) is int else prefix_slots[i] for i in points)
        require(all(i >= prefix or i in old_reads for i in indices),
                'mixed face introduces a new scratch producer prerequisite')
        bound = tuple(local_bound[i] if type(i) is int else prefix_bound[prefix_slots[i]] for i in points)
        tokens = tuple(t for t, _ in bound)
        mixed = any(i < prefix for i in indices)
        explicit = {}
        require(len(tri.explicit_corners) == 3, 'invalid explicit corner assignment count')
        for k, ref in enumerate(tri.explicit_corners):
            if ref is None:
                continue
            if corner_rows is None:
                corner_rows = tuple(tuple((old_bound[abs(v)][0], v < 0, c.rgba[4*j+3])
                                          for j, v in enumerate(c.indices) if v != 32767)
                                    for c in original.records)
            explicit[k] = explicit_corner(owner, tokens[k], indices[k] < prefix
                                          or sources[indices[k]-prefix] is not None,
                                          ref, corner_rows)
        uv = tuple(struct.pack('<2f', *v) for v in tri.uvs)
        rgb = tuple(bytes(v) for v in tri.rgb)
        donor = slots = current_slots = None
        if tri.donor is not None:
            ci, half = tri.donor
            require(0 <= ci < len(original.records) and 0 <= half < 2,
                    'invalid face provenance')
            require(ci not in edit.carry, 'carried command cannot also be rewritten')
            donor = original.records[ci]
            require(half == 0 or donor.indices[3] != 32767, 'invalid face half provenance')
            slots = HALVES[half]
            old = tuple(old_bound[abs(donor.indices[j])][0] for j in slots)
            for rotation in range(3):
                order = tuple((rotation+j) % 3 for j in range(3))
                if tokens == tuple(old[j] for j in order):
                    current_slots = tuple(slots[j] for j in order)
                    break

        geom = tuple(xyz for _, xyz in bound)
        new_normal = None if mixed else _normal(geom)
        if current_slots is not None:
            require(not explicit, 'explicit corner source cannot replace an original face corner')
            previous = tuple(old_bound[abs(donor.indices[j])][1] for j in current_slots)
            if mixed:
                if geom != previous:
                    try:
                        _mixed_normal(donor, slots, old_bound, bound, allow_extrapolation=True)
                    except ValueError as error:
                        raise MixedWordNeedsBinding(str(error)) from error
                same = True
            else:
                same = _same_ray(_normal(previous), new_normal)
            remap = tuple(-i if donor.indices[j] < 0 else i for i, j in zip(indices, current_slots))
            require(all(a != 0 or donor.indices[j] >= 0 for a, j in zip(remap, current_slots)),
                    'signed index would become negative zero')
            rgba = tuple(rgb[k] + donor.rgba[4*j+3:4*j+4] for k, j in enumerate(current_slots))
            row = (dict(zip(current_slots, zip(remap, uv, rgba))), same, geom, mixed)
            require((ci, half) not in authored, 'duplicated surviving face provenance')
            authored[ci, half] = row
        else:
            candidates = (donor,) if donor is not None else original.records
            if tri.replacement_commands:
                replaced = tri.replacement_commands
                require(donor is None and not mixed and not explicit and len(set(replaced)) > 1
                        and not used_source_commands.intersection(replaced)
                        and all(type(ci) is int and 0 <= ci < len(original.records) for ci in replaced),
                        'replacement patch must use only fully removed own commands')
                candidates = tuple(original.records[ci] for ci in replaced)
                require(all(c.indices[3] == 32767 and all(i >= prefix for i in c.indices[:3])
                            for c in candidates), 'replacement patch requires unsigned own triangles')
            if mixed:
                manual = donor is None and tri.manual
                if manual:
                    proofs = _mixed_manual_sources(original.records, old_bound, bound, owner)
                    s3 = proofs[0][0].s3
                    if tri.manual_edges:
                        if edge_donors is None:
                            edge_donors = ManualCornerDonors(
                                tuple((old_bound[abs(v)][0], v < 0, c.rgba[4*j+3])
                                      for j, v in enumerate(c.indices) if v != 32767)
                                for c in original.records)
                        local = edge_donors.for_polygon(tri.manual_edges)
                    else:
                        local = {}
                else:
                    s3 = _mixed_normal(donor, slots, old_bound, bound)
                    proofs = ((donor, tuple(j for j, v in enumerate(donor.indices) if v != 32767)),)
                if pivots is not None:
                    rest = tuple(tuple(a+b for a, b in zip(xyz, pivots[token[0]]))
                                 for token, xyz in bound)
                    require(any(_normal(rest)), 'new mixed face collapses after position quantization at rest')
                rgba = []
                signed = []
                for k, (token, index, color) in enumerate(zip(tokens, indices, rgb)):
                    if manual:
                        # Inference of *S3* does not infer new opaque lane
                        # values. Only exact source corners can be copied here.
                        attr = explicit.get(k, local.get(token))
                        require(k not in explicit or token not in local or local[token] == attr,
                                'explicit corner source contradicts an opposing source edge')
                        exact = [value for row, half in proofs
                                 for value in _mixed_corner_values(row, half, old_bound, token, exact_only=True)]
                        if exact:
                            inferred = _uniform(exact, 'contradictory manual mixed corner donors')
                            require(attr is None or attr == inferred,
                                    'manual corner choice contradicts the proven mixed corner')
                            attr = inferred
                        if attr is None:
                            require(not any(v < 0 for row in original.records for v in row.indices),
                                    'new face has ambiguous signed index semantics')
                            attr = False, _uniform((v for row in original.records for v in row.rgba[3::4]),
                                                   'new corner has no unique source fourth byte')
                        negative, extra = attr
                    else:
                        matching = _mixed_corner_values(*proofs[0], old_bound, token)
                        if k in explicit:
                            negative, extra = explicit[k]
                            require(len(set(matching)) != 1 or (negative, extra) == matching[0],
                                    'explicit corner source contradicts the proven mixed corner')
                        else:
                            negative, extra = _uniform(matching, 'new mixed corner has ambiguous sign or fourth byte')
                    require(not negative or index != 0, 'signed index would become negative zero')
                    signed.append(-index if negative else index)
                    rgba.append(color + bytes((extra,)))
                indices = tuple(signed)
            else:
                local = {}
                if donor is None and tri.manual_edges and not tri.replacement_commands:
                    if edge_donors is None:
                        edge_donors = ManualCornerDonors(
                            tuple((old_bound[abs(v)][0], v < 0, c.rgba[4*j+3])
                                  for j, v in enumerate(c.indices) if v != 32767)
                            for c in original.records)
                    local = edge_donors.for_polygon(tri.manual_edges)
                fallback = None
                if ordinal in copies:
                    local = {t: (donor.indices[j] < 0, donor.rgba[4*j+3])
                             for t, j in zip(tokens, copies[ordinal])}
                    require(all(t not in local or local[t] == explicit[k]
                                for k, t in enumerate(tokens) if k in explicit),
                            'explicit corner source contradicts the proven detached copy')
                require(all(t not in local or local[t] == explicit[k]
                            for k, t in enumerate(tokens) if k in explicit),
                        'explicit corner source contradicts an opposing source edge')
                if any(t not in local and k not in explicit for k, t in enumerate(tokens)):
                    require(not any(i < 0 for c in candidates for i in c.indices),
                            'new face has ambiguous signed index semantics')
                    fallback = False, _uniform((v for c in candidates for v in c.rgba[3::4]),
                                               'new corner has no unique source fourth byte')
                attrs = tuple(explicit.get(k, local.get(t, fallback)) for k, t in enumerate(tokens))
                require(all(not negative or i != 0 for i, (negative, _) in zip(indices, attrs)),
                        'signed index would become negative zero')
                indices = tuple(-i if negative else i for i, (negative, _) in zip(indices, attrs))
                bits = _uniform((c.s3 & 0xC0000000 for c in candidates),
                                  'new face has no unique normal high bits')
                require(any(new_normal), 'new face collapses after position quantization')
                s3 = normal_word(geom) | bits
                rgba = [color + bytes((extra,)) for color, (_, extra) in zip(rgb, attrs)]
            generated.append(triangle_record(indices, uv, rgba, s3))

    if locked_move or allowed_carried_moves:
        require(not generated, 'mixed packet types require unchanged index, UV and color records')
        used = {i for tri in edit.triangles for i in tri.points if type(i) is int}
        require(all(i in used or old_xyz[i] == xyzs[i] for i in range(count)),
                'new or edited loose point has no representable face')
        return Packet(tuple(words), _locked_move_records(original, edit, authored, old_bound,
                                                          prefix_bound + local_bound, allowed_carried_moves))

    def split(row, donor, half):
        values, same, geom, mixed = row
        # Reorder to the corresponding authored half, not Blender's arbitrary
            # cyclic loop start. A quad's word need not describe either half.
        indices, uv, rgba = zip(*(values[j] for j in HALVES[half]))
        keep_s3 = same and donor.indices[3] == 32767
        if mixed and not keep_s3:
            # The authored row's loop start may be cyclically rotated.
            bound = tuple((prefix_bound + local_bound)[abs(i)] for i in indices)
            s3 = _mixed_normal(donor, HALVES[half], old_bound, bound, allow_extrapolation=True)
            return Record(indices + (32767,), b''.join(uv) + uv[-1], b''.join(rgba), s3)
        require(keep_s3 or any(_normal(geom)), 'changed face collapses after position quantization')
        return Record(indices + (32767,), b''.join(uv) +
                      (donor.uv[24:32] if donor.indices[3] == 32767 else uv[-1]),
                      b''.join(rgba), donor.s3 if keep_s3 else
                      normal_word(geom) | (donor.s3 & 0xC0000000))

    records = []
    old_to_new = {source: i for i, source in enumerate(sources) if source is not None}
    used = {i for tri in edit.triangles for i in tri.points if type(i) is int}
    for ci, donor in enumerate(original.records):
        if ci in edit.carry:
            lanes = list(donor.indices)
            for j, signed in enumerate(lanes):
                slot = abs(signed)
                if slot < prefix or signed == 32767:
                    continue
                pos = slot-prefix
                require(pos in old_to_new and old_xyz[pos] == xyzs[old_to_new[pos]],
                        'a carried command uses a removed or moved position')
                i = old_to_new[pos]
                used.add(i)
                require(signed >= 0 or prefix+i != 0, 'signed index would become negative zero')
                lanes[j] = -(prefix+i) if signed < 0 else prefix+i
            records.append(Record(tuple(lanes), donor.uv, donor.rgba, donor.s3))
            continue
        first, second = (authored.get((ci, ti)) for ti in (0, 1))
        if (first and second and first[1] and second[1]
                and all(first[0][j] == second[0][j] for j in (1, 2))):
            values = first[0] | second[0]
            indices, uv, rgba = zip(*(values[j] for j in range(4)))
            records.append(Record(indices, b''.join(uv), b''.join(rgba), donor.s3))
        else:
            records.extend(split(row, donor, half) for half, row in enumerate((first, second)) if row)
    require(not extrusion_required or len(generated)==7, 'mixed growth lacks seven extrusion triangles')
    if len(generated) == 7:
        from .extrusion_order import ordered_extrusion
        retained_commands = set(edit.carry) | {ci for ci, half in authored}
        removed = set(range(len(original.records))) - retained_commands
        unordered = generated
        generated = ordered_extrusion(original.records, records, generated, removed, old_xyz, edit.points, prefix)
        require(not extrusion_required or generated is not unordered,
                'mixed growth lacks an oriented translated cap and three complete flanks')
    records.extend(generated)
    require((records[0].rgba[3] & 2) == (original.records[0].rgba[3] & 2),
            'first color would change the texture-load bit')
    for i, (source, xyz) in enumerate(edit.points):
        require(i in used or (source is not None and old_xyz[source] == xyz),
                'new or edited loose point has no representable face')
    return Packet(tuple(words), tuple(records))


def _reads(packet):
    return {abs(i) for r in packet.records
            for i in r.indices[:3 if r.indices[3] == 32767 else 4]}


def _locked_move_records(original, edit, authored, old_bound, new_bound, allowed_carried_moves=()):
    """Fixed draw packets; only the moved ordinary packet can split a strip.

    Match each requested oriented half against the exact original corner lanes
    before interpreting geometry. No insert/delete/reorder or attribute changes.
    The halves of a split replace their quad in place in physical strip order.
    """
    records = []
    for ci, donor in enumerate(original.records):
        quad = donor.indices[3] != 32767
        indices = donor.indices if quad else donor.indices[:3]
        before, after = (tuple(bounds[abs(i)] for i in indices) for bounds in (old_bound, new_bound))
        if ci in edit.carry:
            require(before == after or ci in allowed_carried_moves,
                    'a carried command uses a removed or moved position')
            records.append(donor)
            continue
        halves = HALVES if quad else HALVES[:1]
        planes = []
        for half, lanes in enumerate(halves):
            row = authored.get((ci, half))
            require(row is not None and all(row[0][j] == (
                donor.indices[j], donor.uv[8*j:8*(j+1)], donor.rgba[4*j:4*(j+1)]) for j in lanes),
                'mixed packet types require unchanged index, UV and color records within each half')
            _, same, _, mixed = row
            vertices = tuple(after[j][1] for j in lanes)
            normal = None if mixed else _normal(vertices)
            if not same:
                old_normal = _normal(tuple(before[j][1] for j in lanes))
                require(sum(a*b for a, b in zip(old_normal, normal)) > 0,
                        'direct move collapses or reverses the authored half after quantization')
            planes.append((same, vertices, normal))
        if all(same for same, _, _ in planes):
            records.append(donor)
        elif not quad or (all(n is not None for _, _, n in planes)
                          and any(planes[0][2]) and _same_ray(planes[0][2], planes[1][2])):
            word = normal_word(planes[0][1]) | (donor.s3 & 0xC0000000)
            records.append(Record(donor.indices, donor.uv, donor.rgba, word))
        else:
            require(all(n is not None and any(n) for _, _, n in planes),
                    'direct move cannot split a mixed-owner or collapsed quad')
            for lanes, (_, vertices, _) in zip(halves, planes):
                uv = [donor.uv[8*j:8*(j+1)] for j in lanes]
                records.append(Record(tuple(indices[j] for j in lanes) + (32767,),
                                      b''.join(uv) + uv[-1],
                                      b''.join(donor.rgba[4*j:4*(j+1)] for j in lanes),
                                      normal_word(vertices) | (donor.s3 & 0xC0000000)))
    # A split only duplicates corners and cannot introduce another scratch
    # source, but it may expose a different first fourth byte if order changes.
    require(records[0].rgba[3] == original.records[0].rgba[3],
            'direct move changes the first color loader byte')
    return tuple(records)


def _empty_anchors(bmd, node, pools):
    groups = set()
    for index, donor in enumerate(bmd.submeshes):
        if (index in pools or donor.node_type_bone & ~0xFFF != node.node_type_bone & ~0xFFF
                or donor.C0 or donor.C4 or donor.shared_verts or donor.texture):
            continue
        entry = PAYLOAD_BASE + ENTRY_SIZE*(index+1)
        if any(bmd.data[entry+0x48:entry+0x68]):
            continue
        anchors = tuple(getattr(donor, role) for role, _ in STREAMS)
        if any(all(getattr(bmd.submeshes[j], role) == offset
                   for (role, _), offset in zip(STREAMS, anchors))
               for j in pools):
            groups.add(anchors)
    return _uniform(groups, 'empty packet has no unique structural donor with valid anchors')


@dataclass(frozen=True)
class Reconstruction:
    document: object
    payload: bytes
    packets: tuple
    quantization: tuple = ()
    texture_atlas: tuple | None = None

    def serialize(self):
        return self.payload

    def report(self):
        source = self.document.source_bytes
        return dict(scope='Experimental ordinary converted/direct reconstruction; no game qualification.',
                    size=len(self.payload), byte_identical=self.payload == source,
                    changed_bytes=len(self.payload)-len(source)+sum(a != b for a, b in zip(source, self.payload)),
                    source_sha256=self.document.source_sha256, output_sha256=sha256(self.payload).hexdigest(),
                    reconstructed_packets=self.packets)

    def write_new(self, destination):
        require(self.document.source_path.read_bytes() == self.document.source_bytes, 'source changed before writing')
        with Path(destination).open('xb') as handle:
            handle.write(self.payload)
        return self.report()


def check_native_quads(edit):
    """Refuse a reversed quantized split or a flat alternative in a new rigid quad."""
    quads = {}
    for t in edit.triangles:
        if t.quad_id is not None:
            quads.setdefault(t.quad_id, []).append(t.points)
    for rows in quads.values():
        require(len(rows) == 2, 'incomplete native quad in mixed growth')
        u, v = rows
        common = set(u) & set(v)
        require(len(common) == 2 and all(type(i) is int for i in (*u, *v)),
                'mixed growth needs a rigid quad with a unique diagonal')
        k = next(i for i, point in enumerate(u) if point not in common)
        c, a, b = u[k:] + u[:k]
        d, = set(v) - common
        require(any(v[i:] + v[:i] == (b, a, d) for i in range(3)),
                'native quad triangles have incompatible orientations')
        def dot(first, second):
            x, y = (_normal(tuple(edit.points[i][1] for i in face)) for face in (first, second))
            return sum(p*q for p, q in zip(x, y))
        require(dot(u,v) > 0 and dot((c,a,d),(c,d,b)) != 0,
                'native quad has a reversed split or indeterminate alternative after quantization')




def allocate_growth(node, edit):
    """Place retained identities first; new points fill holes before extending the pool."""
    from dataclasses import replace
    if len(edit.points) <= node.C4:
        return None
    target = [None] * len(edit.points)
    additions = []
    for i, (source, _) in enumerate(edit.points):
        if source is None:
            additions.append(i)
        else:
            require(type(source) is int and 0 <= source < node.C4 and target[source] is None,
                    'invalid source identity for stable allocation')
            target[source] = i
    holes = [slot for slot, old in enumerate(target) if old is None]
    for slot, i in zip(holes, additions, strict=True):
        target[slot] = i
    remap = {i: slot for slot, i in enumerate(target)}
    return replace(edit, points=tuple(edit.points[i] for i in target),
                   position_edges=tuple((remap[i], edge) for i, edge in edit.position_edges),
                   triangles=tuple(
        replace(t, points=tuple(remap[p] if type(p) is int else p for p in t.points))
         for t in edit.triangles))


def rigid_replacement_growth(node, packet, edit):
    """Only proven whole-command patches may add private positions here.

    The mesh layer proves the oriented rim and common material. Here check
    the encoding assumptions and keep every command outside that patch in
    its original form. The downstream scratch check still decides whether
    the enlarged writes may coexist with the other packets.
    """
    generated = [tri for tri in edit.triangles if tri.donor is None]
    if not generated or not all(tri.replacement_commands for tri in generated):
        return False
    replaced = {ci for tri in generated for ci in tri.replacement_commands}
    if not replaced <= set(range(len(packet.records))):
        return False
    for ci in replaced:
        indices = packet.records[ci].indices
        if indices[3] != 32767 or any(slot < node.shared_verts for slot in indices[:3]):
            return False

    old_xyz = tuple(map(packed_xyz, packet.window[:node.C4]))
    surviving = {old: xyz for old, xyz in edit.points if old is not None}
    if any(old_xyz[old] != xyz for old, xyz in surviving.items()):
        return False
    authored = Counter(tri.donor for tri in edit.triangles if tri.donor is not None)
    if replaced.intersection(edit.carry):
        return False
    return authored == Counter((ci, half)
                               for ci, record in enumerate(packet.records)
                               if ci not in replaced and ci not in edit.carry
                               for half in range(1 if record.indices[3] == 32767 else 2))




def reconstruct(bmd, document, edits, quantization=(), *, extended_growth=False):
    """Apply explicit mesh records; all checks and reparse happen in memory."""
    require(bmd.data == document.source_bytes, 'source changed during preparation')
    require((bmd.corner_encoding, bmd.position_count_mode) == ('i16_uv32', 'direct'),
            'converted/direct layout required')
    pools = dict(bmd.iter_position_pools())
    pivots = {i: tuple(round(x*511) for x in bmd.get_bone_offset(i)) for i in pools}
    require(edits and edits.keys() <= pools.keys(), 'unknown geometry packet')
    require(not edits.keys() & document.uv_index_alias_nodes(), 'aliased BMD UV/index packet cannot be rebuilt')
    table_end = PAYLOAD_BASE + ENTRY_SIZE*(len(bmd.submeshes)+1)
    locked = {i for i in pools if bmd.submeshes[i].node_type_bone & ~0xFFF != ORDINARY}
    require(not edits.keys() & locked, 'nonordinary packet is protected')
    certificates = {}
    packets, updated, differences = {}, {}, set()
    for index, node in enumerate(bmd.submeshes):
        require(all(table_end <= PAYLOAD_BASE+getattr(node, k) <= bmd.filesize and
                    getattr(node, k) % 4 == 0 for k, _ in STREAMS), 'unproven stream offset or alignment')
        if locked and node.texture:
            # The loader can inspect the first color flag even without C0.
            require(PAYLOAD_BASE+node.post_off+4 <= bmd.filesize,
                    'unproven texture-loader color flag in mixed packet types')
        if index not in pools:
            require(node.C0 == node.C4 == node.shared_verts == 0, 'ambiguous empty packet counts')
            continue
        require(index not in locked or node.node_type_bone & ~0xFFF in DIRECT_LOCKED_TYPES,
                'unproven nonordinary scratch consumer')
        require(node.shared_verts + 3*node.C4 <= 3072, 'source exceeds the known scratch window')
        packet = packets[index] = _packet(bmd, node)
        require(all(slot < len(pools[index]) for slot in _reads(packet)), 'out-of-pool command')
        if index not in edits:
            continue
        require(node.bone_id != 0, 'ID0 collision packet is protected')
        require(node.C4 > 0 or not edits[index].points,
                'prefix-only packet cannot create an own-position interval')
        for ci, r in enumerate(packet.records):
            size = 3 if r.indices[3] == 32767 else 4
            slots = {abs(i) for i in r.indices[:size]}
            require(len(slots) == size or ci in edits[index].carry,
                    'repeated source command cannot be rewritten')
        try:
            prefix_bound = tuple((key, packed_xyz(struct.unpack_from('<I', bmd.data,
                bmd.resource_offset(bmd.submeshes[key[0]].sect2_off, 4*(key[1]+1))+4*key[1])[0]))
                for key, _ in pools[index][:node.shared_verts])
            allocation = None
            if locked and len(edits)==1 and node.C4 and node.C0:
                allocation = allocate_growth(node, edits[index])
            if allocation is not None:
                new = {i for i,(old,_) in enumerate(allocation.points) if old is None}
                growth = len(allocation.points) - node.C4
                rigid_patch = extended_growth and rigid_replacement_growth(node, packet, allocation)
                require(rigid_patch or (len(new)==3 and growth in (2,3)), 'unproven mixed growth gesture')
                if not rigid_patch and growth == 2:
                    require(prefix_tags.subdivision(bmd,index,allocation,new),
                             'mixed growth lacks an authored subdivided triangle')
                check_native_quads(allocation)
                edits = {index: allocation}
            certificates[index] = prefix_tags.certificate(bmd,index,edits)
            if extended_growth and certificates[index] is None:
                certificates[index] = prefix_tags.local_growth_certificate(bmd, index, edits)
            after = updated[index] = _encode_edit(node, packet, edits[index], index, prefix_bound,
                                                  pivots, locked_move=bool(locked) and allocation is None, suffix=certificates[index] is not None,
                                                  extrusion_required=allocation is not None and not rigid_patch and growth==3)
        except ValueError as error:
            kind = MixedWordNeedsBinding if isinstance(error, MixedWordNeedsBinding) else ValueError
            raise kind(f'Topology reconstruction: node {index} ({node.name}): '
                             f'{str(error).removeprefix("Topology reconstruction: ")}') from error
        differences.update(node.shared_verts+j for j in range(max(len(packet.window), len(after.window)))
                           if packet.window[j:j+1] != after.window[j:j+1])
        require(index != 0 or packet.window == after.window, 'first S2 pointer anchors the node table')

    # Arbitrary ordering, omission (hidden or pose-filtered) and repetition of
    # the declared packets: a changed slot may reach any packet, but never one
    # of its reads before its own writes. Include locked packets' raw commands
    # even if not represented in Blender; their own writes are unchanged.
    for index, original in packets.items():
        node = bmd.submeshes[index]
        start = node.shared_verts
        after = updated.get(index, original)
        if any(slot in differences and not start <= slot < start+len(after.window)
               for slot in _reads(after)):
            require(index not in locked, 'nonordinary packet reads changed scratch slots')
            raise ScratchReadConflict('Topology reconstruction: another packet reads changed scratch slots')

    result = bytearray(bmd.data)
    for index, packet in updated.items():
        node = bmd.submeshes[index]
        entry = PAYLOAD_BASE + ENTRY_SIZE*(index+1)
        if not packet.records:
            anchors = _empty_anchors(bmd, node, pools)
            struct.pack_into('<3I', result, entry+0x2C, 0, 0, 0)
            result[entry+0x48:entry+0x68] = bytes(32)
            for (_, field), offset in zip(STREAMS, anchors):
                struct.pack_into('<I', result, entry+field, offset)
            continue
        struct.pack_into('<2I', result, entry+0x2C, len(packet.records), len(packet.window)//3)
        segments = packet_streams(packet)
        old = packets[index]
        packers = (None, lambda r: struct.pack('<4h', *r.indices), lambda r: r.uv,
                   lambda r: r.rgba, lambda r: struct.pack('<I', r.s3))
        for i, ((role, field), stream) in enumerate(zip(STREAMS, segments)):
            if role == 'sect2_off' and packet.window == old.window:
                continue
            if role != 'sect2_off' and packet.records == old.records:
                continue
            if locked and i and stream == b''.join(map(packers[i], old.records)):
                continue  # Preserve the original pointer for byte-identical streams.
            # Do not modify old sections even when the new records would fit.
            # Other consumers can address those original words through aliases.
            result.extend(b'\0'*(-len(result) % 4))
            offset = len(result)-PAYLOAD_BASE
            require(offset+len(stream) <= 0x7fffffff, 'appended stream exceeds signed offset range')
            struct.pack_into('<I', result, entry+field, offset)
            result.extend(stream)
    if locked and len(result) > bmd.filesize:
        # An unchanged one-past-end anchor must not start referring to bytes
        # introduced by the edit, even in a packet with no decoded commands.
        require(not any(PAYLOAD_BASE + getattr(node, role) == bmd.filesize
                        for node in bmd.submeshes for role, _ in STREAMS),
                'append would activate a dormant end-of-file stream anchor')
    struct.pack_into('<I', result, 0, len(result)-PAYLOAD_BASE)

    rebuilt = BMDFile.from_bytes(bmd.filepath, result)
    require((rebuilt.corner_encoding, rebuilt.position_count_mode, rebuilt.parent_by_index)
            == ('i16_uv32', 'direct', bmd.parent_by_index), 'rebuilt layout or hierarchy differs')
    BMDDocument(rebuilt)  # Reopening as a fresh source must support the physical partition.
    readback = dict(rebuilt.iter_position_pools())
    removed = {index for index, packet in updated.items() if not packet.records}
    require(readback.keys() == pools.keys()-removed, 'rebuilt packet list differs')
    for index, pool in readback.items():
        node = rebuilt.submeshes[index]
        require(_packet(rebuilt, node) == updated.get(index, packets[index]), 'rebuilt packet fields differ')
        old_prefix = pools[index][:node.shared_verts]
        # A shared logical prefix is also provenance. Reject changing it
        # even if a later command happens not to read the changed identity.
        require(pool[:node.shared_verts] == old_prefix, 'shared position prefix changed')
        for (owner, local), _ in pool[:node.shared_verts]:
            require(owner not in edits or (local < len(edits[owner].points)
                    and edits[owner].points[local][0] == local),
                    'shared prefix owner provenance would change')
    for index, traced in certificates.items():
        if traced is not None:
            prefix_tags.verify(bmd, rebuilt, index, edits[index], traced)
    return Reconstruction(document, bytes(result), tuple(sorted(updated)), tuple(quantization))
