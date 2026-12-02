"""Restricted authored S2 convention for a subdivided, locally owned triangle."""
from struct import unpack_from


def words(bmd, owner):
    node = bmd.submeshes[owner]
    count = node.position_count
    return unpack_from(f'<{count}I', bmd.data, bmd.resource_offset(node.sect2_off,4*count))


def profile(bmd, owner):
    """Trace every retained prefix (including unread tokens) and raw foreign reader lane."""
    prefixes, readers = {}, {}
    for i,pool in bmd.iter_position_pools():
        node = bmd.submeshes[i]
        prefixes[i] = tuple(t for t,_ in pool[:node.shared_verts])
        if i==owner:
            continue
        seen = []
        for j,cmd in enumerate(bmd.get_commands(node)):
            if cmd.opaque or any(s>=len(pool) for s in cmd.indices):
                return None
            for lane,s in enumerate(cmd.indices):
                token = pool[s][0]
                if token[0]==owner:
                    seen.append((j,lane,s,token))
        readers[i] = tuple(seen)
    return prefixes,readers


def exact_bound_partition(bound, prefixes, owner):
    """Check both independent observed uses against the two packed tags."""
    words = {p.token: p.word >> 30 for p in bound[owner].positions}
    if set(words.values()) != {0, 2}:
        return False
    forwarded = {t for row in prefixes.values() for t in row if t[0] == owner}
    readers = {t for i, pkt in bound.items() if i != owner
               for cmd in pkt.commands for t, _ in cmd.corners if t[0] == owner}
    return {t for t, tag in words.items() if tag == 2} == forwarded == readers


def cyclic(tri):
    return min(tri[i:]+tri[:i] for i in range(3))


def subdivision(bmd, owner, edit, new):
    # Exactly one center. Three corner triangles must contain the unique old
    # oriented half. Neighboring faces can also be triangulated by Blender.
    centers = [t.points for t in edit.triangles if set(t.points)==new]
    if len(centers)!=1:
        return False
    a,b,c = centers[0]
    corners = {}
    for t in edit.triangles:
        if len(new & set(t.points))!=2 or any(type(k) is not int for k in t.points):
            continue
        for i in range(3):
            p,q,k = t.points[i:]+t.points[:i]
            if (p,q) in ((b,a),(c,b),(a,c)) and k not in new:
                corners.setdefault((p,q),[]).append(edit.points[k][0])
    if any(len(corners.get(pair,()))!=1 for pair in ((a,c),(b,a),(c,b))):
        return False
    half = cyclic(tuple(corners[p][0] for p in ((a,c),(b,a),(c,b))))
    node = bmd.submeshes[owner]
    count = 0
    for cmd in bmd.get_commands(node):
        if cmd.opaque:
            return False
        for lanes in ((0,1,2),(2,1,3))[:len(cmd.indices)-2]:
            tri = tuple(cmd.indices[j]-node.shared_verts for j in lanes)
            count += cyclic(tri)==half
    return count==1


def certificate(bmd, owner, edits):
    if len(edits)!=1 or any(not sm.C0 and (sm.C4 or sm.shared_verts) for sm in bmd.submeshes):
        return None
    edit = edits[owner]
    new = {i for i,(o,_) in enumerate(edit.points) if o is None}
    if len(new)!=3 or not subdivision(bmd,owner,edit,new):
        return None
    node = bmd.submeshes[owner]
    if not node.bone_id or node.node_type_bone & ~0xfff != 0x1000:
        return None
    # Zero-command directory entries can carry inert copies of real offsets.
    # Only active streams contribute physical data; disallow ambiguous starts
    # and interior aliases in this owner's logical S2 interval.
    start, stop = node.sect2_off, node.sect2_off + 4*node.position_count
    for i,sm in enumerate(bmd.submeshes):
        if not sm.C0:
            continue
        if i!=owner and sm.position_count and max(start,sm.sect2_off)<min(stop,sm.sect2_off+4*sm.position_count):
            return None
        if any(start<=offset<stop for offset in (sm.idx_off,sm.data_off,sm.post_off,sm.sect3_off)):
            return None
    old = words(bmd,owner)
    tags = [w>>30 for w in old]
    n = tags.count(2)
    if not 0<n<len(tags) or tags != [2]*n + [0]*(len(old)-n):
        return None
    locals_ = [o for o,_ in edit.points]
    if locals_[:n]!=list(range(n)) or len(edit.points)!=len(old)+2:
        return None
    for o,xyz in edit.points[:n]:
        if (old[o]&0x3fffffff) != sum((v&1023)<<(10*i) for i,v in enumerate(xyz)):
            return None
    traced = profile(bmd,owner)
    if traced is None:
        return None
    prefixes,readers = traced
    shared = {t[1] for p in prefixes.values() for t in p if t[0]==owner}
    used = {t[1] for rows in readers.values() for _,_,_,t in rows}
    if shared != set(range(n)) or used!=shared:
        return None
    # Do not recode operations that already had consistent local donors.
    for i in new:
        neighbors = {locals_[k] for t in edit.triangles if i in t.points
                     for k in t.points if type(k) is int and k not in new}
        if len({tags[k] for k in neighbors})>1:
            return traced
    return None


def verify(bmd, rebuilt, owner, edit, traced):
    if traced!=profile(rebuilt,owner):
        raise ValueError('S2 downstream prefix or foreign reader changed')
    old = words(bmd,owner)
    actual = words(rebuilt,owner)
    expected = tuple(0 if o is None else old[o]>>30 for o,_ in edit.points)
    if expected!=tuple(w>>30 for w in actual):
        raise ValueError('S2 suffix or retained tag changed')


def local_growth_certificate(bmd, owner, edits):
    """Prove an unpublished S2 suffix from actual consumers of the old prefix.

    On this direct layout, tag 2 identifies exactly the retained forwarded
    prefix. New faces that only use this producer's vertices must not publish
    their new positions, even when some rim positions are shared.
    """
    if bmd.position_count_mode != 'direct' or len(edits) != 1:
        return None
    node = bmd.submeshes[owner]
    if not node.C0 or not node.bone_id or node.node_type_bone & ~0xfff != 0x1000:
        return None
    edit = edits[owner]
    new = {i for i, (old, _) in enumerate(edit.points) if old is None}
    if not new or len(edit.points) <= node.C4 or edit.position_edges:
        return None
    faces = [t for t in edit.triangles if new.intersection(t.points)]
    if (not faces or any(t.copy_sources or any(type(p) is not int for p in t.points)
                         for t in faces)):
        return None
    old = words(bmd, owner)
    tags = tuple(w >> 30 for w in old)
    n = tags.count(2)
    if not 0 < n < len(tags) or tags != (2,)*n + (0,)*(len(tags)-n):
        return None
    # Mixed source tags alone do not prove anything. Both logical forwarding
    # and physical command lanes must delimit the very same prefix.
    traced = profile(bmd, owner)
    if traced is None:
        return None
    prefixes, readers = traced
    prefix = {(owner, i) for i in range(n)}
    if ({t for row in prefixes.values() for t in row if t[0] == owner} != prefix
            or {t for row in readers.values() for _, _, _, t in row} != prefix):
        return None
    if any(slot != source or old[source] & 0x3fffffff !=
           sum((v & 1023) << (10*k) for k, v in enumerate(xyz))
           for slot, (source, xyz) in enumerate(edit.points[:n])):
        return None
    # Preserve the established encoding for edits with an unambiguous donor.
    for point in new:
        neighbors = {edit.points[v][0] for t in faces if point in t.points for v in t.points}
        if {tags[v] for v in neighbors if v is not None} == {0, 2}:
            return traced
    return None
