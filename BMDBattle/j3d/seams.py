"""Join manifold seams between matching JON surfaces, leaving other layers apart."""
from collections import defaultdict


def weld(vertices, faces, roles):
    edges = defaultdict(list)
    parent = list(range(len(vertices)))
    def root(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for face, role in zip(faces, roles):
        for a, b, opposite in zip(face, face[1:] + face[:1], face[2:] + face[:2]):
            pa, pb = vertices[a], vertices[b]
            if pa != pb:
                edges[min(pa, pb), max(pa, pb)].append((a, b, vertices[opposite], role))
    for uses in edges.values():
        if len(uses) != 2:
            continue
        (a, b, p, role), (c, d, q, other) = uses
        if p != q and role == other and vertices[a] == vertices[d] and vertices[b] == vertices[c]:
            parent[root(a)] = root(d)
            parent[root(b)] = root(c)
    indices = {}
    remap = [indices.setdefault(root(i), len(indices)) for i in range(len(vertices))]
    return list(indices), [tuple(remap[v] for v in face) for face in faces]
