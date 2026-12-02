"""Find a fully removed triangle patch from its oriented, retained rim."""

from collections import Counter, defaultdict


def matching_commands(rows, physical, rim, excluded, retained, owner, *, inherited_anchors=False):
    """Return all bounded, connected old patches that could donate this rim."""
    anchors = {a for a, _ in rim}
    triangles = {}
    edge_uses = defaultdict(list)
    for command, halves in rows.items():
        if command in excluded or len(halves) != 1:
            continue
        half, vertices, _ = halves[0]
        record = physical[command]
        if (half != 0 or record.opaque or len(record.indices) != 3
                or any((p[0] != owner and not (inherited_anchors and p in anchors))
                       or (p in retained and p not in anchors) for p in vertices)):
            continue
        edges = tuple(zip(vertices, vertices[1:] + vertices[:1]))
        triangles[command] = edges
        for edge in edges:
            edge_uses[frozenset(edge)].append(command)

    barrier = {frozenset(edge) for edge in rim}
    seed = min(rim)
    visited = set()
    for start in edge_uses[frozenset(seed)]:
        if start in visited or seed not in triangles[start]:
            continue
        patch, pending = set(), [start]
        while pending:
            command = pending.pop()
            if command in patch:
                continue
            patch.add(command)
            for edge in triangles[command]:
                key = frozenset(edge)
                if key not in barrier:
                    pending.extend(edge_uses[key])
        visited.update(patch)
        if len(patch) < 2:
            continue
        edges = Counter(edge for command in patch for edge in triangles[command])
        if max(edges.values()) != 1 or {
                edge for edge in edges if edge[::-1] not in edges} != rim:
            continue
        vertices = {a for a, _ in edges}
        if len(vertices) - len({frozenset(edge) for edge in edges}) + len(patch) != 1:
            continue
        # A vertex must have a single fan (no sheets touching only at a point).
        links = defaultdict(lambda: defaultdict(set))
        for command in patch:
            for a, b in triangles[command]:
                _, c = next(edge for edge in triangles[command] if edge[0] == b)
                links[a][b].add(c)
                links[a][c].add(b)
        for link in links.values():
            todo = [next(iter(link))]
            reached = set()
            while todo:
                vertex = todo.pop()
                if vertex not in reached:
                    reached.add(vertex)
                    todo.extend(link[vertex] - reached)
            if reached != link.keys():
                break
        else:
            yield tuple(sorted(patch))
