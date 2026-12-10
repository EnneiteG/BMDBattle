"""Installed extension: blender -b --factory-startup --python-exit-code 1 -P <script> -- <res/level/W3D>."""
from collections import Counter
from hashlib import sha256
import json
from math import hypot
from pathlib import Path
from struct import pack_into, unpack_from
import sys
import tempfile

import addon_utils
import bpy
import bmesh


ADDON = 'bl_ext.user_default.bmdbattle'
RUINS_SHA = '600c1e2b4a39b2e5051daed7b61b369adf23fe8f098c389852a4587c6416d3ef'
SHARED = 0x449CC
SLOPE = 0x44AA4
HEIGHT = 0x500E2


def export(path, **options):
    assert bpy.ops.bmdbattle.export_j3d(filepath=str(path), **options) == {'FINISHED'}
    return path.read_bytes()


def refused(path, reason, **options):
    previous = path.read_bytes() if path.exists() else None
    try:
        bpy.ops.bmdbattle.export_j3d(filepath=str(path), **options)
    except RuntimeError as err:
        assert reason.lower() in str(err).lower(), str(err)
    else:
        raise AssertionError(f'Export should report {reason!r}')
    assert (path.read_bytes() if path.exists() else None) == previous


def matching(mesh, descriptor):
    field = mesh.attributes['j3d_descriptor']
    assert field.domain == 'FACE' and field.data_type == 'INT'
    return [p.index for p in mesh.polygons if field.data[p.index].value == descriptor]


def game_coords(vertex):
    x, y, z = vertex.co
    return round(-100*x), round(100*z), round(100*y)


def expected_slope(source):
    """Known Ruins triangle: a=(0,y,0), b=(64,0,0), c=(0,256,256).

    Positive-Y plane normal is proportional to (4*y,256,y-256).
    Only the elevation field and the plane normal can differ in the entire file.
    """
    assert unpack_from('<H', source, HEIGHT) == (0x4010,)
    assert unpack_from('<I', source, SLOPE + 4) == (0x39037DBE,)
    y = 136
    direction = (4*y, 256, y-256)
    normal = [round(511 * c / hypot(*direction)) for c in direction]
    packed = sum((n & 1023) << (10*i) for i, n in enumerate(normal))
    result = bytearray(source)
    pack_into('<H', result, HEIGHT, (y//8 << 10) | 0x10)
    pack_into('<I', result, SLOPE + 4, packed)
    return result, normal


def test_ruins(folder, work):
    src = folder / 'ruins.j3d'
    source = src.read_bytes()
    assert sha256(source).hexdigest() == RUINS_SHA
    assert bpy.ops.bmdbattle.import_j3d(filepath=str(src)) == {'FINISHED'}
    blend = work / 'level.blend'
    assert bpy.ops.wm.save_as_mainfile(filepath=str(blend)) == {'FINISHED'}
    assert bpy.ops.wm.open_mainfile(filepath=str(blend)) == {'FINISHED'}
    mesh = bpy.context.active_object.data
    root, = bpy.context.active_object.users_collection
    preview, = root.children
    assets = json.loads(preview['j3d_dependencies'])
    assert assets['j3d']['sha256'] == RUINS_SHA
    assert assets['fbx']['present'] and len(preview.objects), root['j3d_warnings']
    print(f'PASS reopened Ruins: {len(mesh.polygons)} collision triangles, '
          f'{len(preview.objects)} read-only visual meshes, {len(source)} source bytes')
    assert export(work / 'identity.j3d') == source
    assert export(work / 'snap-identity.j3d', snap_grid=True) == source
    vertex = mesh.vertices[23037]
    original = vertex.co.copy()
    vertex.co = (212.666519, -135.679993, 26.381094)
    refused(work / 'outside-snap.j3d', 'outside its source cell on Blender X', snap_grid=True)
    mesh.vertices[23037].co = original
    protected = work / 'source.j3d'
    protected.write_bytes(source)
    root['j3d_path'] = str(protected)
    refused(protected, 'imported source')
    root['j3d_path'] = str(folder / 'arena.j3d')
    refused(work / 'wrong-source.j3d', 'source')
    root['j3d_path'] = str(work / 'not-present.j3d')

    # Six Blender faces resolve to three separately placed copies of one quad.
    shared = matching(mesh, SHARED)
    entries = mesh.attributes['j3d_entry_offset'].data
    assert Counter(entries[i].value for i in shared) == {
        0x201A0: 2, 0x207C8: 2, 0x1941C: 2}
    flags = mesh.attributes['j3d_flags'].data
    assert all(flags[i].value == 0x10000 for i in shared)
    flags[shared[0]].value = 0
    refused(work / 'identity.j3d', 'shared')
    assert bpy.ops.bmdbattle.set_j3d_flags(address=hex(SHARED), flags='0') == {'FINISHED'}
    expected = bytearray(source)
    pack_into('<I', expected, SHARED, 0)
    flagged = export(work / 'identity.j3d')
    assert flagged == expected
    print(f'PASS flags: 3 placements, 6 faces, only byte 0x449CE; SHA256 {sha256(flagged).hexdigest()}')
    assert bpy.ops.bmdbattle.set_j3d_flags(address=hex(SHARED), flags='10000') == {'FINISHED'}

    face, = matching(mesh, SLOPE)
    corners = [mesh.vertices[v] for v in mesh.polygons[face].vertices]
    assert [game_coords(v) for v in corners] == [
        (14336, 2688, -30208), (14400, 2560, -30208), (14336, 2816, -29952)]
    corners[0].co.z += 0.08
    expected, normal = expected_slope(source)
    result = export(work / 'slope.j3d')
    assert result == expected, 'Unexpected slope, neighbor or chunk bytes'
    corner = mesh.polygons[face].vertices[0]
    mesh.vertices[corner].co.z += 0.013
    off_grid = mesh.vertices[corner].co.copy()
    refused(work / 'strict.j3d', 'grid steps')
    assert export(work / 'rounded.j3d', snap_grid=True) == expected
    assert mesh.vertices[corner].co == off_grid, 'Rounding must not move the Blender vertex'
    mesh.vertices[corner].co.z -= 0.013
    print(f'PASS slope {SLOPE:#x}: y 128 -> 136, normal {normal}, '
          f'changed bytes {[hex(i) for i,(a,b) in enumerate(zip(source,result)) if a!=b]}, '
          f'SHA256 {sha256(result).hexdigest()}')
    vertex = mesh.vertices[mesh.polygons[face].vertices[0]]
    vertex.co.x += 2.56
    refused(work / 'outside.j3d', 'cell')
    mesh.vertices.add(1)
    refused(work / 'topology.j3d', 'topology')
    assert src.read_bytes() == source


def test_authoring(folder, work):
    source = folder / 'ruins.j3d'
    assert bpy.ops.bmdbattle.import_j3d(filepath=str(source), weld_seams=True) == {'FINISHED'}
    blend = work / 'welded.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(blend))
    bpy.ops.wm.open_mainfile(filepath=str(blend))
    obj = bpy.context.active_object
    mesh = obj.data
    assert len(mesh.vertices) < 55844 and len(mesh.polygons) == 26770
    assert mesh.attributes['j3d_source_liquid'].data[13357].value
    assert mesh.attributes['j3d_source_skips_raycast'].data[15428].value
    assert export(work / 'welded.j3d') == source.read_bytes()
    print('PASS welded Ruins:', len(mesh.vertices), 'vertices; identical J3D')
    # Subdivide one triangle using a new vertex and retain its per-face identity.
    # Move the new vertex off-grid, and remove one of the three resulting faces.
    face, = matching(mesh, SLOPE)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.faces.ensure_lookup_table()
    split = bmesh.ops.poke(bm, faces=[bm.faces[face]])
    split['verts'][0].co.z += 0.037
    bmesh.ops.delete(bm, geom=[split['faces'][0]], context='FACES')
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    destination = work / 'subdivided.j3d'
    result = export(destination)
    assert result != source.read_bytes()
    assert bpy.ops.bmdbattle.import_j3d(filepath=str(destination)) == {'FINISHED'}
    assert len(bpy.context.active_object.data.polygons) == 26771
    assert export(work / 'reopened.j3d') == result
    print('PASS added vertex, subdivided and removed face; reimported 26771 triangles')


def test_local_rebuild(folder, work):
    from bl_ext.user_default.bmdbattle.j3d import collision, container
    src = folder / 'ruins.j3d'
    assert bpy.ops.bmdbattle.import_j3d(filepath=str(src)) == {'FINISHED'}
    mesh = bpy.context.active_object.data
    mesh.vertices[23037].co = (212.666519, -135.679993, 26.381094)
    result = export(work / 'cross-cell.j3d', rebuild_mesh=True)
    source = src.read_bytes()
    def surfaces(instances):
        return Counter((tuple(tuple(a+b for a,b in zip(p, i.placement)) for p in t.vertices),
                        t.flags, i.normal) for i in instances for t in i.triangles)
    before = collision.decode(source)
    assert before[6073].descriptor_id == SHARED
    neighbors = surfaces(before) - surfaces([before[6073]])
    after = surfaces(collision.decode(result))
    assert not (neighbors - after)
    assert sum((after - neighbors).values()) == 5
    def other_chunks(data):
        return [data[c.offset:c.payload+c.size] for c in container.chunks(data) if c.tag != 'JONCHUNK']
    assert other_chunks(result) == other_chunks(source)
    print('PASS vertex 23037: rebuilt quad as 5 triangles; other placed surfaces and chunks preserved')
    # Move one entire water quad above its original vertical band.
    mesh.vertices[23037].co = (212.48, -135.68, 26.56)
    water = before[7393]
    assert water.descriptor_id == 0x43c54
    corners = {v for f in mesh.polygons if mesh.attributes['j3d_instance'].data[f.index].value == 7393
               for v in f.vertices}
    for v in corners:
        mesh.vertices[v].co.z += 12.8
    raised = collision.decode(export(work / 'raised.j3d', rebuild_mesh=True))
    original = surfaces([water])
    expected = Counter({(tuple((x, y+1280, z) for x,y,z in points), flags, normal): n
                        for (points, flags, normal), n in original.items()})
    assert surfaces(raised) == surfaces(before) - original + expected
    print('PASS water quad +12.8 Blender Z: new height, flags and neighboring surfaces verified')
    for v in corners:
        mesh.vertices[v].co.z -= 12.8
    bm = bmesh.new()
    bm.from_mesh(mesh)
    points = ((220.64, -126.56, 25.76), (220.96, -126.56, 25.76), (220.64, -126.88, 25.76))
    bm.faces.new([bm.verts.new(p) for p in points])
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()
    added = surfaces(collision.decode(export(work / 'new-face.j3d', rebuild_mesh=True)))
    assert not (surfaces(before) - added)
    assert sum((added - surfaces(before)).values()) == 1
    print('PASS new face from scratch; all original triangles preserved')


assert bpy.app.background and not bpy.data.filepath
assert addon_utils.enable(ADDON, default_set=True)
print('Installed extension:', sys.modules[ADDON].__file__)
folder = Path(sys.argv[sys.argv.index('--') + 1]).resolve()
with tempfile.TemporaryDirectory() as temp:
    work = Path(temp)
    test_ruins(folder, work)
    test_authoring(folder, work)
    test_local_rebuild(folder, work)
    arena = folder / 'arena.j3d'
    source = arena.read_bytes()
    assert bpy.ops.bmdbattle.import_j3d(filepath=str(arena)) == {'FINISHED'}
    assert export(work / 'arena.j3d') == source == arena.read_bytes()
    print(f'PASS arena: {len(source)} bytes, SHA256 {sha256(source).hexdigest()}')
