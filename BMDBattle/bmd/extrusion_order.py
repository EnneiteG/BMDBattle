"""Stable emission for the seven new records of one translated triangular cap."""


def ordered_extrusion(original, inherited, generated, removed, old_xyz, points, prefix):
    if len(generated) != 7 or len(removed) != 1 or not inherited or len(points) != len(old_xyz) + 3:
        return generated
    if any(source != i or xyz != old_xyz[i] for i, (source, xyz) in enumerate(points[:-3])):
        return generated
    if any(source is not None for source, xyz in points[-3:]):
        return generated
    ci, = removed
    if tuple(inherited) != original[:ci] + original[ci+1:]:
        return generated
    indices = original[ci].indices
    base = tuple(abs(i) for i in indices[:3])
    if indices[3] != 32767 or min(base) < prefix or len(set(base)) != 3:
        return generated
    raised = set(range(prefix+len(old_xyz), prefix+len(points)))
    # A pure translation maps every coordinate to a unique new occurrence.
    coords = [points[i-prefix][1] for i in base]
    tops = {points[i-prefix][1]: i for i in raised}
    if len(tops) != 3 or len(set(coords)) != 3:
        return generated
    delta3 = tuple(sum(x[j] for x in tops)-sum(x[j] for x in coords) for j in range(3))
    if not any(delta3) or any(v % 3 for v in delta3):
        return generated
    top = tuple(tops.get(tuple(x+d//3 for x,d in zip(p,delta3))) for p in coords)
    if None in top:
        return generated

    def rotations(ring):
        return {ring[i:]+ring[:i] for i in range(len(ring))}

    walls = [(base[i],base[(i+1)%3],top[(i+1)%3],top[i]) for i in range(3)]
    slots = {}
    cap = rotations(top)
    for record in generated:
        tri = tuple(abs(i) for i in record.indices[:3])
        if record.indices[3] != 32767:
            return generated
        if tri in cap:
            key = (3, 0)
        else:
            matches = [(i, j) for i, ring in enumerate(walls) for j in range(4)
                       if tri in rotations(ring[:j]+ring[j+1:])]
            if len(matches) != 1:
                return generated
            i, missing = matches[0]
            key = (i, int(missing < 2))
        if key in slots:
            return generated
        slots[key] = record
    for i, wall in enumerate(walls):
        # Both triangles must use the same diagonal, not overlapping halves.
        if (i,0) not in slots or (i,1) not in slots:
            return generated
        shared = set.intersection(*(set(map(abs, slots[i,j].indices[:3])) for j in (0,1)))
        if shared not in ({wall[0],wall[2]}, {wall[1],wall[3]}):
            return generated
    return [slots[k] for k in sorted(slots)]
