"""Sonde locale : reconnaissance conservatrice de gestes natifs."""
from collections import defaultdict

from mathutils import Vector


def quad_fan(parent, rows, center, boundary, anchors, expected, rotation):
    """Identify the unique pair of source triangles behind a dissolved diagonal."""
    if len(boundary) != 4 or len(anchors) != 4:
        return None
    first = expected.faces[parent]
    if not set(first) <= anchors.keys():
        return None
    matches = []
    for i, second in enumerate(expected.faces):
        if i == parent or set(first) | set(second) != anchors.keys():
            continue
        if expected.face_sources[parent][0] != expected.face_sources[i][0]:
            continue
        if expected.face_material_indices[parent] != expected.face_material_indices[i]:
            continue
        edges = {(face[k-1], v) for face in (first, second) for k, v in enumerate(face)}
        if len(edges) != 6:
            continue
        rim = [(a, b) for a, b in edges if (b, a) not in edges]
        if len(rim) != 4:
            continue
        fan = {(anchors[a], anchors[b], center) for a, b in rim}
        if set(map(rotation, rows)) == set(map(rotation, fan)):
            matches.append(rim)
    return matches[0] if len(matches) == 1 else None


def new_points(mesh, expected, face_layer, marks, encoded, legacy, attrs, rotation):
    stamps = [(*[attr.data[i].value for attr in attrs], mark, *legacy[i])
              for i, mark in enumerate(marks)]
    originals = [(*encoded[i + 1], i + 1, *key)
                 for i, key in enumerate(expected.vertex_sources)]
    known = set(originals)
    exact = defaultdict(list)
    patches = defaultdict(list)
    incidence = defaultdict(list)
    for v, stamp in enumerate(stamps):
        if stamp in known:
            exact[stamp].append(v)
    for face in mesh.polygons:
        row = tuple(face.vertices)
        patches[face_layer.data[face.index].value - 1].append(row)
        for v in row:
            incidence[v].append(row)

    def matches(candidate, references, weights):
        # Allow rounding on the underlying float32 interpolation.
        return all(abs(request - sum(w * value for w, value in zip(weights, column))) <= 1
                   for request, column in zip(candidate, zip(*references)))

    proved = set()
    fan_centers = {}
    source_by_stamp = {stamp: i for i, stamp in enumerate(originals)}
    for parent, rows in patches.items():
        if 0 <= parent < len(expected.faces) and len(rows) == 4 and all(len(r) == 3 for r in rows):
            common = set.intersection(*map(set, rows))
            if len(common) != 1:
                continue
            center, = common
            if stamps[center] in known or len(incidence[center]) != 4:
                continue
            boundary = set().union(*rows) - common
            anchors = {source_by_stamp[stamps[v]]: v for v in boundary if stamps[v] in known}
            rim = quad_fan(parent, rows, center, boundary, anchors, expected, rotation)
            if rim is None:
                continue
            if any((mesh.vertices[v].co - Vector(expected.vertices[i])).length > 1e-6
                   for i, v in anchors.items()):
                continue
            weights = defaultdict(float)
            for a, b in rim:
                length = (mesh.vertices[anchors[a]].co - mesh.vertices[anchors[b]].co).length
                weights[a] += length
                weights[b] += length
            total = sum(weights.values())
            if total and matches(stamps[center], [originals[i] for i in weights],
                                 [w / total for w in weights.values()]):
                proved.add(center)
                fan_centers[center] = 4
            continue
        if not 0 <= parent < len(expected.faces) or len(rows) != 3 or any(len(r) != 3 for r in rows):
            continue
        common = set.intersection(*map(set, rows))
        if len(common) != 1:
            continue
        center, = common
        if stamps[center] in known or len(incidence[center]) != 3:
            continue
        boundary = set().union(*rows) - common
        if len(boundary) != 3:
            continue
        want = tuple(originals[i] for i in expected.faces[parent])
        anchors = {stamps[v]: v for v in boundary}
        if set(anchors) != set(want):
            continue
        a, b, c = (anchors[s] for s in want)
        fans = ((a, b, center), (b, c, center), (c, a, center))
        if set(map(rotation, rows)) != set(map(rotation, fans)):
            continue
        points = [mesh.vertices[v].co for v in (a, b, c)]
        lengths = [(points[i] - points[i - 1]).length for i in range(3)]
        total = 2 * sum(lengths)
        if total and matches(stamps[center], want, [(lengths[i] + lengths[(i + 1) % 3]) / total
                                                   for i in range(3)]):
            proved.add(center)
            fan_centers[center] = 3

    incident_original = defaultdict(list)
    for face in expected.faces:
        for v in face:
            incident_original[v].append(face)
    unproved = {i for i, stamp in enumerate(stamps) if stamp not in known} - proved
    edges = {frozenset(e.vertices) for e in mesh.edges}
    for removed, absent in enumerate(originals):
        if absent in exact:
            continue
        parent_faces = incident_original[removed]
        if not parent_faces:
            continue
        neighbors = set().union(*parent_faces) - {removed}
        if len(neighbors) < 3 or len(parent_faces) != len(neighbors):
            continue
        start = Vector(expected.vertices[removed])
        cuts = {}
        for end in neighbors:
            anchors = exact[originals[end]]
            if len(anchors) > 1:
                anchors = [i for i in anchors
                           if (mesh.vertices[i].co - Vector(expected.vertices[end])).length < 1e-6]
            anchor = anchors[0] if len(anchors) == 1 else None
            if anchor is None or originals[end][-2] != absent[-2]:
                break
            line = mesh.vertices[anchor].co - start
            candidates = []
            for v in unproved:
                if frozenset((v, anchor)) not in edges or not line.length_squared:
                    continue
                offset = mesh.vertices[v].co - start
                ratio = offset.dot(line) / line.length_squared
                if (0 < ratio < 1 and (offset - ratio * line).length < 1e-6
                        and matches(stamps[v], (absent, originals[end]), (1 - ratio, ratio))):
                    candidates.append(v)
            if len(candidates) != 1:
                break
            cuts[end], = candidates
        else:
            ring = set(cuts.values())
            if len(ring) != len(neighbors):
                continue
            old_border = {(cuts[face[(i + 1) % 3]], cuts[face[i - 1]])
                          for face in parent_faces for i, v in enumerate(face) if v == removed}
            cap = [face for face in mesh.polygons if set(face.vertices) <= ring]
            if len(cap) != len(ring) - 2:
                continue
            cap_edges = {(a, b) for face in cap for a, b in zip(
                tuple(face.vertices), tuple(face.vertices)[1:] + tuple(face.vertices)[:1])}
            boundary = {(a, b) for a, b in cap_edges if (b, a) not in cap_edges}
            if boundary == old_border:
                proved.update(ring)
    return proved, fan_centers


def triangulated_flanks(mesh, marks, candidates, chosen, graph, known, original):
    """The conflicting adjacency must be exactly a diagonal across a copy wall."""
    base = chosen[original]
    other = [v for v in candidates[original] if v != base]
    if len(other) != 1:
        return False
    copied, = other
    triangles = {frozenset(p.vertices) for p in mesh.polygons if len(p.vertices) == 3}
    edges = {frozenset(e.vertices) for e in mesh.edges}
    if frozenset((base, copied)) not in edges:
        return False
    for anchor in graph[copied] & known:
        next_index = marks[anchor] - 1
        next_vertices = [v for v in candidates[next_index] if v != anchor]
        if len(next_vertices) != 1 or chosen.get(next_index) != anchor:
            return False
        next_copy, = next_vertices
        if frozenset((anchor, next_copy)) not in edges:
            return False
        if not {frozenset((base, anchor, copied)), frozenset((anchor, copied, next_copy))} <= triangles:
            return False
    return True
