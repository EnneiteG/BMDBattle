"""Rebuild one changed surface while retaining all unrelated physical packets."""
from collections import Counter, defaultdict
from dataclasses import replace
from struct import pack_into

from ..bmd.authored_static import MAX_COMMANDS, _texture_bytes, _triangle
from ..bmd.geometry import build_mesh_data
from ..bmd.normal_scope import require_render_only_normals
from ..bmd.parser import BMDFile, ENTRY_SIZE, PAYLOAD_BASE
from ..bmd.prefix_tags import profile as prefix_profile
from ..bmd.rebuild import (HALVES, ORDINARY, STREAMS, Packet, Reconstruction, Triangle, _mixed_normal,
                           _packet, packed_position, packet_streams)
from ..bmd.writer import BMDDocument, packed_xyz
from ..cad.pose import rest_transforms
from . import rigid_patch, texture_atlas
from .articulation import bone_name


class MixedNormalRefusal(ValueError):
    """The surface plan is valid, but the normal contract is not established."""


def need(condition, reason):
    if not condition:
        raise ValueError("Surface reconstruction: " + reason)


def _readers(model, packets):
    """Track the full native writer footprint, including surplus words."""
    state, readers = {}, {}
    for i in model.node_order():
        if i not in packets:
            continue
        n = model.submeshes[i]
        packet = packets[i]
        count = len(packet.window)//3
        need(n.shared_verts+len(packet.window)<=3072, "position scratch capacity")
        for j,word in enumerate(packet.window):
            state[n.shared_verts+j] = (i,j,word,j<count)
        used = {abs(s) for r in packet.records for s in r.indices if s != 32767}
        for slot in used:
            writer = state.get(slot)
            need(writer is not None and writer[3], "a command reads an unbound scratch slot")
            readers[i,slot] = writer[:3]
    return readers


def _carry_readers(model, packets, edited, old_reads, local_slots):
    """Reindex carried commands that refer to a retained, renumbered point."""
    updates = {}
    for (consumer, slot), (owner, point, _) in old_reads.items():
        if consumer != edited and owner == edited:
            need(point in local_slots, "retained command reads a deleted position")
            new_slot = model.submeshes[edited].shared_verts + local_slots[point]
            if new_slot != slot:
                updates.setdefault(consumer, {})[slot] = new_slot
    expected = packets.copy()
    for i, remap in updates.items():
        packet = packets[i]
        records = []
        for record in packet.records:
            indices = []
            for old_slot in record.indices:
                slot = remap.get(abs(old_slot), abs(old_slot))
                need(old_slot >= 0 or slot, "carried index would lose its sign")
                indices.append(-slot if old_slot < 0 else slot)
            records.append(replace(record, indices=tuple(indices)))
        expected[i] = replace(packet, records=tuple(records))
    return expected, updates


def _rim(faces):
    """Boundary of an oriented 2-manifold, allowing a closed component."""
    from ..bmd.topology import _non_manifold_vertices

    directed = Counter((a,b) for face in faces for a,b in zip(face,face[1:]+face[:1]))
    need(all(n==1 for n in directed.values()), "duplicate or reversed face")
    points = {p:i for i,p in enumerate(sorted(set().union(*map(set,faces))))}
    indexed = [tuple(points[p] for p in face) for face in faces]
    need(all(len(set(face))==3 for face in indexed)
         and not _non_manifold_vertices(indexed,list(range(len(indexed)))), "nonmanifold patch")
    return {e for e in directed if e[::-1] not in directed}


def _unpublished_tag(bmd, owner, native, old_own, own):
    """Prove that a new suffix is private from both prefix and command readers."""
    tags = tuple(native.window[p[1]] >> 30 for p in old_own)
    shared = tags.count(2)
    need(0 < shared < len(tags) and tags == (2,)*shared + (0,)*(len(tags)-shared)
         and own[:shared] == old_own[:shared], "unproven new position tag")
    traced = prefix_profile(bmd, owner)
    need(traced is not None, "cannot trace the position tags to native readers")
    prefixes, commands = traced
    expected = set(old_own[:shared])
    forwarded = {t for prefix in prefixes.values() for t in prefix if t[0] == owner}
    read = {t for rows in commands.values() for _, _, _, t in rows}
    need(expected == forwarded == read, "position tags do not match the forwarded prefix")
    return traced


def plan(obj,bmd,document,expected,groups,attribute_loop_request):
    need((bmd.corner_encoding,bmd.position_count_mode)==("i16_uv32","direct"),
         "converted/direct surface required")
    need(not any(e.is_loose for e in obj.data.edges), "loose edges")
    rig = obj["bmd_armature"]
    need(all(rig.data.bones[bone_name(i,n)].use_deform
             and rig.data.bones[bone_name(i,n)].get("bmd_node_word") == n.node_type_bone
             for i,n in enumerate(bmd.submeshes)), "bone role or deformation state changed")
    authored_positions = {}
    positions, authored, moved = rigid_patch.read_scene(
        obj,bmd,expected,groups,attribute_loop_request,movable=True,authored_positions=authored_positions)
    remaining = Counter(authored)
    removed = defaultdict(list)
    previous = []
    for face,(i,k,half) in zip(rigid_patch.disk_surface(bmd,expected),expected.face_sources,strict=True):
        if remaining[face] and not any(p in moved for p,_,_ in face[1]):
            remaining[face]-=1
        else:
            removed[i,k].append(half)
            previous.append(face)
    added=list(remaining.elements())
    owners={i for i,_ in removed}
    need(len(owners)==1 and added, "only a single changed physical packet is supported")
    i,=owners
    node=bmd.submeshes[i]
    need(i and node.bone_id and node.node_type_bone & ~4095 == ORDINARY, "protected root or node")
    need(i not in document.uv_index_alias_nodes(), "aliased BMD UV/index packet")
    table_end=PAYLOAD_BASE+(len(bmd.submeshes)+1)*ENTRY_SIZE
    need(all(table_end <= PAYLOAD_BASE+getattr(n,k) < bmd.filesize and getattr(n,k)%4==0
             for n in bmd.submeshes for k,_ in STREAMS), "unbounded stream or end-of-file anchor")
    packets={n:_packet(bmd,item) for n,item in enumerate(bmd.submeshes) if item.C0}
    native=packets[i]
    pool=dict(bmd.iter_position_pools())[i]
    inherited=[p for p,_ in pool[:node.shared_verts]]
    need(moved <= {p for p in positions if p[0]==i}, "inherited point changed its placement")
    old_faces=[tuple(p for p,_,_ in row) for _,row in previous]
    new_faces=[tuple(p for p,_,_ in row) for _,row in added]
    need(_rim(old_faces)==_rim(new_faces), "oriented boundary changed")
    gone={p for f in old_faces for p in f}-{p for f in new_faces for p in f}
    born={p for f in new_faces for p in f}-{p for f in old_faces for p in f}
    need(set(expected.vertex_sources)-positions.keys() <= gone
         and positions.keys()-set(expected.vertex_sources) <= born, "unrelated point changes")
    need(all(p in inherited or p[0]==i for f in new_faces for p in f), "unknown inherited position")
    single_owner=all(p[0]==i for f in new_faces for p in f)
    if single_owner:
        rigid_patch.verify_local_surface(positions,new_faces,authored,authored_positions=authored_positions)
    old_own=[p for p,_ in pool[node.shared_verts:]]
    own=[p for p in old_own if p in positions]+sorted(p for p in born if p[1]<0)
    need(len(own)==len(set(own)), "duplicate position identities")
    need(any(f for f in new_faces if any(p[0]==i for p in f)), "no local draw surface")
    slots={p:k for k,p in enumerate(inherited+own)}
    before=[p for p,_ in pool]

    changed={k:halves for (n,k),halves in removed.items() if n==i}
    native_flags=set()
    signatures=defaultdict(set)
    for k,halves in changed.items():
        r=native.records[k]
        need(len(halves)==(1 if r.indices[3]==32767 else 2), "partial or omitted native command")
        need(r.s3 >> 30 == 0, "unsupported normal lane tags")
        if r.indices[3]==32767:
            native_flags.update(r.rgba[3::4])
        for slot in r.indices:
            if slot!=32767:
                signatures[before[abs(slot)][0]==i].add(slot<0)
    # Uniformity across the packet is not required: the unchanged commands
    # keep their original bytes; triangle flags must have a unique donor.
    need(len(native_flags)==1 and all(len(v)==1 for v in signatures.values()), "ambiguous new command flags or signs")
    flag,=native_flags
    need(not flag&2, "unsupported new texture-load flag")
    colors={v for k in changed for v in native.records[k].rgba[3::4]}
    need(all(v==flag or v==flag^8 for v in colors), "unproven changed color flags")
    tail=native.window[node.C4:]
    need(len(tail)>0 and len(own)>=node.C4-len(gone), "incomplete native position interval")
    tags={native.window[p[1]]>>30 for p in old_own if p in gone or p in moved}
    if not tags:
        tags={native.window[p[1]]>>30 for p in old_own}
    private_prefix = None
    if any(t[1]<0 for t in own) and len(tags)!=1:
        private_prefix = _unpublished_tag(bmd, i, native, old_own, own)
        tags = {0}
    packed=[]
    for t in own:
        if t[1]>=0 and t not in moved:
            packed.append(native.window[t[1]])
            continue
        tag = native.window[t[1]]>>30 if t[1]>=0 else next(iter(tags))
        word=packed_position(positions[t],tag<<30)
        need(packed_xyz(word)==positions[t],"position outside signed10")
        packed.append(word)
    tail=(tail+tail[-1:]*(2*len(own)))[:2*len(own)]
    survivors=[]
    for k,r in enumerate(native.records):
        if k not in changed:
            signed=[]
            for slot in r.indices:
                if slot==32767:
                    signed.append(slot)
                    continue
                p=before[abs(slot)]
                need(p in slots and p not in moved and (slot>=0 or slots[p]>0),
                     "retained command lost a slot")
                signed.append(-slots[p] if slot<0 else slots[p])
            survivors.append(replace(r,indices=tuple(signed)))
    textures={m for m,_ in added}
    atlas=None
    if len(textures)>1:
        need(not survivors,"cannot replace the texture of retained commands")
        name, data, added = texture_atlas.build(obj.data,textures,added,original=node.texture)
        atlas=(name,data)
        textures={m for m,_ in added}
    name,=textures
    need(not survivors or name==node.texture, "cannot change the material of retained commands")
    need((survivors[0].rgba[3] if survivors else flag)&2==native.records[0].rgba[3]&2,
         "texture load flag changes")
    pivots={k:tuple(round(v*511) for v in pair[1]) for k,pair in rest_transforms(bmd).items()}
    rest=lambda p,xyz:tuple(a+b for a,b in zip(xyz,pivots[p[0]]))
    expected_xyz={p:tuple(round(v*511) for v in x) for p,x in zip(expected.vertex_sources,expected.vertices)}
    old_bound=tuple((p,expected_xyz[p]) for p in before)
    commands=[]
    failures=0
    for _,corners in added:
        pts,uv,rgb=zip(*corners)
        coords=[rest(p,positions[p]) for p in pts]
        row=_triangle(coords,Triangle((0,1,2),uv,rgb),len(commands)+1)
        indices=[]
        for p in pts:
            option=signatures[p[0]==i]
            need(len(option)==1 and (False in option or slots[p]), "unproven signed corner")
            indices.append(-slots[p] if True in option else slots[p])
        if any(p[0]!=i for p in pts):
            provable=set()
            wanted=tuple(zip(pts,coords,strict=True))
            for k,halves in changed.items():
                for half in halves:
                    try:
                        provable.add(_mixed_normal(native.records[k],HALVES[half],old_bound,wanted))
                    except ValueError:
                        continue
            if len(provable)==1:
                row=replace(row,s3=next(iter(provable)))
            else:
                failures+=1
        commands.append(replace(row,indices=tuple(indices)+(32767,),
                                rgba=b"".join(bytes((*rgb,flag)) for rgb in rgb)))
    need(len(survivors)+len(commands) <= MAX_COMMANDS, "too many commands in the rebuilt packet")
    return dict(packet=i, source_packets=packets, piece=Packet(tuple(packed)+tail,tuple(survivors+commands)),
                 atlas=atlas, texture=name, old_faces=previous, new_faces=added, failures=failures,
                 positions=positions, own=own, outside=Counter(authored)-remaining, private_prefix=private_prefix)


def build(obj,bmd,document,expected,groups,attribute_loop_request):
    prepared=plan(obj,bmd,document,expected,groups,attribute_loop_request)
    i=prepared["packet"]
    piece=prepared["piece"]
    result=bytearray(bmd.data)
    entry=PAYLOAD_BASE+(i+1)*ENTRY_SIZE
    own=prepared["own"]
    old_packets = prepared["source_packets"]
    old_reads = _readers(bmd, old_packets)
    local_slots = {token[1]: slot for slot, token in enumerate(own) if token[1] >= 0}
    expected_packets, remaps = _carry_readers(bmd, old_packets, i, old_reads, local_slots)
    expected_packets[i] = piece
    pack_into("<2I",result,entry+0x2c,len(piece.records),len(own))
    pack_into("<32s",result,entry+0x48,_texture_bytes(prepared["texture"]))
    for (role,field),segment in zip(STREAMS,packet_streams(piece),strict=True):
        need(len(result)%4==0,"unaligned stream")
        pack_into("<I",result,entry+field,len(result)-PAYLOAD_BASE)
        result.extend(segment)
        if role=="sect2_off":
            result.extend(bytes(4*len(own)))
    for consumer in remaps:
        need(consumer not in document.uv_index_alias_nodes(), "dependent index stream is physically aliased")
        entry = PAYLOAD_BASE+(consumer+1)*ENTRY_SIZE
        pack_into("<I", result, entry+0x68, len(result)-PAYLOAD_BASE)
        result.extend(packet_streams(expected_packets[consumer])[1])
    pack_into("<I",result,0,len(result)-PAYLOAD_BASE)
    new=BMDFile.from_bytes(bmd.filepath,result)
    BMDDocument(new)
    actual={k:_packet(new,n) for k,n in enumerate(new.submeshes) if n.C0}
    need(actual==expected_packets and new.parent_by_index==bmd.parent_by_index
          and rest_transforms(new)==rest_transforms(bmd), "physical readback differs")
    after = _readers(new, actual)
    for (consumer, slot), (owner, point, word) in old_reads.items():
        if consumer != i:
            new_slot = remaps.get(consumer, {}).get(slot, slot)
            new_point = local_slots[point] if owner == i else point
            need(after.get((consumer,new_slot)) == (owner,new_point,word), "changed downstream slot")
    need(all(old_reads.get(k)==v for k,v in after.items() if k[0]==i and v[0]!=i),
         "new inherited slot")
    if prepared["private_prefix"] is not None:
        need(prefix_profile(new,i)==prepared["private_prefix"], "private position now reaches another packet")
    mesh=build_mesh_data(new)
    need(mesh.omitted_faces==expected.omitted_faces and mesh.warnings==expected.warnings,
         "omitted native geometry changed")
    positions=prepared["positions"]
    def author_point(p):
        return own[p[1]] if p[0] == i else p

    decoded_positions = {author_point((k,j)):packed_xyz(word)
                         for k,n in enumerate(new.submeshes) if n.C0
                         for j,word in enumerate(actual[k].window[:n.C4])}
    need(decoded_positions == positions and set(map(author_point, mesh.vertex_sources)) == positions.keys(),
         "decoded position identities or values differ")
    decoded_surface = Counter(
        (m,rigid_patch.cycle(tuple((author_point(p),u,c) for p,u,c in row)))
        for m,row in rigid_patch.disk_surface(new,mesh))
    expected_surface = prepared["outside"] + Counter(
        (m,rigid_patch.cycle(row)) for m,row in prepared["new_faces"])
    need(decoded_surface == expected_surface,
         "decoded surface differs")
    if prepared["failures"]:
        try:
            require_render_only_normals(bmd, new, i)
        except ValueError as error:
            raise MixedNormalRefusal(
                f'Surface reconstruction: no supported normal encoding for {prepared["failures"]} '
                f'mixed-owner face(s): {error}; no files written') from error
    return Reconstruction(document,bytes(result),tuple(sorted({i,*remaps})),texture_atlas=prepared["atlas"])
