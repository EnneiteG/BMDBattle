"""Compare un mot S3 attesté à la direction géométrique d'une demi-face."""


def compatible_ray(word, points):
    fields = [(word >> shift) & 1023 for shift in (0, 10, 20)]
    x, y, z = [v - 1024 if v >= 512 else v for v in fields]
    vector = (8*x, 8*y+(fields[0] >> 7), 8*z+(fields[1] >> 7))
    a, b, c = points
    u, v = (tuple(coord-origin for coord, origin in zip(p, a)) for p in (b, c))
    ray = tuple(u[(i+2) % 3]*v[(i+1) % 3] - u[(i+1) % 3]*v[(i+2) % 3] for i in range(3))
    dot = sum(a*b for a, b in zip(ray, vector))
    return dot > 0 and 1000000*dot*dot >= 999997*sum(a*a for a in ray)*sum(b*b for b in vector)
