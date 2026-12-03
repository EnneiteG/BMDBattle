"""Explicit corner choices, stored outside interpolated Blender attributes."""
import hashlib
import json
import struct

from ..bmd.rebuild import CornerSource, HALVES, require


PIN = 'bmd_explicit_corner_pin_v1'
CHOICES = 'bmd_explicit_corner_choices_v1'


def _signature(mesh):
    """Bind to one final topology and point layout, not just reused loop indices."""
    h = hashlib.sha256()
    for size in (len(mesh.vertices), len(mesh.edges), len(mesh.polygons)):
        h.update(struct.pack('<I', size))
    for v in mesh.vertices:
        h.update(struct.pack('<3f', *v.co))
    for e in mesh.edges:
        h.update(struct.pack('<2I', *e.vertices))
    for p in mesh.polygons:
        h.update(struct.pack('<3I', p.material_index, p.loop_start, p.loop_total))
        h.update(struct.pack(f'<{p.loop_total}I', *p.vertices))
    for name, domain in (('bmd_source_point', 'POINT'), ('bmd_source_face', 'FACE')):
        layer = mesh.attributes.get(name)
        require(layer is not None and layer.domain == domain and layer.data_type == 'INT',
                'explicit corner source needs fresh-import provenance')
        for row in layer.data:
            h.update(struct.pack('<i', row.value))
    return h.hexdigest()


def _decode_ref(raw, expected):
    require(isinstance(raw, list) and len(raw) == 2 and all(type(i) is int for i in raw),
            'invalid explicit corner source')
    face, corner = raw
    require(0 <= face < len(expected.faces) and 0 <= corner < 3,
            'invalid explicit corner source ordinal')
    owner, ci, half = expected.face_sources[face]
    token = expected.vertex_sources[expected.faces[face][corner]]
    return CornerSource(owner, ci, half, HALVES[half][corner], token), expected.face_material_indices[face]


def _json(obj, key):
    try:
        return json.loads(obj[key])
    except (TypeError, ValueError) as error:
        raise ValueError('Invalid explicit corner source metadata; clear the corner choices') from error


def load(obj, source_hash, expected, *, mesh=None):
    if CHOICES not in obj:
        return {}
    require(obj.data.users == 1, 'explicit corner source requires a single-user mesh')
    if mesh is None:
        mesh = obj.data
    saved = _json(obj, CHOICES)
    require(isinstance(saved, list) and len(saved) == 3 and saved[0] == source_hash,
            'explicit corner source refers to a different BMD')
    require(saved[1] == _signature(mesh),
            'stale explicit corner choices: clear and reassign after changing topology, positions or material')
    require(isinstance(saved[2], list) and saved[2], 'invalid explicit corner choices')
    choices = {}
    for row in saved[2]:
        require(isinstance(row, list) and len(row) == 3 and all(type(i) is int for i in row[:2]),
                'invalid explicit target corner')
        face, corner, raw = row
        require(0 <= face < len(mesh.polygons), 'invalid explicit target face')
        poly = mesh.polygons[face]
        require(0 <= corner < poly.loop_total, 'invalid explicit target corner')
        loop = poly.loop_start + corner
        ref, material = _decode_ref(raw, expected)
        require(poly.material_index == material, 'explicit corner source crosses BMD materials')
        require(loop not in choices, 'duplicate explicit target corner')
        choices[loop] = ref
    return choices


try:
    import bpy
    import bmesh
except ImportError:
    bpy = None


def _active(context):
    obj = context.active_object
    if (context.mode != 'EDIT_MESH' or obj is None or obj.type != 'MESH'
            or not obj.get('bmd_source_sha256') or not obj.get('bmd_source_path')
            or len(context.objects_in_mode) != 1):
        return None, None
    bm = bmesh.from_edit_mesh(obj.data)
    face = bm.faces.active
    return bm, face if face is not None and face.select and not face.hide else None


if bpy is not None:
    class BMDBATTLE_OT_corner_source(bpy.types.Operator):
        """Pin an original corner or assign it to a new face corner; never changes UV/RGB"""
        bl_idname = 'bmdbattle.corner_source'
        bl_label = 'BMD Corner Source'
        bl_options = {'UNDO'}

        action: bpy.props.EnumProperty(items=(
            ('PIN', 'Pin original corner', ''), ('ASSIGN', 'Assign pinned corner', ''),
            ('REMOVE', 'Remove assignment', ''), ('CLEAR', 'Clear choices and pin', '')))
        corner: bpy.props.IntProperty(min=0)

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return (obj is not None and obj.type == 'MESH' and obj.get('bmd_source_sha256')
                    and obj.get('bmd_source_path')
                    and context.mode in {'EDIT_MESH', 'OBJECT'})

        def execute(self, context):
            obj = context.active_object
            if self.action == 'CLEAR':
                for key in (PIN, CHOICES):
                    if key in obj:
                        del obj[key]
                return {'FINISHED'}
            try:
                self._edit(context, obj)
            except (ValueError, OSError) as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
            return {'FINISHED'}

        def _edit(self, context, obj):
            bm, face = _active(context)
            require(face is not None and self.corner < len(face.loops), 'select an active face and corner')
            require(obj.data.users == 1, 'explicit corner source requires a single-user mesh')
            bm.faces.index_update()
            bm.verts.index_update()
            require(all(mat is not None for mat in obj.data.materials),
                    'explicit corner source needs intact BMD material slots')
            bm_vertices = tuple(v.index for v in face.verts)
            snapshot = bpy.data.meshes.new('.bmd_corner_snapshot')
            copy = bm.copy()
            try:
                # Editing Mesh attributes have no data array. Use the same
                # BMesh -> Mesh conversion as leaving Edit Mode, on a copy.
                for material in obj.data.materials:
                    snapshot.materials.append(material)
                copy.to_mesh(snapshot)
                self._record(obj, snapshot, face.index, bm_vertices)
            finally:
                copy.free()
                bpy.data.meshes.remove(snapshot)

        def _record(self, obj, mesh, index, bm_vertices):
            from ..bmd.geometry import build_mesh_data
            from ..bmd.parser import BMDFile
            from .rebuild import FACE_ID, _identities, _rotation
            from .vertex_delete import _keys

            poly = mesh.polygons[index]
            require(tuple(poly.vertices) == bm_vertices, 'active BMD face order changed; select again')
            face_ids = mesh.attributes.get(FACE_ID)
            require(face_ids is not None and face_ids.domain == 'FACE' and face_ids.data_type == 'INT',
                    'explicit corner source needs fresh-import face provenance')
            bmd = BMDFile(obj['bmd_source_path'])
            source_hash = hashlib.sha256(bmd.data).hexdigest()
            require(source_hash == obj['bmd_source_sha256'], 'original BMD hash differs from the import')
            expected = build_mesh_data(bmd)
            if obj.get('bmd_armature') is not None:
                from ..cad.pose import rest_transforms
                rest = rest_transforms(bmd)
                own = {i: bmd.get_own_positions(node) for i, node in enumerate(bmd.submeshes)
                       if node.has_geometry()}
                expected.vertices = [tuple(a+b for a, b in zip(own[o][p], rest[o][1]))
                                     for o, p in expected.vertex_sources]
            ids = _identities(mesh, expected, face_ids)
            ordinal = face_ids.data[index].value
            require(0 <= ordinal <= len(expected.faces), 'invalid BMD face provenance')
            order = None if not ordinal else _rotation(
                tuple(expected.vertex_sources[v] for v in expected.faces[ordinal-1]),
                tuple(ids.get(v) for v in poly.vertices))
            if self.action == 'PIN':
                require(order is not None, 'pin a corner on a surviving original BMD face')
                face_keys = _keys(mesh, mesh.polygons, 'FACE', ('bmd_submesh', 'bmd_face', 'bmd_triangle'))
                point_keys = _keys(mesh, mesh.vertices, 'POINT', ('bmd_owner', 'bmd_position'))
                require(face_keys[index] == expected.face_sources[ordinal-1]
                        and all(point_keys[v] == ids[v] for v in poly.vertices)
                        and poly.material_index == expected.face_material_indices[ordinal-1],
                        'original BMD corner provenance or material disagrees')
                ref, _ = _decode_ref([ordinal-1, order[self.corner]], expected)
                command = bmd.get_commands(bmd.submeshes[ref.packet])[ref.command]
                require(not command.opaque and len(set(command.indices)) == len(command.indices)
                        and ref.slot < len(command.indices),
                        'opaque or repeated BMD command cannot donate an explicit corner')
                obj[PIN] = json.dumps([source_hash, [ordinal-1, order[self.corner]],
                                       [ref.packet, ref.command, ref.slot]])
                return
            load(obj, source_hash, expected, mesh=mesh)
            rows = _json(obj, CHOICES)[2] if CHOICES in obj else []
            target = [index, self.corner]
            rows = [row for row in rows if row[:2] != target]
            if self.action == 'ASSIGN':
                require(order is None, 'assign only on a new BMD face')
                require(PIN in obj, 'pin an original BMD corner first')
                pin = _json(obj, PIN)
                require(isinstance(pin, list) and len(pin) == 3 and pin[0] == source_hash,
                        'explicit corner source refers to a different BMD')
                ref, material = _decode_ref(pin[1], expected)
                require(pin[2] == [ref.packet, ref.command, ref.slot],
                        'explicit corner physical identity disagrees')
                require(poly.material_index == material, 'explicit corner source crosses BMD materials')
                token = ids.get(poly.vertices[self.corner])
                require(token is None or token == ref.token,
                        'explicit corner source contradicts the retained point identity')
                rows.append(target + [pin[1]])
            if rows:
                obj[CHOICES] = json.dumps([source_hash, _signature(mesh), rows])
            elif CHOICES in obj:
                del obj[CHOICES]


def draw(layout, context):
    from .translations import text
    if not BMDBATTLE_OT_corner_source.poll(context):
        return
    obj = context.active_object
    box = layout.box()
    box.label(text='Explicit BMD corner source')
    box.operator_context = 'EXEC_DEFAULT'
    if PIN in obj:
        try:
            _, _, address = _json(obj, PIN)
            packet, command, slot = map(int, address)
            box.label(text=text('Pinned: packet {packet}, command {command}, lane {slot}', packet=packet, command=command, slot=slot))
        except (ValueError, TypeError):
            box.label(text='Invalid pin — clear and pin again', icon='ERROR')
    if PIN in obj or CHOICES in obj:
        box.operator('bmdbattle.corner_source', text='Clear choices and pin').action = 'CLEAR'
    bm, face = _active(context)
    if face is None:
        box.label(text='In Edit Mode select one active face.')
        return
    bm.verts.index_update()
    bm.faces.index_update()
    assigned = set()
    if CHOICES in obj:
        try:
            _, _, rows = _json(obj, CHOICES)
            assigned = {i for p, i, _ in rows if p == face.index}
        except (ValueError, TypeError):
            box.label(text='Invalid assignment data — clear choices', icon='ERROR')
    for i, vertex in enumerate(face.verts):
        group = box.column(align=True)
        group.label(text=f'{i+1} · V{vertex.index}: ' + ', '.join(f'{x:.3f}' for x in vertex.co),
                    icon='CHECKMARK' if i in assigned else 'NONE')
        row = group.row(align=True)
        for action, label in [('PIN', 'Pin'), ('ASSIGN', 'Assign'), ('REMOVE', 'Remove')]:
            if (action == 'ASSIGN' and PIN not in obj) or (action == 'REMOVE' and CHOICES not in obj):
                continue
            op = row.operator('bmdbattle.corner_source', text=label)
            op.action, op.corner = action, i


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_corner_source)


def unregister():
    if bpy is not None:
        bpy.utils.unregister_class(BMDBATTLE_OT_corner_source)
