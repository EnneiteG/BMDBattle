"""J3D ownership, embedded source and import/export transactions."""
import base64
import hashlib
import json
from pathlib import Path

import bpy

from ..j3d import collision, container, rebuild, visual
from . import j3d_mesh, j3d_tags, j3d_topology


def _roots(context):
    return [c for c in context.scene.collection.children_recursive if 'j3d_archive' in c]


def selected_root(context):
    roots = _roots(context)
    active = context.active_object
    owners = [c for c in roots if active and active.name in c.all_objects]
    if len(owners) == 1:
        return owners[0]
    if len(roots) == 1:
        return roots[0]
    raise ValueError('Select an object belonging to one imported J3D level')


def import_level(context, path, weld_seams=False):
    if context.mode != 'OBJECT':
        raise ValueError('Return to Object Mode before importing a level')
    data = path.read_bytes()
    chunks = container.chunks(data)
    instances = collision.decode(data)
    root = bpy.data.collections.new('J3D ' + path.stem)
    context.scene.collection.children.link(root)
    try:
        root['j3d_path'] = str(path)
        root['j3d_digest'] = hashlib.sha256(data).hexdigest()
        root['j3d_archive'] = base64.b64encode(data).decode('ascii')
        root['j3d_chunks'] = json.dumps([vars(c) for c in chunks])
        obj = j3d_mesh.build(instances, root, data, weld_seams)
        previews = bpy.data.collections.new('J3D Visual ' + path.stem)
        root.children.link(previews)
        warnings = visual.build_visual(data, path, previews)
        root['j3d_warnings'] = '\n'.join(warnings)
        bpy.ops.object.select_all(action='DESELECT')
        obj.select_set(True)
        context.view_layer.objects.active = obj
    except Exception:
        children = list(root.children_recursive)
        for obj in list(root.all_objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        for child in reversed(children):
            bpy.data.collections.remove(child)
        bpy.data.collections.remove(root)
        raise
    return warnings


def export_level(context, destination, snap=False, rebuild_mesh=False):
    if context.mode != 'OBJECT':
        raise ValueError('Return to Object Mode before exporting the level')
    root = selected_root(context)
    data = base64.b64decode(root['j3d_archive'], validate=True)
    if hashlib.sha256(data).hexdigest() != root.get('j3d_digest'):
        raise ValueError('Embedded J3D does not match the imported source')
    source = Path(root['j3d_path'])
    if source.resolve() == destination.resolve():
        raise ValueError('Choose a new destination; the imported source cannot be replaced')
    if source.exists() and hashlib.sha256(source.read_bytes()).hexdigest() != root['j3d_digest']:
        raise ValueError('The on-disk J3D source differs from the imported level')
    if len(root.children) != 1 or len(root.objects) != 1:
        raise ValueError('Expected the original J3D collision mesh and visual collection')
    visual.validate_visual(root.children[0])
    instances = collision.decode(data)
    obj = root.objects[0]
    rebuild_mesh = rebuild_mesh or obj.get('j3d_welded')
    if not rebuild_mesh:
        try:
            edits = j3d_mesh.read_edits(obj, instances, snap=snap)
            result = collision.encode(data, edits) if edits else data
        except ValueError:
            if j3d_tags.MASK_LAYER not in obj.data.attributes:
                raise
            rebuild_mesh = True
    if rebuild_mesh:
        edits = j3d_topology.replacements(obj, instances)
        result = rebuild.rebuild(data, instances, edits)
    container.write_level(destination, result)
    return len(edits)
