"""Publish one complete, manager-ready directory using the ordinary BMD writer."""
from os import rename
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

import bpy

from ..bmd.authored_static import AuthoredBMD
from ..bmd.parser import BMDFile
from . import export_bmd, mod_project
from .mod_textures import TexturePlan, rewrite_native, selected_image, texture_resource


def build_payload(context, obj, filename):
    plan = TexturePlan(mod_project.game_folder(context, 'res/MODEL/tga'))
    document = export_bmd.source_mesh(context, obj, auto=True, texture_plan=plan)
    data = document.serialize()
    model = BMDFile.from_bytes(filename, data)
    native_refs = {node.texture for node in model.submeshes if node.C0 and node.texture}
    generated = getattr(document, 'texture_atlas', None)
    if generated:
        plan.add(*generated)
    if not isinstance(document, AuthoredBMD):
        by_reference = {}
        used = {face.material_index for face in obj.data.polygons}
        for i in sorted(used):
            slot = obj.material_slots[i].material if i < len(obj.material_slots) else None
            reference = slot.get('bmd_texture_name', '') if slot else ''
            if reference not in native_refs:
                # The existing native atlas writer consumed these materials.
                # It does not accept a replacement for their packed images.
                if slot and slot.bmdbattle_image is not None:
                    raise ValueError(f'{slot.name} : image personnalisée hors du remplacement de paquet natif pris en charge.')
                continue
            binding = plan.binding(slot, reference)
            if by_reference.setdefault(reference, binding) != binding:
                raise ValueError(f'{reference} : plusieurs images pour un même nom natif ; remplacement ambigu.')
        if generated and any(source != target for source, target in by_reference.items()):
            raise ValueError('Le remplacement d’image et la recomposition d’un atlas natif doivent être exportés séparément.')
        data = rewrite_native(model, by_reference, data)
        model = BMDFile.from_bytes(filename, data)
    origin = document.origin if isinstance(document, AuthoredBMD) else getattr(document, 'document', document)
    if origin is not None and origin.source_path.read_bytes() != origin.source_bytes:
        raise ValueError('Le BMD source a changé avant publication.')
    names = {texture_resource(node.texture) for node in model.submeshes if node.C0 and node.texture}
    missing = {name for name in names if name not in plan.dependencies and not plan.game_texture(name)}
    if missing:
        raise ValueError('Textures introuvables : ' + ', '.join(sorted(missing)))
    textures = {name: plan.dependencies[name] for name in sorted(names & plan.dependencies.keys())}
    return document, data, textures


def publish(root, filename, data, textures):
    """Stage/verify all bytes, then publish one complete res tree.

    Staging is on the same volume. Concurrent exporters cannot replace a
    published non-empty res tree, and existing mods are never changed in place.
    """
    with TemporaryDirectory(prefix='.bmdbattle-', dir=root.parent) as stage:
        ready = Path(stage) / 'res'
        model = ready / 'MODEL'
        model.mkdir(parents=True)
        if textures:
            (model / 'tga').mkdir()
        assets = [('tga', name, blob) for name, blob in textures.items()]
        assets.append(('', filename, data))
        for subfolder, name, blob in assets:
            temporary = model / subfolder / name
            temporary.write_bytes(blob)
            if temporary.read_bytes() != blob:
                raise OSError('Les données préparées ne correspondent pas aux données vérifiées.')
        created_root = False
        try:
            root.mkdir()
            created_root = True
        except FileExistsError:
            if root != root.resolve() or not root.is_dir() or any(root.iterdir()):
                raise FileExistsError(f'Le dossier de mod n’est plus vide : {root}') from None
        try:
            rename(ready, root / 'res')
        except OSError:
            if created_root and not any(root.iterdir()):
                root.rmdir()
            raise
    return root / 'res' / 'MODEL' / filename


class BMDBATTLE_OT_export_mod(bpy.types.Operator):
    bl_idname = 'bmdbattle.export_mod'
    bl_label = 'Exporter le dossier de mod'
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return (context.mode == 'OBJECT' and context.active_object is not None
                and context.active_object.type == 'MESH')

    def invoke(self, context, _event):
        return context.window_manager.invoke_props_dialog(self, width=500)

    def draw(self, context):
        layout = self.layout
        layout.prop(context.scene, 'bmdbattle_mod_directory')
        layout.prop(context.scene, 'bmdbattle_mod_target')
        if not context.scene.bmdbattle_mod_target:
            source = self.suggested(context)
            if source:
                layout.label(text=f'Nom proposé : {source}')
        layout.label(text='Le dossier de sortie doit être vide.')
        layout.label(text='Les Actions Blender ne sont pas écrites dans le BMD.')

    @staticmethod
    def suggested(context):
        return Path(context.active_object.get('bmd_source_path', '')).name

    def execute(self, context):
        try:
            root = mod_project.mod_root(context)
            filename = mod_project.target_filename(context.scene.bmdbattle_mod_target or self.suggested(context))
            _, data, textures = build_payload(context, context.active_object, filename)
            dest = publish(root, filename, data, textures)
        except (OSError, RuntimeError, ValueError, struct.error) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        self.report({'INFO'}, f'Mod prêt à ajouter : {dest.name}, {len(textures)} image(s).')
        return {'FINISHED'}


class BMDBATTLE_PT_export_image(bpy.types.Panel):
    bl_idname = 'BMDBATTLE_PT_export_image'
    bl_label = 'Image BMD'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'material'

    @classmethod
    def poll(cls, context):
        return context.material is not None

    def draw(self, context):
        material = context.material
        layout = self.layout
        layout.template_ID(material, 'bmdbattle_image', open='image.open', new='image.new')
        if material.bmdbattle_image is not None:
            layout.operator('bmdbattle.preview_mod_image')
        layout.label(text='Image exportée avec les UV ; le graphe du shader reste dans Blender.')
        if material.bmdbattle_image is None:
            try:
                image = selected_image(material)
            except ValueError:
                layout.label(text='Choisir l’image à exporter parmi celles du matériau.', icon='INFO')
            else:
                if image is not None:
                    layout.label(text=f'Image d’origine : {image.name}')


class BMDBATTLE_OT_preview_mod_image(bpy.types.Operator):
    bl_idname = 'bmdbattle.preview_mod_image'
    bl_label = 'Afficher l’image BMD sur le matériau'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.object
        mat = getattr(context, 'material', None) or (obj.active_material if obj else None)
        return obj is not None and obj.type == 'MESH' and mat is not None and mat.bmdbattle_image is not None

    def execute(self, context):
        material = getattr(context, 'material', None) or context.object.active_material
        material.use_nodes = True
        nodes, links = material.node_tree.nodes, material.node_tree.links
        if material.get('bmd_material_schema') == 2:
            node = nodes.get('Original packed texture (UNorm)')
            if node is not None and node.type == 'TEX_IMAGE':
                node.image = material.bmdbattle_image
                return {'FINISHED'}
        shader = next((node for node in nodes if node.type == 'BSDF_PRINCIPLED'), None)
        prior = nodes.get('Image BMD')
        if (shader is None or any(link.from_node != prior for link in shader.inputs['Base Color'].links)
                or (prior is not None and prior.type != 'TEX_IMAGE')):
            self.report({'WARNING'}, 'Relier l’image dans votre shader ; la couleur de base est déjà pilotée.')
            return {'CANCELLED'}
        texture = prior or nodes.new('ShaderNodeTexImage')
        texture.name = 'Image BMD'
        texture.image = material.bmdbattle_image
        texture.location = (-350, 300)
        links.new(texture.outputs['Color'], shader.inputs['Base Color'])
        if context.object.data.uv_layers.get('BMD_UV') and not texture.inputs['Vector'].is_linked:
            uv = nodes.new('ShaderNodeUVMap')
            uv.uv_map = 'BMD_UV'
            uv.location = (-850, 300)
            mapping = nodes.new('ShaderNodeMapping')
            mapping.inputs['Location'].default_value = (0, 1, 0)
            mapping.inputs['Scale'].default_value = (1, -1, 1)
            mapping.location = (-625, 300)
            links.new(uv.outputs['UV'], mapping.inputs['Vector'])
            links.new(mapping.outputs['Vector'], texture.inputs['Vector'])
        return {'FINISHED'}


CLASSES = (BMDBATTLE_OT_export_mod, BMDBATTLE_OT_preview_mod_image, BMDBATTLE_PT_export_image)


def register():
    bpy.types.Material.bmdbattle_image = bpy.props.PointerProperty(
        name='Image BMD', type=bpy.types.Image, description='Image à publier et référencer dans le BMD')
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    del bpy.types.Material.bmdbattle_image
