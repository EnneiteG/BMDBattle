"""Read retail mesh-local FBX arrays with Blender's bundled binary reader.

Placement constants: retail level_scale / level_offset, documented by OpenJPB
(b0da0eb4, level_world.c). Node transforms and FBX scene units do not apply
to the runtime's local vertex buffer. Keep native FBX polygon/corner order.
"""
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PureWindowsPath

import numpy as np

from .axes import SCALE


def _child(node, key):
    return next((e for e in node.elems if e.id == key), None)


def _value(node, key):
    child = _child(node, key)
    if child is None or not child.props:
        raise ValueError(f'Missing FBX {key.decode()}')
    return child.props[0]


def _name(node):
    return node.props[1].split(b'\0')[0].decode('utf-8', 'replace')


@dataclass
class VisualMesh:
    name: str
    identity: str
    points: np.ndarray
    indices: np.ndarray
    ends: np.ndarray
    uv: np.ndarray | None
    colors: np.ndarray | None
    slots: list
    material_ids: np.ndarray
    strip_offsets: np.ndarray | None = None


def positions(raw, level):
    offsets = {'ruins': (-224.3, 9.2, 5.6), 'core': (105.5, 15.15, -8),
               'marsh': (0, -.5, 1), 'corus1': (128.5, 61.7, 2.5),
               'palace': (97.6, 17.7, -13.15)}
    scales = {'palace': (283.4,) * 3, 'corus1': (-256, -256, 256),
              'corus2': (256, -256, 256)}
    # Composition of the retail FBX->game transform and axes.to_blender.
    points = np.asarray(raw).reshape(-1, 3) * scales.get(level, (256,) * 3)
    points -= np.array(offsets.get(level, (1, -.5, 0))) * (256, 512, 256)
    if not np.isfinite(points).all():
        raise ValueError('Non-finite FBX vertices')
    return points * SCALE


def _corners(geometry, kind, key, index_key, width, count, warnings):
    layer = _child(geometry, kind)
    if layer is None:
        return None
    if _value(layer, b'MappingInformationType') != b'ByPolygonVertex':
        raise ValueError(f'Unsupported FBX mapping: {kind.decode()}')
    values = np.asarray(_value(layer, key)).reshape(-1, width)
    mode = _value(layer, b'ReferenceInformationType')
    if mode == b'IndexToDirect':
        indices = np.asarray(_value(layer, index_key))
        if np.any(indices < -1) or np.any(indices >= len(values)) or len(indices) > count:
            raise ValueError(f'Invalid FBX index: {kind.decode()}')
        # Some retail files have unassigned UVs (-1) and short color tables.
        mapped = np.zeros((count, width), dtype='f')
        assigned = np.flatnonzero(indices >= 0)
        mapped[assigned] = values[indices[assigned]]
        if len(assigned) != count:
            warnings.append(f'{kind.decode()}: {count - len(assigned)} unassigned corners displayed as zero')
        values = mapped
    elif mode != b'Direct':
        raise ValueError(f'Unsupported FBX reference: {kind.decode()}')
    if len(values) != count or not np.isfinite(values).all():
        raise ValueError(f'Invalid FBX corners: {kind.decode()}')
    return values.astype('f')


def read_fbx(path, level, warnings):
    from io_scene_fbx import parse_fbx
    root, _ = parse_fbx.parse(str(path))
    objects = _child(root, b'Objects')
    connections = _child(root, b'Connections')
    if objects is None or connections is None:
        raise ValueError('Missing FBX objects or connections')
    nodes = {e.props[0]: e for e in objects.elems if e.props}
    children = defaultdict(list)
    for link in connections.elems:
        mode, child, parent, *extra = link.props
        if child in nodes and (mode == b'OO' or extra == [b'DiffuseColor']):
            children[parent].append(nodes[child])
    mats = {}
    meshes = []
    for model in (e for e in objects.elems if e.id == b'Model'):
        parts = children[model.props[0]]
        slots = [m.props[0] for m in parts if m.id == b'Material']
        for mid in slots:
            if mid in mats:
                continue
            tex = next((e for e in children[mid] if e.id == b'Texture'), None)
            filename = ''
            if tex:
                field = _child(tex, b'RelativeFilename') or _child(tex, b'FileName')
                if field:
                    filename = PureWindowsPath(field.props[0].decode('utf-8', 'replace')).name
            mats[mid] = (_name(nodes[mid]), filename)
        for geom in (e for e in parts if e.id == b'Geometry'):
            points = positions(_value(geom, b'Vertices'), level)
            indices = np.array(_value(geom, b'PolygonVertexIndex'))
            ends = np.flatnonzero(indices < 0)
            if not len(ends) or ends[-1] != len(indices) - 1:
                raise ValueError('Incomplete FBX polygon list')
            indices[ends] = ~indices[ends]
            sizes = np.diff(np.r_[-1, ends])
            if min(sizes) < 3 or min(indices) < 0 or max(indices) >= len(points):
                raise ValueError('Invalid FBX polygon')
            ids = np.zeros(len(ends), dtype='i')
            layer = _child(geom, b'LayerElementMaterial')
            if layer:
                values = _value(layer, b'Materials')
                mapping = _value(layer, b'MappingInformationType')
                if mapping == b'AllSame' and len(values) == 1:
                    ids.fill(values[0])
                elif mapping == b'ByPolygon' and len(values) == len(ids):
                    ids[:] = values
                else:
                    raise ValueError('Unsupported FBX material mapping')
                if np.any(ids < 0) or np.any(ids >= len(slots)):
                    raise ValueError('Invalid FBX material slot')
            uv = _corners(geom, b'LayerElementUV', b'UV', b'UVIndex', 2, len(indices), warnings)
            colors = _corners(geom, b'LayerElementColor', b'Colors', b'ColorIndex', 4, len(indices), warnings)
            meshes.append(VisualMesh(_name(model), f'{model.props[0]}:{geom.props[0]}', points,
                                     indices, ends, uv, colors, slots, ids))
    if not meshes:
        raise ValueError('No connected FBX mesh geometry')
    return mats, meshes
