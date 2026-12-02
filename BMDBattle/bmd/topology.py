"""Topology diagnostics for experimentally decoded BMD triangle meshes.

The functions here report geometric symptoms; they do not decide whether a
submesh is render geometry, collision, a helper or a bounding volume.

Indices define adjacency (coincident vertices are not welded). Intersections
mean positive-area coplanar overlap or a positive-length crossing beyond a
shared indexed edge; isolated contacts are excluded from that field, but block
containment. Closure is combinatorial, not a proof of an embedded solid or
consistent winding. Containment is conservative and requires closed manifold
components, no self-intersections, disjoint surfaces and unanimous ray tests
at every inner vertex. It is omitted when intersection checks are disabled.

These are floating-point diagnostics, not exact predicates: EPSILON is an
absolute distance/area tolerance and a near-parallel angular tolerance. Very
small, very large or nearly coincident geometry can be inconclusive. Pairwise
intersection checking is quadratic; there is no spatial index or runtime
dependency. Invalid and degenerate faces remain as nonclosed singleton
components and are excluded from geometric and edge/link tests.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from math import isfinite, sqrt


Point = tuple[float, float, float]
Face = tuple[int, int, int]
Edge = tuple[int, int]

EPSILON = 1e-8


@dataclass(frozen=True)
class ComponentReport:
    face_indices: tuple[int, ...]
    closed: bool


@dataclass(frozen=True)
class TopologyReport:
    vertex_count: int
    face_count: int
    boundary_edges: tuple[Edge, ...]
    non_manifold_edges: tuple[Edge, ...]
    degenerate_faces: tuple[int, ...]
    duplicate_faces: tuple[tuple[int, int], ...]
    intersecting_faces: tuple[tuple[int, int], ...]
    components: tuple[ComponentReport, ...]
    contained_components: tuple[tuple[int, int], ...]
    invalid_faces: tuple[int, ...] = ()
    non_manifold_vertices: tuple[int, ...] = ()


def _sub(a: Point, b: Point) -> Point:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Point, b: Point) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Point, b: Point) -> Point:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _length(a: Point) -> float:
    return sqrt(_dot(a, a))


def _triangle_area2(vertices: list[Point], face: Face) -> float:
    a, b, c = (vertices[index] for index in face)
    return _length(_cross(_sub(b, a), _sub(c, a)))


def _face_edges(face: Face) -> tuple[Edge, Edge, Edge]:
    a, b, c = face
    return (tuple(sorted((a, b))), tuple(sorted((b, c))), tuple(sorted((c, a))))


def _face_bounds(vertices: list[Point], face: Face) -> tuple[Point, Point]:
    points = [vertices[index] for index in face]
    return (
        tuple(min(point[axis] for point in points) for axis in range(3)),
        tuple(max(point[axis] for point in points) for axis in range(3)),
    )


def _bounds_overlap(left, right) -> bool:
    return all(
        left[0][axis] <= right[1][axis] + EPSILON
        and right[0][axis] <= left[1][axis] + EPSILON
        for axis in range(3)
    )


def _normal(triangle) -> Point:
    normal = _cross(_sub(triangle[1], triangle[0]), _sub(triangle[2], triangle[0]))
    length = _length(normal)
    return tuple(value / length for value in normal)


def _coplanar_overlap(left, right, normal) -> tuple[bool, bool]:
    """Return (positive area, contact) using convex polygon clipping in 2D."""
    drop = max(range(3), key=lambda axis: abs(normal[axis]))
    axes = [axis for axis in range(3) if axis != drop]
    project = lambda point: (point[axes[0]], point[axes[1]])
    polygon = [project(point) for point in left]
    clip = [project(point) for point in right]

    def side(a, b, point):
        return (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0])

    orientation = 1 if side(*clip) > 0 else -1
    # Exact half-planes avoid inventing sliver overlaps at legal shared edges.
    for index, a in enumerate(clip):
        b = clip[(index + 1) % 3]
        output = []
        for offset, end in enumerate(polygon):
            start = polygon[offset - 1]
            ds = orientation * side(a, b, start)
            de = orientation * side(a, b, end)
            if (ds < 0) != (de < 0):
                fraction = ds / (ds - de)
                output.append(tuple(start[axis] + fraction * (end[axis] - start[axis]) for axis in range(2)))
            if de >= 0:
                output.append(end)
        polygon = output
        if not polygon:
            return False, False
    # Translate before measuring area to avoid cancellation far from origin.
    area2 = abs(sum(side(polygon[0], polygon[index - 1], polygon[index]) for index in range(2, len(polygon))))
    return area2 > EPSILON, True


def _plane_slice(triangle, distances):
    points = [point for point, distance in zip(triangle, distances) if abs(distance) <= EPSILON]
    for index, start in enumerate(triangle):
        following = (index + 1) % 3
        ds, de = distances[index], distances[following]
        if (ds < -EPSILON and de > EPSILON) or (de < -EPSILON and ds > EPSILON):
            fraction = ds / (ds - de)
            points.append(tuple(start[axis] + fraction * (triangle[following][axis] - start[axis]) for axis in range(3)))
    return points


def _triangle_relation(vertices: list[Point], left: Face, right: Face) -> tuple[bool, bool]:
    """Return (intersection beyond shared boundaries, any surface contact)."""
    a = tuple(vertices[index] for index in left)
    b = tuple(vertices[index] for index in right)
    na, nb = _normal(a), _normal(b)
    da = [_dot(nb, _sub(point, b[0])) for point in a]
    db = [_dot(na, _sub(point, a[0])) for point in b]
    if any(min(distances) > EPSILON or max(distances) < -EPSILON for distances in (da, db)):
        return False, False
    direction = _cross(na, nb)
    length = _length(direction)
    if length <= EPSILON:
        if max(abs(distance) for distance in da + db) <= EPSILON:
            return _coplanar_overlap(a, b, na)
        return False, False
    direction = tuple(value / length for value in direction)
    slices = (_plane_slice(a, da), _plane_slice(b, db))
    if not all(slices):
        return False, False
    intervals = [sorted(_dot(_sub(point, a[0]), direction) for point in points) for points in slices]
    lower = max(interval[0] for interval in intervals)
    upper = min(interval[-1] for interval in intervals)
    if upper < lower - EPSILON:
        return False, False
    if upper - lower <= EPSILON:
        return False, True
    shared = set(left) & set(right)
    if len(shared) == 2:
        boundary = sorted(_dot(_sub(vertices[index], a[0]), direction) for index in shared)
        if lower >= boundary[0] - EPSILON and upper <= boundary[1] + EPSILON:
            return False, True
    return True, True


def _non_manifold_vertices(faces: list[Face], valid_faces: list[int]) -> tuple[int, ...]:
    """A manifold vertex link is one simple cycle (interior) or path (boundary)."""
    links = defaultdict(list)
    for face_index in valid_faces:
        face = faces[face_index]
        for vertex in face:
            links[vertex].append(tuple(index for index in face if index != vertex))
    result = []
    for vertex, edges in links.items():
        adjacent = defaultdict(set)
        counts = Counter(tuple(sorted(edge)) for edge in edges)
        for a, b in edges:
            adjacent[a].add(b)
            adjacent[b].add(a)
        visited = set()
        pending = [next(iter(adjacent))]
        while pending:
            current = pending.pop()
            if current not in visited:
                visited.add(current)
                pending.extend(adjacent[current] - visited)
        degrees = [len(neighbors) for neighbors in adjacent.values()]
        if (len(visited) != len(adjacent) or any(count > 1 for count in counts.values())
                or any(degree > 2 for degree in degrees) or degrees.count(1) not in (0, 2)):
            result.append(vertex)
    return tuple(sorted(result))


def _components(face_count: int, edge_faces: dict[Edge, list[int]], bad_faces: set[int]) -> tuple[ComponentReport, ...]:
    adjacent: dict[int, set[int]] = defaultdict(set)
    for face_indices in edge_faces.values():
        for face_index in face_indices:
            adjacent[face_index].update(other for other in face_indices if other != face_index)

    remaining = set(range(face_count))
    components = []
    while remaining:
        start = min(remaining)
        remaining.remove(start)
        queue = deque([start])
        found = {start}
        while queue:
            face_index = queue.popleft()
            for neighbor in adjacent[face_index]:
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    found.add(neighbor)
                    queue.append(neighbor)
        component_edges = [edge for edge, faces in edge_faces.items() if any(face in found for face in faces)]
        closed = bool(component_edges) and not (found & bad_faces) and all(
            len(edge_faces[edge]) == 2 and all(face in found for face in edge_faces[edge])
            for edge in component_edges
        )
        components.append(ComponentReport(tuple(sorted(found)), closed))
    return tuple(components)


def _ray_intersects_triangle(origin: Point, direction: Point, triangle: tuple[Point, Point, Point]) -> bool | None:
    """None marks a ray too close to a face boundary/plane to count reliably."""
    edge_a = _sub(triangle[1], triangle[0])
    edge_b = _sub(triangle[2], triangle[0])
    cross_direction = _cross(direction, edge_b)
    determinant = _dot(edge_a, cross_direction)
    if abs(determinant) <= EPSILON * _length(_cross(edge_a, edge_b)):
        return None if abs(_dot(_normal(triangle), _sub(origin, triangle[0]))) <= EPSILON else False
    inverse = 1.0 / determinant
    offset = _sub(origin, triangle[0])
    u = _dot(offset, cross_direction) * inverse
    if u < -EPSILON or u > 1.0 + EPSILON:
        return False
    cross_offset = _cross(offset, edge_a)
    v = _dot(direction, cross_offset) * inverse
    if v < -EPSILON or u + v > 1.0 + EPSILON:
        return False
    distance = _dot(edge_b, cross_offset) * inverse
    if distance < -EPSILON:
        return False
    if distance <= EPSILON or min(u, v, 1.0 - u - v) <= EPSILON:
        return None
    return True


def _point_inside_component(vertices: list[Point], faces: list[Face], point: Point, component: ComponentReport) -> bool:
    decisions = []
    for direction in ((0.754877666, 0.569840291, 0.323456789),
                      (-0.438289113, 0.812378911, 0.386219713),
                      (0.231871231, -0.517823193, 0.823178913)):
        hits = [_ray_intersects_triangle(point, direction, tuple(vertices[index] for index in faces[face_index]))
                for face_index in component.face_indices]
        if None not in hits:
            decisions.append(sum(hits) % 2 == 1)
    return len(decisions) >= 2 and all(decisions)


def analyze_topology(vertices: list[Point], faces: list[Face], check_intersections: bool = True) -> TopologyReport:
    """Report mesh symptoms; see module docstring for tolerances and exclusions.

    Invalid faces have wrong arity, noninteger/out-of-range indices or reference
    nonfinite/malformed coordinates. Degenerate faces have valid inputs but
    repeated indices or twice-area <= EPSILON. New report fields have defaults
    so existing positional construction of TopologyReport remains supported.
    """

    edge_faces: dict[Edge, list[int]] = defaultdict(list)
    canonical_faces: dict[Face, list[int]] = defaultdict(list)
    degenerate_faces = []
    invalid_faces = []
    valid_faces = []

    for face_index, face in enumerate(faces):
        if (len(face) != 3
                or any(not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(vertices) for index in face)
                or any(len(vertices[index]) != 3 or any(not isinstance(value, (int, float)) or not isfinite(value)
                       for value in vertices[index]) for index in face)):
            invalid_faces.append(face_index)
            continue
        if len(set(face)) != 3 or _triangle_area2(vertices, face) <= EPSILON:
            degenerate_faces.append(face_index)
            continue
        valid_faces.append(face_index)
        canonical_faces[tuple(sorted(face))].append(face_index)
        for edge in _face_edges(face):
            edge_faces[edge].append(face_index)

    boundary_edges = tuple(sorted(edge for edge, face_indices in edge_faces.items() if len(face_indices) == 1))
    non_manifold_edges = tuple(sorted(edge for edge, face_indices in edge_faces.items() if len(face_indices) > 2))
    duplicate_faces = tuple(
        (indices[0], duplicate)
        for indices in canonical_faces.values()
        if len(indices) > 1
        for duplicate in indices[1:]
    )
    non_manifold_vertices = _non_manifold_vertices(faces, valid_faces)
    bad_vertices = set(non_manifold_vertices)
    bad_faces = set(invalid_faces + degenerate_faces)
    bad_faces.update(index for pair in duplicate_faces for index in pair)
    bad_faces.update(index for index in valid_faces if bad_vertices.intersection(faces[index]))
    components = _components(len(faces), edge_faces, bad_faces)
    face_components = {face: index for index, component in enumerate(components) for face in component.face_indices}

    intersections = []
    contacts = set()
    self_intersections = set()
    if check_intersections:
        bounds = {face_index: _face_bounds(vertices, faces[face_index]) for face_index in valid_faces}
        for offset, left_index in enumerate(valid_faces):
            for right_index in valid_faces[offset + 1 :]:
                if not _bounds_overlap(bounds[left_index], bounds[right_index]):
                    continue
                intersects, touches = _triangle_relation(vertices, faces[left_index], faces[right_index])
                left_component, right_component = face_components[left_index], face_components[right_index]
                if touches and left_component != right_component:
                    contacts.add(tuple(sorted((left_component, right_component))))
                elif touches and not (set(faces[left_index]) & set(faces[right_index])):
                    # Nonadjacent self-contact also prevents a solid claim.
                    self_intersections.add(left_component)
                if intersects:
                    intersections.append((left_index, right_index))
                    if left_component == right_component:
                        self_intersections.add(left_component)

    contained_components = []
    for inner_index, inner in enumerate(components):
        if not check_intersections or not inner.closed or inner_index in self_intersections:
            continue
        indices = sorted({index for face_index in inner.face_indices for index in faces[face_index]})
        for outer_index, outer in enumerate(components):
            if (inner_index == outer_index or not outer.closed or outer_index in self_intersections
                    or tuple(sorted((inner_index, outer_index))) in contacts):
                continue
            if all(_point_inside_component(vertices, faces, vertices[index], outer) for index in indices):
                contained_components.append((inner_index, outer_index))

    return TopologyReport(
        vertex_count=len(vertices),
        face_count=len(faces),
        boundary_edges=boundary_edges,
        non_manifold_edges=non_manifold_edges,
        degenerate_faces=tuple(degenerate_faces),
        duplicate_faces=duplicate_faces,
        intersecting_faces=tuple(intersections),
        components=components,
        contained_components=tuple(contained_components),
        invalid_faces=tuple(invalid_faces),
        non_manifold_vertices=non_manifold_vertices,
    )
