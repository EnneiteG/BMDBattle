"""Inspect the authenticated original, independent of current mesh edits."""
from hashlib import sha256
from pathlib import Path

from ..bmd.command_inspection import CommandInspection
from ..bmd.parser import BMDFile
from .translations import text


def source_inspection(obj):
    path = Path(obj['bmd_source_path'])
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != obj['bmd_source_sha256']:
        raise ValueError('BMD source changed; reimport the original.')
    return CommandInspection(BMDFile.from_bytes(path, raw))


def create_operator(bpy):
    class BMDBATTLE_OT_source_commands(bpy.types.Operator):
        """Inspect source BMD bytes; does not change the mesh or export data"""
        bl_idname = 'bmdbattle.source_commands'
        bl_label = 'BMD Source Commands'

        packet: bpy.props.IntProperty(name='Packet', min=0, options={'SKIP_SAVE'})
        command: bpy.props.IntProperty(name='Command', min=0, options={'SKIP_SAVE'})

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return bool(obj and obj.type == 'MESH' and obj.get('bmd_source_path')
                        and obj.get('bmd_source_sha256'))

        def invoke(self, context, _event):
            try:
                self.inspection = source_inspection(context.active_object)
            except (KeyError, OSError, ValueError) as exc:
                self.report({'ERROR'}, f'Cannot inspect BMD source: {exc}')
                return {'CANCELLED'}
            return context.window_manager.invoke_props_dialog(self, width=710)

        def execute(self, _context):
            return {'FINISHED'}

        def draw(self, _context):
            draw_command(self.layout, self.inspection, self)

    return BMDBATTLE_OT_source_commands


def draw_command(layout, inspection, selector):
    nodes = inspection.bmd.submeshes
    layout.label(text='Original source, not current mesh. Packet and command are zero-based.')
    layout.prop(selector, 'packet', text=text('Packet (0–{last})', last=len(nodes)-1))
    if selector.packet >= len(nodes):
        return
    node = nodes[selector.packet]
    layout.label(text=f'{node.name} | {node.texture or "(no texture)"} | C0={node.C0}')
    if not node.C0:
        return
    layout.prop(selector, 'command', text=text('Command (0–{last})', last=node.C0-1))
    tail = inspection.bmd.stream_spans.get(node.sect3_off, 0) - 4*node.C0
    if tail > 0:
        layout.label(text=text('{tail} bytes after the C0 words to the next anchor; meaning unproven.', tail=tail))
    if selector.command >= node.C0:
        return
    r = next(row for row in inspection.packet(selector.packet) if row['command'] == selector.command)
    layout.label(text=text('Raw indices: {indices}', indices=r['raw_indices']))
    if r['opaque']:
        layout.label(text='Physically short: raw UV/RGBA known; owners and purpose unknown.', icon='INFO')
    else:
        for i, (owner, uv, rgba) in enumerate(zip(r['owners'], r['uv'], r['rgba'])):
            uv_text = ', '.join(f'{v:.7g}' if v is not None else 'nonfinite' for v in uv)
            if r['spans']['UV'][2] != 'bounded':
                uv_text += '; unproven'
            if r['spans']['RGBA'][2] != 'bounded':
                rgba = f'{rgba}; unproven'
            layout.label(text=f'Corner {i} | owner:local {owner} | UV ({uv_text}) | RGBA {rgba}')
        if None in r['owners']:
            layout.label(text='Outside decoded position pool: no polygon emitted.', icon='ERROR')
        else:
            halves = ((0, 1, 2), (2, 1, 3)) if len(r['owners']) == 4 else ((0, 1, 2),)
            repeated = [str(i) for i, half in enumerate(halves) if len({r['owners'][k] for k in half}) != 3]
            if repeated:
                layout.label(text='Repeated owner:local in halves ' + ', '.join(repeated)
                             + ' — no polygon for those halves.', icon='INFO')
    for role, (offset, raw, status) in r['spans'].items():
        label = 'S3 word at ordinal (not a mesh normal)' if role == 'S3' else role
        location = '' if offset is None else f' @ 0x{offset:X}'
        layout.label(text=f'{label}{location}: {status}')
        if raw:
            layout.label(text=raw)
