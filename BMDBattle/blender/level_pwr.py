"""Edit existing PWR records as local-space Empty positions inside a level overlay."""
import hashlib
import math
from pathlib import Path
import struct
from . import export_scope

try:
    import bpy
    from bpy_extras.io_utils import ImportHelper, ExportHelper
except ImportError:
    bpy = None

RECORD = struct.Struct('<IhhhH')
MODELS = {0: 'health_1', 1: 'health_2', 2: 'force_1', 3: 'force_2',
          4: 'stuff', 5: 'check', 7: 'points_1', 8: 'points_2',
          9: 'saber_b', 10: 'saber_g', 11: 'random', 12: 'uber',
          14: 'g_art', 15: 'chal', 16: 'life'}
NAMES = ('HEAL', 'HEAL+', 'FORCE', 'FORCE+', 'ITEM', 'CHECK POINT', '6',
         'POINTS!', 'POINTS!!', 'AMP', 'EXTENDER', 'RANDOM', 'ULTIMATE', '13',
         'ARTIFACT', 'CHALLENGE', 'LIFE')


def records(data):
    if not data or len(data) % RECORD.size:
        raise ValueError('Expected complete 12-byte PWR records')
    return list(RECORD.iter_unpack(data))


def encode(data, positions, scale):
    result = bytearray(data)
    if len(positions) != len(records(data)) or not math.isfinite(scale) or scale <= 0:
        raise ValueError('Invalid marker count or scale')
    for i, (bx, by, bz) in enumerate(positions):
        values = (-bx / scale, bz / scale, by / scale)
        if not all(math.isfinite(v) and -32768 <= round(v) <= 32767 for v in values):
            raise ValueError(f'Position {i} outside signed 16-bit range')
        struct.pack_into('<hhh', result, i * RECORD.size + 4, *(round(v) for v in values))
    return bytes(result)


if bpy is not None:
    def preview_mesh(path, scale):
        from ..bmd.geometry import build_mesh_data
        from ..bmd.parser import BMDFile
        data = build_mesh_data(BMDFile(str(path)))
        if not data.faces:
            raise ValueError('No visible geometry')
        mesh = bpy.data.meshes.new(path.stem)
        # Undo the parser's display normalization, then apply the PWR basis.
        s = 511 * scale
        mesh.from_pydata([(-x*s, z*s, y*s) for x,y,z in data.vertices], [], data.faces)
        mesh.update()
        folder = path.parent / 'tga'
        if folder.is_dir() and data.face_uvs:
            from ..bmd.materials import resolve_textures
            from .materials import create_game_material
            from .uv_values import create_uv_layer
            try:
                textures = resolve_textures(data, folder)
            except ValueError:
                return mesh  # Keep a geometry preview for incomplete asset folders.
            for record in textures:
                mesh.materials.append(create_game_material(record))
            create_uv_layer(mesh, data.face_uvs)
            colors = mesh.color_attributes.new(name='BMD_Color', type='FLOAT_COLOR', domain='CORNER')
            for i, poly in enumerate(mesh.polygons):
                poly.material_index = data.face_material_indices[i]
                for j, loop in enumerate(poly.loop_indices):
                    if data.face_colors:
                        colors.data[loop].color = data.face_colors[i][j]
        return mesh

    def attach_preview(marker, mesh, kind):
        obj = bpy.data.objects.new(mesh.name + ' (preview)', mesh)
        marker.users_collection[0].objects.link(obj)
        obj.parent = marker
        if kind == 4 and marker.parent.get('pwr_frame') == 'FED':
            obj.scale = (0.5,) * 3
        obj['pwr_preview'] = True
        obj.hide_select = True

    class AssignPreview(bpy.types.Operator, ImportHelper):
        bl_idname = 'bmdbattle.assign_pwr_preview'
        bl_label = 'Set BMD preview for this power-up type'
        bl_options = {'REGISTER', 'UNDO'}
        filename_ext = '.bmd'
        filter_glob: bpy.props.StringProperty(default='*.bmd', options={'HIDDEN'})

        @classmethod
        def poll(cls, context):
            obj = context.active_object
            return obj and 'pwr_index' in obj and obj.parent and 'pwr_source' in obj.parent

        def execute(self, context):
            marker = context.active_object
            root = marker.parent
            try:
                data = Path(root['pwr_source']).read_bytes()
                if hashlib.sha256(data).hexdigest() != root['pwr_digest']:
                    raise ValueError('The source PWR changed')
                rows = records(data)
                kind = rows[marker['pwr_index']][-1]
                peers = [m for m in root.children if rows[m['pwr_index']][-1] == kind]
                mesh = preview_mesh(Path(bpy.path.abspath(self.filepath)), root['pwr_scale'])
            except Exception as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            for m in peers:
                for child in list(m.children):
                    if child.get('pwr_preview'):
                        old = child.data
                        bpy.data.objects.remove(child, do_unlink=True)
                        if not old.users:
                            bpy.data.meshes.remove(old)
                attach_preview(m, mesh, kind)
            return {'FINISHED'}

    class ImportPWR(bpy.types.Operator, ImportHelper):
        bl_idname = 'bmdbattle.import_pwr'
        bl_label = 'Import level power-ups'
        bl_options = {'REGISTER', 'UNDO'}
        filename_ext = '.pwr'
        previews: bpy.props.BoolProperty(name='Show BMD previews', default=True)
        model_directory: bpy.props.StringProperty(name='MODEL folder (optional)', subtype='DIR_PATH')
        filter_glob: bpy.props.StringProperty(default='*.pwr', options={'HIDDEN'})
        display_frame: bpy.props.EnumProperty(name='Level reference frame', items=(
            ('AUTO', 'Automatic', 'Use calibrated placement for fed.pwr'),
            ('FED', 'FED', 'Use the measured FED frame, including for a renamed PWR'),
            ('LEGACY', 'Uncalibrated', 'Use the original display frame')), default='AUTO')
        unit_scale: bpy.props.FloatProperty(name='Scale override (0 = automatic)',
                                            default=0, min=0, precision=6)

        def invoke(self, context, event):
            from .mod_project import game_folder
            if not self.filepath and (folder := game_folder(context, 'res/level/powerups')):
                self.filepath = str(folder) + '/'
            return ImportHelper.invoke(self, context, event)

        def execute(self, context):
            try:
                path = Path(bpy.path.abspath(self.filepath)).resolve(strict=True)
                data = path.read_bytes()
                rows = records(data)
            except (OSError, ValueError) as e:
                self.report({'ERROR'}, str(e))
                return {'CANCELLED'}
            coll = bpy.data.collections.new('PWR ' + path.stem)
            context.scene.collection.children.link(coll)
            root = bpy.data.objects.new('PWR ' + path.stem, None)
            coll.objects.link(root)
            root['pwr_source'] = str(path)
            root['pwr_digest'] = hashlib.sha256(data).hexdigest()
            fed = self.display_frame == 'FED' or (self.display_frame == 'AUTO' and path.stem.casefold() == 'fed')
            scale = self.unit_scale or (0.0254/256 if fed else 0.0001)
            root['pwr_scale'] = scale
            root['pwr_frame'] = 'FED' if fed else 'LEGACY'
            if fed:
                # Only the display origin moves; the writer uses marker.matrix_local.
                root.location = (256*scale, -256*scale, 0)
            root.empty_display_size = scale * 100
            folder = (Path(bpy.path.abspath(self.model_directory)) if self.model_directory else
                      next((p/'MODEL' for p in path.parents if p.name.lower() == 'res'), path.parent))
            meshes = {}
            for i, (_, x, y, z, kind) in enumerate(rows):
                name = NAMES[kind] if kind < len(NAMES) else str(kind)
                obj = bpy.data.objects.new(f'{i:03d} {name}', None)
                coll.objects.link(obj)
                obj.parent = root
                obj['pwr_index'] = i
                obj.location = (-x*scale, z*scale, y*scale)
                obj.empty_display_type = 'SPHERE'
                obj.empty_display_size = scale * 48
                obj.show_in_front = True
                obj.lock_rotation = obj.lock_scale = (True, True, True)
                if self.previews:
                    if kind not in meshes:
                        meshes[kind] = None
                        if kind in MODELS:
                            try:
                                meshes[kind] = preview_mesh(folder/(MODELS[kind]+'.bmd'), scale)
                            except Exception as exc:
                                self.report({'WARNING'}, f'{name}: {exc}')
                    if meshes[kind] is not None:
                        attach_preview(obj, meshes[kind], kind)
            bpy.ops.object.select_all(action='DESELECT')
            root.select_set(True)
            context.view_layer.objects.active = root
            return {'FINISHED'}


    class ExportPWR(bpy.types.Operator, ExportHelper):
        bl_idname = 'bmdbattle.export_pwr'
        bl_label = 'Export edited power-up positions'
        filename_ext = '.pwr'
        to_mod: bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
        filter_glob: bpy.props.StringProperty(default='*.pwr', options={'HIDDEN'})

        @classmethod
        def poll(cls, context):
            return any('pwr_source' in o or (o.parent and 'pwr_source' in o.parent)
                       for o in export_scope.objects(context))

        def draw(self,context):
            self.layout.prop(context.scene,'bmdbattle_export_scope',text='Export')

        def invoke(self, context, event):
            if self.to_mod:
                return context.window_manager.invoke_props_dialog(self)
            return ExportHelper.invoke(self, context, event)

        def execute(self, context):
            try:
                scoped=set(export_scope.objects(context))
                roots={o if 'pwr_source' in o else o.parent for o in scoped
                       if 'pwr_source' in o or (o.parent and 'pwr_source' in o.parent)}
                if len(roots)!=1:raise ValueError('Choose markers from one PWR file per export')
                root=roots.pop()
                data = Path(root['pwr_source']).read_bytes()
                if hashlib.sha256(data).hexdigest() != root['pwr_digest']:
                    raise ValueError('The imported source changed; reimport the level PWR')
                rows=records(data)
                positions = [None] * len(rows)
                whole=root in scoped and context.scene.bmdbattle_export_scope!='VISIBLE'
                for obj in root.children:
                    i = obj.get('pwr_index')
                    if obj.type != 'EMPTY' or type(i) != int or not 0 <= i < len(positions) or positions[i] is not None:
                        raise ValueError('Unexpected or duplicate marker; move existing empties only')
                    if whole or obj in scoped:
                        positions[i] = obj.matrix_local.translation
                    else:
                        _,x,y,z,_=rows[i]
                        s=root['pwr_scale']
                        positions[i]=(-x*s,z*s,y*s)
                if None in positions:
                    raise ValueError('Missing marker; move existing empties only')
                result = encode(data, positions, root['pwr_scale'])
                if self.to_mod:
                    from . import mod_project
                    source = Path(root['pwr_source'])
                    name = mod_project.game_basename(source.stem) + '.pwr'
                    with mod_project.staged_resources(mod_project.mod_root(context)) as res:
                        folder = res / 'level' / 'powerups'
                        folder.mkdir(parents=True)
                        (folder / name).write_bytes(result)
                    return {'FINISHED'}
                out = Path(bpy.path.abspath(self.filepath)).resolve()
                if out.suffix.lower() != '.pwr' or any(p.lower() in {
                        'elements du jeu', 'elements renderdoc', 'bmd_samples', 'retours'} for p in out.parts):
                    raise ValueError('Choose a new .pwr file outside reference directories')
                with out.open('xb') as stream:
                    stream.write(result)
            except (KeyError, OSError, ValueError) as e:
                self.report({'ERROR'}, str(e))
                return {'CANCELLED'}
            return {'FINISHED'}


def menu_import(self, context):
    self.layout.operator('bmdbattle.import_pwr', text='BMDBattle power-ups (.pwr)')


def menu_export(self, context):
    self.layout.operator('bmdbattle.export_pwr', text='BMDBattle power-ups (.pwr)')


def register():
    if bpy is not None:
        for cls in (ImportPWR, ExportPWR, AssignPreview):
            bpy.utils.register_class(cls)
        bpy.types.TOPBAR_MT_file_import.append(menu_import)
        bpy.types.TOPBAR_MT_file_export.append(menu_export)


def unregister():
    if bpy is not None:
        bpy.types.TOPBAR_MT_file_export.remove(menu_export)
        bpy.types.TOPBAR_MT_file_import.remove(menu_import)
        for cls in (AssignPreview, ExportPWR, ImportPWR):
            bpy.utils.unregister_class(cls)
