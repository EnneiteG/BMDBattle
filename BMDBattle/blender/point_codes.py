"""Recognize native one-cut triangle subdivision without trusting an interpolated integer ID."""
from collections import Counter, defaultdict

from ..bmd.rebuild import require
from .vertex_delete import _f32, _keys

SCHEMA = 'bmd_point_code_schema'
PREFIX = 'bmd_point_code_'


def names(count):
    return tuple(PREFIX+str(k) for k in range(0, max(1, count.bit_length()), 6))


def word(ordinal, shift):
    # Six base-16 digits: 2/10 at an endpoint, 6 at a differing bit of its midpoint.
    # The largest word and every midpoint fit in the exact integer range of float32.
    return sum((2+8*((ordinal >> (shift+j)) & 1)) << (4*j) for j in range(6))


def stamp(mesh, count):
    mesh[SCHEMA] = 1
    for j, name in enumerate(names(count)):
        attr = mesh.attributes.new(name, 'INT', 'POINT')
        attr.data.foreach_set('value', [word(i, 6*j) for i in range(1, count+1)])


def layers(mesh, count):
    present = {a.name for a in mesh.attributes if a.name.startswith(PREFIX)}
    if not present and SCHEMA not in mesh:
        return ()
    expected = names(count)
    require(mesh.get(SCHEMA) == 1 and present == set(expected), 'incomplete point code layers')
    attrs = tuple(mesh.attributes[n] for n in expected)
    require(all(a.domain == 'POINT' and a.data_type == 'INT' for a in attrs), 'invalid point code layer')
    return attrs


def rotation(row):
    return min(row[i:]+row[:i] for i in range(len(row)))


def divided_edges(mesh, expected, face_layer, marks):
    """Recover the positively oriented four-child patch independent of its three midpoint marks."""
    require(face_layer is not None and face_layer.domain == 'FACE' and face_layer.data_type == 'INT',
            'missing fresh-import face provenance')
    patches = defaultdict(list)
    for poly in mesh.polygons:
        ordinal = face_layer.data[poly.index].value
        if 1 <= ordinal <= len(expected.faces):
            patches[ordinal-1].append(tuple(poly.vertices))
    proved = {}
    edges = {tuple(sorted(e.vertices)) for e in mesh.edges}
    for parent, faces in patches.items():
        if len(faces) != 4 or any(len(f) != 3 for f in faces):
            continue
        counts = Counter(v for tri in faces for v in tri)
        corners = [v for v,n in counts.items() if n == 1]
        middle = [v for v,n in counts.items() if n == 3]
        if len(corners) != 3 or len(middle) != 3:
            continue
        original = tuple(i+1 for i in expected.faces[parent])
        anchors = {marks[v]: v for v in corners}
        if set(anchors) != set(original) or len(anchors) != 3:
            continue
        a,b,c = (anchors[i] for i in original)
        segments = ((a,b), (b,c), (c,a))
        mid = []
        for x,y in segments:
            neighbors = [m for m in middle if tuple(sorted((x,m))) in edges and tuple(sorted((y,m))) in edges]
            if tuple(sorted((x,y))) in edges or len(neighbors) != 1:
                break
            mid.append(neighbors[0])
        else:
            u,v,w = mid
            children = ((a,u,w), (u,b,v), (w,v,c), (u,v,w))
            if Counter(map(rotation, faces)) != Counter(map(rotation, children)):
                continue
            for m,(x,y) in zip(mid,segments):
                edge = tuple(sorted((marks[x],marks[y])))
                require(proved.setdefault(m,edge) == edge, 'conflicting midpoint ancestry')
    return proved


def partial_edges(mesh, expected, face_layer, marks, encoded, legacy, attrs):
    """An oriented surviving child (including its cap copy) can identify split points."""
    stamps = [(tuple(attr.data[i].value for attr in attrs), mark, legacy[i])
              for i, mark in enumerate(marks)]
    originals = [(encoded[i+1], i+1, source) for i, source in enumerate(expected.vertex_sources)]
    children = {}
    child_edges = {}
    single_cuts = {}
    origins = defaultdict(set)
    for parent, face in enumerate(expected.faces):
        a,b,c = (originals[i] for i in face)
        mids = []
        for x,y in ((a,b),(b,c),(c,a)):
            stamp = (tuple((u+v)//2 for u,v in zip(x[0],y[0])), (x[1]+y[1]+1)//2,
                     tuple((u+v+1)//2 for u,v in zip(x[2],y[2])))
            origins[stamp].add(tuple(sorted((x[1],y[1]))))
            mids.append(stamp)
        u,v,w = mids
        children[parent] = {rotation(row) for row in ((a,u,w),(u,b,v),(w,v,c),(u,v,w))}
        child_edges[parent] = dict(zip(mids, (tuple(sorted((a[1], b[1]))),
                                            tuple(sorted((b[1], c[1]))),
                                            tuple(sorted((c[1], a[1]))))))
        single_cuts[parent] = ((u, rotation((a,u,c)), rotation((u,b,c))),
                               (v, rotation((b,v,a)), rotation((v,c,a))),
                               (w, rotation((c,w,b)), rotation((w,a,b))))
    proved = {}
    oriented = defaultdict(list)
    disputed = defaultdict(set)
    for poly in mesh.polygons:
        parent = face_layer.data[poly.index].value-1
        if len(poly.vertices) != 3 or parent not in children:
            continue
        indices = tuple(poly.vertices)
        signature = rotation(tuple(stamps[i] for i in indices))
        oriented[parent, signature].append(indices)
        if signature not in children[parent]:
            continue
        for i in poly.vertices:
            edges = origins.get(stamps[i], ())
            if len(edges) == 1:
                proved[i], = edges
            elif edges:
                # A globally colliding stamp needs corroboration from
                # different oriented children of a uniquely matching parent.
                edge = child_edges[parent].get(stamps[i])
                if edge is not None:
                    disputed[i].add((parent, signature, edge))
    for i, evidence in disputed.items():
        candidates = {edge for _, _, edge in evidence}
        if len(candidates) == 1 and len({signature for _, signature, _ in evidence}) >= 2:
            proved[i], = candidates
    for poly in mesh.polygons:
        if len(poly.vertices) != 4:
            continue
        ring = tuple(poly.vertices)
        for j in range(4):
            original, other, other_copy, copy = ring[j:]+ring[:j]
            evidence = disputed.get(copy, ())
            if (not evidence or original not in disputed or original not in proved
                    or not all(stamps[a] == stamps[b] for a, b in ((original, copy), (other, other_copy)))):
                continue
            candidates = {edge for _, _, edge in evidence}
            if candidates != {proved[original]}:
                continue
            coords = mesh.vertices
            delta = coords[copy].co - coords[original].co
            if delta.length > 1e-6 and (delta - (coords[other_copy].co - coords[other].co)).length < 1e-6:
                proved[copy] = proved[original]
    for parent, cuts in single_cuts.items():
        for middle, first, second in cuts:
            a, b = oriented.get((parent, first), ()), oriented.get((parent, second), ())
            if len(origins[middle]) != 1 or len(a) != 1 or len(b) != 1:
                continue
            mids = [i for i in set(a[0]) & set(b[0]) if stamps[i] == middle]
            if len(mids) == 1:
                proved[mids[0]], = origins[middle]
    return proved


def checked(mesh, expected, face_layer, *, aligned=False, ancestry=None, native_fans=None):
    count = len(expected.vertex_sources)
    attrs = layers(mesh,count)
    if not attrs:
        return None
    layer = mesh.attributes.get('bmd_source_point')
    require(layer is not None and layer.domain == 'POINT' and layer.data_type == 'INT',
            'missing fresh-import point provenance')
    marks = tuple(row.value for row in layer.data)
    legacy = _keys(mesh, mesh.vertices, 'POINT', ('bmd_owner', 'bmd_position'))
    encoded = [tuple(word(i, 6*j) for j in range(len(attrs))) for i in range(count+1)]
    from .essai_point_codes import new_points
    split = {} if aligned else divided_edges(mesh, expected, face_layer, marks)
    proved, centers = (set(), {}) if aligned else new_points(mesh, expected, face_layer, marks, encoded, legacy, attrs, rotation)
    if native_fans is not None:
        native_fans.update(centers)
    # A cap and its walls can keep the point stamp even though they no
    # longer form the original four-child patch. Check actual source edges,
    # including the independently interpolated owner and local index.
    partial = None
    resolved = []
    blank = []
    for i,mark in enumerate(marks):
        words = tuple(attr.data[i].value for attr in attrs)
        require(0 <= mark <= count, 'invalid Blender point provenance')
        if i in proved:
            resolved.append(0)
            continue
        if not aligned and i not in split and mark and words != encoded[mark]:
            if partial is None:
                partial = partial_edges(mesh, expected, face_layer, marks, encoded, legacy, attrs)
            if i in partial:
                split[i] = partial[i]
        if i in split:
            a,b = split[i]
            mean = tuple((x+y)//2 for x,y in zip(encoded[a], encoded[b]))
            require(words == mean and mark == (a+b+1)//2, 'changed subdivided edge point code')
            if ancestry is not None:
                ancestry[i] = a,b
            resolved.append(0)
        elif mark == 0:
            require(not aligned and not any(words), 'missing or changed point code')
            blank.append(i)
            resolved.append(0)
        else:
            require(words == encoded[mark] and (not aligned or mark == i+1),
                    'unproven subdivision or changed point code')
            require(legacy[i] == expected.vertex_sources[mark-1], 'point code disagrees with owner or position')
            resolved.append(mark)
    if blank:
        # Do not let clearing the fields turn a missing original into a new
        # point. Its independent owner/local pair must have survived elsewhere
        # or must never have existed in the source.
        retained = {expected.vertex_sources[k-1] for k in resolved if k}
        absent = set(expected.vertex_sources)-retained
        require(not any(legacy[i] in absent for i in blank), 'missing point code on a possible original')
    return resolved


def attached_copies(mesh, expected, marks, candidates, anchored, isolated=None, ancestry=None):
    """Follow original edges from unambiguous points through an attached copy of a face."""
    pending = {k:vs for k,vs in candidates.items() if len(vs)>1}
    if not pending:
        return {}
    keys = {tuple(sorted((f[i-1]+1,v+1))) for f in expected.faces for i,v in enumerate(f)}
    graph = defaultdict(set)
    adjacent = defaultdict(set)
    for edge in mesh.edges:
        a,b = edge.vertices
        adjacent[a].add(b)
        adjacent[b].add(a)
        if marks[a] != marks[b] and tuple(sorted((marks[a],marks[b]))) in keys:
            graph[a].add(b)
            graph[b].add(a)
    for m, (a,b) in (ancestry or {}).items():
        ends = [[v for v in adjacent[m] if marks[v] == k] for k in (a,b)]
        if all(len(row) == 1 for row in ends):
            x,y = (row[0] for row in ends)
            graph[x].add(y)
            graph[y].add(x)
    known = {vs[0] for vs in candidates.values() if len(vs)==1}
    chosen = {}
    while pending:
        more = {}
        for k,vs in pending.items():
            attached = [v for v in vs if graph[v] & known]
            if len(attached) == 1:
                v, = attached
                if v in anchored or _f32(mesh.vertices[v].co) == _f32(expected.vertices[k]):
                    more[k] = v
        if not more and not chosen and isolated is not None:
            return isolated.identify(mesh, expected, marks, candidates)
        require(more, 'copied point provenance has no unique attached original')
        known.update(more.values())
        chosen.update(more)
        for k in more:
            del pending[k]
    # No later-discovered anchor may attach the other copy as well.
    from .essai_point_codes import triangulated_flanks
    for k,v in chosen.items():
        if ([i for i in candidates[k] if i in anchored] == [v]
                and triangulated_flanks(mesh, marks, candidates, chosen, graph, known, k)):
            continue
        require([i for i in candidates[k] if graph[i] & known] == [v],
                'copied point provenance has conflicting attachments')
    return chosen
