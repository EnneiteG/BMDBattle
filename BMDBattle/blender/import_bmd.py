"""Experimental BMD import operator for Blender."""

from pathlib import Path
import hashlib
import json

try:
    import bpy
    from bpy_extras.io_utils import ImportHelper
except ImportError:  # Allows importing this package outside Blender for tests/builds.
    bpy = None
    ImportHelper = object

from ..bmd.geometry import build_mesh_data
from ..bmd.parser import BMDFile
from . import command_inspection, repeated_records
from .uv_values import create_uv_layer
from .model_axes import create_model_root


def create_mesh_object(context, name, mesh_data):
    """Common static/articulated mesh construction with corner and face provenance."""
    mesh = bpy.data.meshes.new(f"{name}_BMDMesh")
    mesh.from_pydata(mesh_data.vertices, [], mesh_data.faces)
    mesh.update()

    obj = bpy.data.objects.new(name, mesh)
    if mesh_data.decode_notes:
        obj['bmd_decode_notes'] = '\n'.join(mesh_data.decode_notes)
    repeated_records.attach(obj, mesh_data)
    context.collection.objects.link(obj)

    for sm_index, sm_name in enumerate(mesh_data.submesh_names):
        vertices = sorted({v for face, source in zip(mesh_data.faces, mesh_data.face_sources)
                           if source[0] == sm_index for v in face})
        if vertices:
            obj.vertex_groups.new(name=sm_name).add(vertices, 1.0, 'REPLACE')
    for name, column in (("bmd_submesh", 0), ("bmd_face", 1), ("bmd_triangle", 2)):
        attribute = mesh.attributes.new(name=name, type='INT', domain='FACE')
        for value, source in zip(attribute.data, mesh_data.face_sources):
            value.value = source[column]
    for name, column in (("bmd_owner", 0), ("bmd_position", 1)):
        attribute = mesh.attributes.new(name=name, type='INT', domain='POINT')
        for value, source in zip(attribute.data, mesh_data.vertex_sources):
            value.value = source[column]
    from .rebuild import add_edit_provenance
    add_edit_provenance(mesh, mesh_data)
    if mesh_data.face_colors:
        color_attribute = mesh.color_attributes.new(name='BMD_Color', type='FLOAT_COLOR', domain='CORNER')
        for polygon, colors in zip(mesh.polygons, mesh_data.face_colors):
            for loop, color in zip(polygon.loop_indices, colors):
                color_attribute.data[loop].color = color

    for material_name, texture_name in zip(mesh_data.material_names, mesh_data.material_textures):
        material = bpy.data.materials.new(material_name)
        material['bmd_texture_name'] = texture_name
        mesh.materials.append(material)

    for polygon, material_index in zip(mesh.polygons, mesh_data.face_material_indices):
        polygon.material_index = material_index

    if mesh_data.face_uvs:
        create_uv_layer(mesh, mesh_data.face_uvs)

    context.view_layer.objects.active = obj
    obj.select_set(True)
    return obj


def import_bmd(context, filepath: str, articulated=False, cad_filepath='',
               global_id=0, cad_block=0, huffman_directory='', texture_directory=''):
    """Import a static BMD or an owner-bound rig with an optional decoded CAD pose."""
    if context.mode != 'OBJECT':
        raise ValueError('Import BMD in Object mode')
    bmd = BMDFile(filepath)
    mesh_data = build_mesh_data(bmd)
    # Accept legacy arguments but never let a remembered False drop a hierarchy.
    articulated = bool(bmd.parent_by_index or any(node.bone_id for node in bmd.submeshes))
    if cad_filepath and not articulated:
        raise ValueError('Cannot apply an external CAD pose to a static BMD')
    from ..bmd.materials import texture_records
    folder = Path(filepath).resolve().parent
    folders = [texture_directory] if texture_directory else [folder / 'tga', folder, folder / Path(filepath).stem]
    if not texture_directory and bpy is not None:
        from .mod_project import game_folder
        if game_model := game_folder(context, 'res/MODEL'):
            folders.extend((game_model / 'tga', game_model / folder.name, game_model / Path(filepath).stem))
    textures = texture_records(mesh_data, folders, adjacent_atlases=folder)
    if articulated:
        from .articulation import prepare_pose, bind_armature, apply_vectors
        from ..cad.pose import rest_transforms
        frame, cad_hash, table_hashes = (None, None, None)
        if cad_filepath:
            frame, cad_hash, table_hashes = prepare_pose(bmd, cad_filepath, global_id, cad_block, huffman_directory)
        rest = rest_transforms(bmd)
        own = {i: bmd.get_own_positions(node) for i, node in enumerate(bmd.submeshes) if node.has_geometry()}
        mesh_data.vertices = [tuple(a+b for a, b in zip(own[owner][local], rest[owner][1]))
                              for owner, local in mesh_data.vertex_sources]
    obj = create_mesh_object(context, Path(filepath).stem, mesh_data)
    obj['bmd_source_path'] = str(Path(filepath).resolve())
    obj['bmd_source_sha256'] = hashlib.sha256(bmd.data).hexdigest()
    from .materials import assign_game_materials
    assign_game_materials(obj, textures)
    warnings = mesh_data.warnings + mesh_data.decode_notes
    for record in textures:
        if 'error' in record:
            warnings.append(f"{record['material']} ({record['bmd_texture_name']}): {record['error']}")
    obj['bmd_import_inventory'] = json.dumps({
        'nodes': [{'name': n.name, 'parent': bmd.parent_by_index.get(i), 'word': n.node_type_bone,
                   'translation': n.bone_pos, 'commands': n.C0, 'texture': n.texture}
                  for i, n in enumerate(bmd.submeshes)],
        'positions': len(mesh_data.vertices), 'triangles': len(mesh_data.faces),
        'omitted_half_faces': sorted(mesh_data.omitted_faces), 'warnings': warnings,
        'texture_folders': list(map(str, folders)),
        'limits': 'External CAD sequences are not in the BMD. Bone tails are display helpers; '
                  'corner RGB is displayed; the fourth byte is not surface alpha. Original packets, '
                  'unused lanes, normals and unknown fields remain in the hash-checked source file.'
    })
    if articulated:
        rig = bind_armature(context, obj, bmd, mesh_data, rest)
        if frame is not None:
            apply_vectors(context, rig, bmd, frame['vectors'], cad_filepath, cad_hash,
                          global_id, cad_block, table_hashes)
        obj.select_set(True)
        context.view_layer.objects.active = obj
    else:
        root = create_model_root(context, obj.name)
        obj.parent = root
        obj['bmd_model_root'] = root
        context.view_layer.update()
    return obj, warnings


if bpy is not None:
    BMDBATTLE_OT_repeated_records = repeated_records.create_operator(bpy)
    BMDBATTLE_OT_source_commands = command_inspection.create_operator(bpy)

    class BMDBATTLE_OT_import_bmd(bpy.types.Operator, ImportHelper):
        """Import Star Wars Jedi Power Battles BMD files."""

        bl_idname = "bmdbattle.import_bmd"
        bl_label = "Import BMDBattle BMD"
        bl_options = {"REGISTER", "UNDO"}

        filename_ext = ".bmd"
        new_collection: bpy.props.BoolProperty(name="Create collection per BMD", default=True,
            description="Place each imported model and its rig in a dedicated collection")
        files: bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement,
                                            options={'HIDDEN', 'SKIP_SAVE'})
        directory: bpy.props.StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})
        filter_glob: bpy.props.StringProperty(default="*.bmd", options={"HIDDEN"})
        articulated: bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
        cad_filepath: bpy.props.StringProperty(name="CAD file", subtype='FILE_PATH', default='')
        huffman_directory: bpy.props.StringProperty(name="Huffman folder", subtype='DIR_PATH', default='',
            description="huffman.opt/.val/.tab; defaults to the CAD file folder")
        global_id: bpy.props.IntProperty(name="CAD globalID", min=0, default=0)
        cad_block: bpy.props.IntProperty(name="Encoded CAD block", min=0, default=0)
        texture_directory: bpy.props.StringProperty(name='Original texture folder', subtype='DIR_PATH', default='',
            description='Optional explicit folder. Remaster uses MODEL/tga TGA files; images are packed')

        def draw(self, context):
            self.layout.prop(self, 'new_collection')
            self.layout.prop(self, 'texture_directory')
            self.layout.prop(self, 'cad_filepath', text='Optional external CAD pose')
            if self.cad_filepath:
                self.layout.prop(self, 'huffman_directory')
                self.layout.prop(self, 'global_id')
                self.layout.prop(self, 'cad_block')

        def invoke(self, context, event):
            from .mod_project import game_folder
            if not self.filepath and (folder := game_folder(context, 'res/MODEL')):
                self.filepath = str(folder) + '/'
            return ImportHelper.invoke(self, context, event)

        def execute(self, context):
            folder = Path(self.directory) if self.directory else Path(self.filepath).parent
            paths = [folder / f.name for f in self.files] or [Path(self.filepath)]
            failures, unavailable = [], []
            for path in paths:
                try:
                    source_collection = context.collection
                    obj, warnings = import_bmd(context, str(path), self.articulated, self.cad_filepath,
                                             self.global_id, self.cad_block, self.huffman_directory, self.texture_directory)
                    if self.new_collection:
                        root = obj.parent or obj
                        collection = bpy.data.collections.new('BMD ' + path.stem)
                        source_collection.children.link(collection)
                        for member in (root, *root.children_recursive):
                            collection.objects.link(member)
                            source_collection.objects.unlink(member)
                except Exception as exc:
                    failures.append(f"{path.name}: {exc}")
                    continue
                for warning in sorted(set(warnings)):
                    self.report({"WARNING"}, f"{path.name}: {warning}")
                unavailable.extend(record['bmd_texture_name'] for record in
                                   json.loads(obj['bmd_original_textures_json'])
                                   if record.get('error') and record['bmd_texture_name'])
            count = len(paths) - len(failures)
            for message in failures:
                self.report({"WARNING"} if count else {"ERROR"}, message)
            if not count:
                return {"CANCELLED"}
            message = f"Imported {count}/{len(paths)} BMD files"
            if unavailable:
                message += "; image unavailable: " + ', '.join(dict.fromkeys(unavailable))
            self.report({"WARNING"} if failures or unavailable else {"INFO"}, message)
            return {"FINISHED"}
else:
    BMDBATTLE_OT_import_bmd = None
    BMDBATTLE_OT_repeated_records = None
    BMDBATTLE_OT_source_commands = None


def menu_func_import(self, _context):
    self.layout.operator(BMDBATTLE_OT_import_bmd.bl_idname, text="BMDBattle BMD (.bmd)")


classes = tuple(cls for cls in (BMDBATTLE_OT_import_bmd, BMDBATTLE_OT_repeated_records,
                               BMDBATTLE_OT_source_commands) if cls is not None)


def register():
    if bpy is None:
        return
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)


def unregister():
    if bpy is None:
        return
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
