"""Author new geometry around the pivots and binary roles of a reference BMD."""
import hashlib
from pathlib import Path

from ..bmd.parser import BMDFile
from ..bmd.rebuild import ORDINARY
from ..cad.pose import rest_transforms
from .articulation import create_armature

SCHEMA = 'bmd_reference_rig_schema'
LIMITATION = ('Géométrie neuve, armature de référence. Le BMD donneur ne fournit ni faces, '
              'ni matériaux, ni commandes opaques, ni collision, ni animation Blender.')


def extract(context, filepath):
    bmd = BMDFile.read_hierarchy(filepath)
    if (len(bmd.submeshes) < 2 or len(bmd.submeshes) > 4096
            or 0 in bmd.parent_by_index or bmd.submeshes[0].node_type_bone != ORDINARY
            or any(i not in bmd.parent_by_index for i in range(1, len(bmd.submeshes)))
            or any(n.bone_id == 0 or n.node_type not in (1, 2, 8) for n in bmd.submeshes[1:])):
        raise ValueError('Hiérarchie hors du profil rigide pris en charge (racine ID0 unique et rôles 1/2/8).')
    if tuple(bmd.node_order()) != tuple(range(len(bmd.submeshes))):
        raise ValueError("Ordre natif hors du profil pris en charge ; aucune renumérotation n’est appliquée.")
    if any(not n.name.isascii() for n in bmd.submeshes):
        raise ValueError('Le nom natif d’un os ne peut pas être encodé en ASCII.')
    rig = create_armature(context, Path(filepath).stem, bmd, rest_transforms(bmd))
    for bone in rig.data.bones:
        index = bone['bmd_submesh']
        bone['bmd_native_name'] = bmd.submeshes[index].name
        bone['bmd_native_parent'] = bmd.parent_by_index.get(index, -1)
    rig[SCHEMA] = 1
    rig['bmd_reference_file'] = Path(filepath).name
    rig['bmd_reference_table_sha256'] = hashlib.sha256(bmd.data).hexdigest()
    rig['bmd_reference_node_count'] = len(bmd.submeshes)
    rig['bmd_reference_scope'] = LIMITATION
    return rig


def selected_pair(context):
    selection = context.selected_objects
    if len(selection) != 2:
        return None
    meshes = [obj for obj in selection if obj.type == 'MESH']
    rigs = [obj for obj in selection if obj.type == 'ARMATURE' and obj.get(SCHEMA) == 1]
    return (meshes[0], rigs[0]) if len(meshes) == len(rigs) == 1 else None


try:
    import bpy
    from bpy_extras.io_utils import ImportHelper
except ImportError:
    bpy = None

if bpy is not None:
    class BMDBATTLE_OT_reference_armature(bpy.types.Operator, ImportHelper):
        bl_idname = 'bmdbattle.reference_armature'
        bl_label = 'Create armature from reference BMD…'
        bl_description = 'Read the hierarchy and pivots from a BMD without copying its geometry'
        bl_options = {'REGISTER', 'UNDO'}
        filename_ext = '.bmd'
        filter_glob: bpy.props.StringProperty(default='*.bmd', options={'HIDDEN'})

        @classmethod
        def poll(cls, context):
            return context.mode == 'OBJECT'

        def execute(self, context):
            try:
                extract(context, self.filepath)
            except (OSError, ValueError, RecursionError) as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
            self.report({'INFO'}, 'Created a reference armature without copying geometry.')
            return {'FINISHED'}

    class BMDBATTLE_OT_prepare_reference_mesh(bpy.types.Operator):
        bl_idname = 'bmdbattle.prepare_reference_mesh'
        bl_label = 'Bind mesh to reference armature'
        bl_description = 'Select a new mesh and its reference armature. Create groups without assigning weights'
        bl_options = {'REGISTER', 'UNDO'}

        @classmethod
        def poll(cls, context):
            return context.mode == 'OBJECT' and selected_pair(context) is not None

        def execute(self, context):
            mesh, rig = selected_pair(context)
            if (mesh.modifiers or mesh.data.shape_keys or mesh.get('bmd_source_path')
                    or (mesh.parent and mesh.parent.type == 'ARMATURE')):
                self.report({'ERROR'}, 'Choose a new mesh without an existing rig, modifiers or shape keys.')
                return {'CANCELLED'}
            modifier = mesh.modifiers.new('BMD Reference', 'ARMATURE')
            modifier.object = rig
            for bone in rig.data.bones:
                if mesh.vertex_groups.get(bone.name) is None:
                    mesh.vertex_groups.new(name=bone.name)
            self.report({'INFO'}, 'Groups created. Assign each vertex to one bone with weight 1.')
            return {'FINISHED'}


def register():
    if bpy is not None:
        bpy.utils.register_class(BMDBATTLE_OT_reference_armature)
        bpy.utils.register_class(BMDBATTLE_OT_prepare_reference_mesh)


def unregister():
    if bpy is not None:
        bpy.utils.unregister_class(BMDBATTLE_OT_prepare_reference_mesh)
        bpy.utils.unregister_class(BMDBATTLE_OT_reference_armature)
