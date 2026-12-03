"""Expose repeated BMD records without adding Blender geometry or export inputs."""
import json

from ..bmd.repeated_records import locked_point_message, point_locks, snapshot
from ..bmd.rebuild import zero_s3_repeated_triangle
from .vertex_delete import _f32
from .translations import text


PROPERTY = 'bmd_repeated_records'
SCHEMA = 'bmd_repeated_records_schema'


def attach(obj, mesh_data):
    if mesh_data.repeated_records:
        obj[PROPERTY] = snapshot(mesh_data.repeated_records)
        obj[SCHEMA] = 1
        obj.id_properties_ui(PROPERTY).update(
            description='Read-only BMD provenance; use Repeated BMD Records in the sidebar')


def check_snapshot(obj, records):
    # Legacy .blend imports have neither field. They can still be checked
    # against freshly decoded source bytes; the inspector needs a new import.
    if obj.get(SCHEMA) is not None or obj.get(PROPERTY) is not None:
        if obj.get(SCHEMA) != 1 or not records or obj.get(PROPERTY) != snapshot(records):
            raise ValueError('Repeated BMD record provenance was changed or is missing; reimport the source')


def check_points(mesh, expected, source_to_index, movable=()):
    reference = dict(zip(expected.vertex_sources, expected.vertices))
    for point, command in point_locks(expected.repeated_records).items():
        index = source_to_index.get(point)
        if index is None or (point not in movable and _f32(mesh.vertices[index].co) != _f32(reference[point])):
            raise ValueError(locked_point_message(point, command))


def movement(bmd, mesh, expected, point_indices):
    """Find points not locked by any repeated command and detect new bound moves."""
    if (bmd.corner_encoding, bmd.position_count_mode) != ('i16_uv32', 'direct'):
        return set(), False
    allowed, forbidden, bound_only = set(), set(), set()
    for record in expected.repeated_records:
        node = bmd.submeshes[record.packet]
        word = (None if record.unresolved_spans else
                int.from_bytes(bytes.fromhex(record.s3_hex), 'little'))
        if zero_s3_repeated_triangle(node, record.raw_indices, word, bound=True):
            allowed.update(record.points)
            if not zero_s3_repeated_triangle(node, record.raw_indices, word):
                bound_only.update(record.points)
        else:
            forbidden.update(record.points)
    movable = allowed - forbidden
    tracked = bound_only & movable & point_indices.keys()
    changed = any(source in tracked
        and _f32(mesh.vertices[point_indices[source]].co) != _f32(position)
        for source, position in zip(expected.vertex_sources, expected.vertices))
    return movable, changed


def create_operator(bpy):
    class BMDBATTLE_OT_repeated_records(bpy.types.Operator):
        """Inspect source commands retained as data rather than fictitious faces"""
        bl_idname = 'bmdbattle.repeated_records'
        bl_label = 'Repeated BMD Records'

        record_number: bpy.props.IntProperty(name='Record', min=1, default=1, options={'SKIP_SAVE'})

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return obj is not None and obj.type == 'MESH' and bool(obj.get(PROPERTY))

        def invoke(self, context, _event):
            return context.window_manager.invoke_props_dialog(self, width=650)

        def execute(self, _context):
            return {'FINISHED'}

        def draw(self, context):
            layout = self.layout
            try:
                rows = json.loads(context.active_object[PROPERTY])['records']
                if not rows:
                    raise ValueError
                r = rows[min(self.record_number, len(rows))-1]
            except (AttributeError, KeyError, ValueError, TypeError, IndexError):
                layout.label(text='Invalid BMD provenance. Reimport the original.', icon='ERROR')
                return
            layout.label(text='Source data only — no polygon is created for repeated halves.')
            layout.label(text='UV/RGB patches on visible corners also affect their shared physical slots.')
            layout.prop(self, 'record_number', text=text('Record (1–{last})', last=len(rows)))
            layout.label(text=f'Packet {r["packet"]} ({r["packet_name"]}), command {r["command"]}; '
                              f'repeated halves: {", ".join(map(str, r["halves"]))}')
            layout.label(text=f'Texture: {r["texture"] or "(none)"}')
            layout.label(text=f'Indices @ 0x{r["index_offset"]:X}: {r["raw_indices"]}')
            for i, ((owner, local), uv, rgba) in enumerate(zip(r['points'], r['uv'], r['rgba'])):
                uv_text = ', '.join(f'{v:.7g}' if v is not None else 'nonfinite' for v in uv)
                layout.label(text=f'Corner {i} → owner {owner}, local {local} | UV ({uv_text}) | RGBA {rgba}')
            for stream, label in (('uv', 'UV'), ('rgba', 'RGBA'), ('s3', 'S3')):
                offset = r[stream+'_offset']
                layout.label(text=(f'{label}: unproven window' if offset is None else
                                   f'{label} @ 0x{offset:X}: {r[stream+"_hex"]}'))
            if r['unresolved_spans']:
                layout.label(text='Unproven stream bounds: ' + ', '.join(r['unresolved_spans']), icon='ERROR')

    return BMDBATTLE_OT_repeated_records
