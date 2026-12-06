"""Guarded BMD creation, re-export and read-only preflight.

The base mesh, raw corner attributes, source ownership and rigid binding must
match the original. CAD animation and outer placement remain separate data.
Consumers: docs/BMD_WRITER.md and docs/BMD_POSITION_TEST.md. Positions mode
quantizes base-mesh edits and requires unchanged geometric normal directions.
Blender custom loop normals/smoothing are not the traced BMD section3 collision
words, and are refused rather than silently accepted/discarded. BMD_NORMAL_EXPORT.md.
UV/RGB mode is separate from position edits: one physical command corner must
have identical Blender-loop copies; raw fourth color bytes stay opaque.
Consumer: docs/BMD_ATTRIBUTE_EXPORT.md.
"""

from pathlib import Path
from os import link
from tempfile import TemporaryDirectory
import re
import struct
import math
import textwrap

try:
    import bpy
    from bpy_extras.io_utils import ExportHelper
except ImportError:
    bpy = None
    ExportHelper = object

from ..bmd.geometry import build_mesh_data
from ..bmd import authored_articulated as authored_rig_bmd
from ..bmd.authored_static import AuthoredBMD, is_authored
from ..bmd.writer import BMDDocument
from ..bmd.combined import CombinedPatch
from ..bmd.vertex_delete import VertexDeletion
from ..bmd.rebuild import Reconstruction
from ..bmd.grouped_rebuild import GroupedReconstruction
from ..bmd.repeated_records import hidden_corners
from . import authored_articulated, authored_static, corner_source, export_scope, fed_lock, rebuild, repeated_records, s3_choice, vertex_delete
from .uv_values import game_uv, same_uv
from . import texture_atlas

EXPORT_MODES=(
    ('NO_CHANGES','No Changes','Byte-identical original after checking the imported source mesh'),
    ('POSITIONS','Positions (bounded)','Quantized base positions; original streams retained, ID0/normal-changing edits refused'),
    ('UV_RGB','UV / RGB (bounded)','Converted/direct physical corner UV float32 and RGB bytes only; geometry/alpha/aliases unchanged'))


def _float32(values):
    return tuple(struct.unpack('<f', struct.pack('<f', value))[0] for value in values)


def normal_edit_guard(mesh):
    """No implicit loop/smooth-normal to collision-word conversion or cleanup."""
    if mesh.has_custom_normals:
        raise ValueError('Custom Blender normals are not BMD section3 collision words; normal export is unsupported')
    if any(p.use_smooth for p in mesh.polygons):
        raise ValueError('Blender face smoothing is not BMD section3 collision data; shading edits cannot be exported')


def attribute_loop_request(requests,key,uv,rgba,*,source_uv=None):
    """Merge exact loop copies, then explicitly quantize only RGB to bytes."""
    if len(uv)!=2:
        raise ValueError('UV edits require two finite float32 values')
    keep_uv = source_uv is not None and same_uv(uv, source_uv)
    if not keep_uv and any(not math.isfinite(v) for v in uv):
        raise ValueError('UV edits require two finite float32 values')
    if len(rgba)!=4 or any(not math.isfinite(v) for v in rgba) or rgba[3]!=1:
        raise ValueError('BMD surface-color alpha editing is unsupported; keep Blender alpha1')
    if any(not 0<=v<=1 for v in rgba[:3]):
        raise ValueError('RGB components must be in[0,1]; no clamping or gamma conversion')
    try:signature=struct.pack('<5f',*uv,*rgba[:3])
    except (OverflowError,struct.error):raise ValueError('UV exceeds finite float32 range; no clamping') from None
    if not keep_uv and any(not math.isfinite(v) for v in struct.unpack('<2f',signature[:8])):
        raise ValueError('UV exceeds finite float32 range; no clamping')
    if key in requests and requests[key]['signature']!=signature:
        raise ValueError('Conflicting Blender loop copies for one physical command corner; no seam fallback or averaging')
    rgb=tuple(math.floor(v*255+.5) for v in rgba[:3])
    requests[key]={'signature':signature,'uv':tuple(uv),'rgb':rgb,'requested_rgb':tuple(rgba[:3]),
        'max_rgb_quantization_error':max(abs(a-b/255) for a,b in zip(rgba[:3],rgb))}


def has_source(obj):
    return any(obj.get(key) for key in ('bmd_source_path', 'bmd_source_sha256', 'bmd_armature', fed_lock.EDITED))


def can_rebuild_static(obj):
    return (obj is not None and obj.type == 'MESH' and bool(obj.get('bmd_source_path'))
            and not obj.get('bmd_armature') and not obj.modifiers and not obj.data.shape_keys)


def source_mesh(context, obj, positions=False, attributes=False, auto=False, *, texture_plan=None,
                rebuild_static=False):
    """Check unevaluated source data; an active CAD Action is not baked to BMD."""
    if context.mode != 'OBJECT' or obj is None:
        raise ValueError('Select a mesh in Object mode')
    if rebuild_static and (not auto or not can_rebuild_static(obj)):
        raise ValueError('Static rebuild requires one imported, unrigged mesh without modifiers or shape keys')
    if obj.type == 'MESH' and auto and not has_source(obj):
        if any(m.type == 'ARMATURE' for m in obj.modifiers):
            normal_edit_guard(obj.data)
            return authored_articulated.build(obj, attribute_loop_request, texture_plan=texture_plan)
        if obj.modifiers or obj.data.shape_keys or obj.parent and obj.parent.type == 'ARMATURE':
            raise ValueError('Static BMD requires an unrigged mesh without modifiers or shape keys')
        normal_edit_guard(obj.data)
        return authored_static.build(obj, attribute_loop_request, texture_plan=texture_plan)
    if positions and attributes:raise ValueError('Position and UV/RGB patches are separate bounded profiles; combined edits are unsupported')
    if auto:
        positions = attributes = True
    rig = obj.get('bmd_armature') if obj.type == 'MESH' else None
    source_path = obj.get('bmd_source_path') or (rig.get('bmd_source_path') if rig else None)
    source_hash = obj.get('bmd_source_sha256') or (rig.get('bmd_source_sha256') if rig else None)
    if obj.type != 'MESH' or not source_path or not source_hash:
        raise ValueError('Select an imported BMDBattle mesh with source provenance')
    document = BMDDocument.read(source_path)
    if document.source_sha256 != source_hash:
        raise ValueError('Original BMD hash differs from the imported source')
    from ..bmd.parser import BMDFile
    bmd = BMDFile.from_bytes(document.source_path, document.source_bytes)
    if rebuild_static:
        # This is an explicit replacement, not a reconstruction of native records.
        # Check the source hierarchy too, so unlinking a rig cannot flatten it by mistake.
        if bmd.parent_by_index or any(node.bone_id for node in bmd.submeshes):
            raise ValueError('An articulated source cannot be rebuilt as a static mesh')
        normal_edit_guard(obj.data)
        return authored_static.build(obj, attribute_loop_request, origin=document, texture_plan=texture_plan)
    if auto and rig is not None and not obj.get(fed_lock.EDITED) and authored_rig_bmd.is_authored(bmd):
        normal_edit_guard(obj.data)
        return authored_articulated.build(obj, attribute_loop_request, bmd=bmd, origin=document,
                                          texture_plan=texture_plan)
    expected = build_mesh_data(bmd)
    repeated_records.check_snapshot(obj, expected.repeated_records)
    pivots, groups = None, None
    if rig is not None:
        from ..cad.pose import rest_transforms
        from .articulation import bone_name
        from .bone_basis import rest_basis
        if rig.type != 'ARMATURE' or rig.get('bmd_rig_schema') != 1 or rig.get('bmd_source_sha256') != document.source_sha256:
            raise ValueError('Armature source differs from the imported mesh')
        rest = rest_transforms(bmd)
        own = {i: bmd.get_own_positions(node) for i, node in enumerate(bmd.submeshes) if node.has_geometry()}
        expected.vertices = [tuple(a+b for a, b in zip(own[owner][local], rest[owner][1]))
                             for owner, local in expected.vertex_sources]
        if len(rig.data.bones) != len(bmd.submeshes):
            raise ValueError('Edited BMD bone hierarchy is outside no-change export')
        pivots = {i: pos for i, (_, pos) in rest.items()}
        groups = {}
        for index, node in enumerate(bmd.submeshes):
            name = bone_name(index, node)
            bone = rig.data.bones.get(name)
            parent = bmd.parent_by_index.get(index)
            if (bone is None or tuple(bone.head_local) != _float32(rest[index][1])
                    or (bone.parent.name if bone.parent else None) != (bone_name(parent, bmd.submeshes[parent]) if parent is not None else None)):
                raise ValueError('Edited BMD rest hierarchy is outside no-change export')
            rest_basis(rig, bone, fixed=True)
            group = obj.vertex_groups.get(name)
            if group:
                groups[index] = group.index
    allowed = [m for m in obj.modifiers if rig is not None and m.name == 'BMD_SourceOwner' and m.type == 'ARMATURE'
               and m.object == rig and m.use_vertex_groups and not m.use_bone_envelopes and not m.use_deform_preserve_volume]
    if len(obj.modifiers) != len(allowed) or (rig is not None and len(allowed) != 1) or obj.data.shape_keys:
        raise ValueError('Additional modifiers or shape keys are outside no-change BMD export')
    mesh = obj.data
    normal_edit_guard(mesh)
    if groups is not None:
        bone_names = {index: obj.vertex_groups[index].name for index in groups.values()}
        used = {loop.vertex_index for loop in mesh.loops}
        incompatible = []
        for vertex in mesh.vertices:
            if vertex.index not in used:
                continue
            influences = [(bone_names[g.group], g.weight) for g in vertex.groups
                          if g.group in bone_names and g.weight > 0]
            if len(influences) > 1:
                details = ', '.join(f'{name}={weight:.8g}' for name, weight in influences)
                incompatible.append(f'{vertex.index} ({details})')
        if incompatible:
            raise ValueError('Multiple bone influences on mesh vertices: ' + '; '.join(incompatible))

    def rebuild_export(*, extended_growth=False):
        return rebuild.prepare_export(obj, bmd, document, expected, attribute_loop_request,
                                      pivots=pivots, groups=groups, extended_growth=extended_growth)

    def try_surface():
        from . import rigid_patch, surface_transport
        try:
            return surface_transport.build(obj,bmd,document,expected,groups,attribute_loop_request)
        except surface_transport.MixedNormalRefusal:
            raise
        except ValueError:
            return rigid_patch.build(obj,bmd,document,expected,groups,attribute_loop_request,
                                     local_surface=True)

    def rebuild_or_surface():
        try:
            return rebuild_export()
        except ValueError as original:
            if rig is not None:
                from .surface_transport import MixedNormalRefusal
                try:
                    return try_surface()
                except MixedNormalRefusal:
                    raise
                except ValueError:
                    pass
            raise original

    legacy_refusal = None
    if s3_choice.CHOICES in obj:
        if not auto or obj.get(fed_lock.EDITED):
            raise ValueError('Local S3 choices require ordinary Automatic Export BMD')
        return rebuild_export()
    if corner_source.CHOICES in obj or rebuild.face_material.CHOICES in obj:
        if not auto or obj.get(fed_lock.EDITED):
            if rebuild.face_material.CHOICES in obj:
                raise ValueError('Explicit face material choices require ordinary Automatic Export BMD')
            raise ValueError('Explicit corner choices require ordinary Automatic Export BMD')
        return rebuild_export()
    if auto and rig is None and not obj.get(fed_lock.EDITED) and is_authored(bmd):
        return authored_static.build(obj, attribute_loop_request, origin=document, texture_plan=texture_plan)
    if (auto and bmd.position_count_mode != 'triplet_groups'
            and len(mesh.vertices) == len(expected.vertices)-1 and not obj.get(fed_lock.EDITED)):
        try:
            patch = vertex_delete.prepare_export(obj, bmd, document, expected)
            rebuild.point_codes.checked(mesh, expected, mesh.attributes.get(rebuild.FACE_ID))
            return patch
        except ValueError as error:
            legacy_refusal = str(error)
    if auto and obj.get(fed_lock.EDITED):
        return fed_lock.prepare_export(context, obj, bmd, document)
    if auto and (legacy_refusal or rebuild.differs(mesh, expected)):
        if not mesh.attributes.get(rebuild.POINT_ID) and legacy_refusal:
            raise ValueError(legacy_refusal)
        try:
            return rebuild_export()
        except ValueError as error:
            if rig is None and 'copied point provenance has no unique' in str(error):
                from .translations import text
                raise ValueError(text('Several vertices share the same source ID. To replace the original geometry, enable Rebuild from current mesh.')) from error
            if legacy_refusal:
                raise ValueError(f'{error}; legacy path: {legacy_refusal}') from error
            if rig is not None:
                from . import rigid_patch
                try:
                    return rigid_patch.build(obj, bmd, document, expected, groups, attribute_loop_request)
                except ValueError:
                    # Preserve the specific existing refusal outside this domain.
                    pass
                if len(mesh.vertices) > len(expected.vertices):
                    try:
                        return rebuild_export(extended_growth=True)
                    except ValueError:
                        pass
                from .surface_transport import MixedNormalRefusal
                try:
                    return try_surface()
                except MixedNormalRefusal:
                    raise
                except ValueError:
                    pass
                if isinstance(error, rebuild.JointOwnership):
                    from . import joint_rebuild
                    return joint_rebuild.build(obj, bmd, document, expected,
                                               attribute_loop_request, pivots, groups)
            raise
    if len(mesh.vertices) != len(expected.vertices) or len(mesh.polygons) != len(expected.faces):
        raise ValueError('Edited topology is outside no-change BMD export')
    rebuild.point_codes.checked(mesh, expected, None, aligned=True)
    if groups is not None:
        for vertex, (owner, _local) in zip(mesh.vertices, expected.vertex_sources):
            rebuild.check_rigid_owner(vertex, owner, groups)
    for name, domain in (('bmd_owner', 'POINT'), ('bmd_position', 'POINT'),
                         ('bmd_submesh', 'FACE'), ('bmd_face', 'FACE'), ('bmd_triangle', 'FACE')):
        attribute = mesh.attributes.get(name)
        if attribute is None or attribute.domain != domain or attribute.data_type != 'INT':
            raise ValueError('Missing BMD source attribute: '+name)
    uv, colors = mesh.uv_layers.get('BMD_UV'), mesh.color_attributes.get('BMD_Color')
    if uv is None or colors is None or colors.domain != 'CORNER' or colors.data_type != 'FLOAT_COLOR':
        raise ValueError('Missing original BMD_UV / BMD_Color corner attributes')
    updates, quantization = {}, []
    if expected.repeated_records:
        point_indices = {source: i for i, source in enumerate(expected.vertex_sources)}
        if auto and repeated_records.movement(bmd, mesh, expected, point_indices)[1]:
            return rebuild_export()
        repeated_records.check_points(mesh, expected, point_indices)
    for vertex, point, source in zip(mesh.vertices, expected.vertices, expected.vertex_sources):
        if tuple(mesh.attributes[name].data[vertex.index].value for name in ('bmd_owner', 'bmd_position')) != source:
            raise ValueError('Edited positions or ownership are outside no-change BMD export')
        if tuple(vertex.co) != _float32(point):
            if not positions:
                raise ValueError('Edited positions or ownership are outside no-change BMD export')
            owner, local = source
            pivot = rest[owner][1] if rig is not None else bmd.get_bone_offset(owner)
            packed = [(value-offset)*511 for value,offset in zip(vertex.co,pivot)]
            if any(not math.isfinite(v) for v in packed):
                raise ValueError('Nonfinite position cannot be encoded')
            xyz = tuple(math.floor(v+.5) if v>=0 else math.ceil(v-.5) for v in packed)
            if any(not -512<=v<=511 for v in xyz):
                raise ValueError('Position exceeds packed [-512,511] range; no clamping')
            updates[source] = xyz
            quantization.append({'owner':owner,'position':local,'requested_packed':packed,'encoded_packed':xyz,
                                 'max_error_packed_units':max(abs(a-b) for a,b in zip(packed,xyz))})
    attribute_requests={}
    corner_changed=False
    for polygon, face, source, uvs, rgba, material in zip(mesh.polygons, expected.faces, expected.face_sources,
                                                        expected.face_uvs, expected.face_colors, expected.face_material_indices):
        if (tuple(polygon.vertices) != face
                or tuple(mesh.attributes[name].data[polygon.index].value for name in ('bmd_submesh', 'bmd_face', 'bmd_triangle')) != source):
            raise ValueError('Edited faces or command provenance are outside no-change BMD export')
        if polygon.material_index != material or material >= len(mesh.materials) or mesh.materials[material] is None:
            raise ValueError('Edited BMD material associations are outside no-change export')
        slot = mesh.materials[material]
        if (slot.get('bmd_texture_name', expected.material_textures[material]) != expected.material_textures[material]
                or ('bmd_texture_name' not in slot and slot.name != expected.material_names[material]
                    and re.sub(r'\.\d{3}$', '', slot.name) != expected.material_names[material])):
            raise ValueError('Edited BMD texture associations are outside no-change export')
        slots=(0,1,2) if source[2]==0 else (2,1,3)
        for loop, corner, source_uv, source_color in zip(polygon.loop_indices, slots, uvs, rgba):
            coords = game_uv(uv, loop)
            if attributes:
                key=(source[0],source[1],corner)
                attribute_loop_request(attribute_requests,key,coords,tuple(colors.data[loop].color),
                                       source_uv=source_uv)
                if not same_uv(coords, source_uv) or tuple(colors.data[loop].color)!=_float32(source_color):
                    corner_changed=True
            elif not same_uv(coords, source_uv) or tuple(colors.data[loop].color) != _float32(source_color):
                raise ValueError('Edited UVs or colors are outside no-change BMD export')
    if attributes and (not auto or corner_changed):
        if auto and bmd.position_count_mode == 'triplet_groups':
            return rebuild_export()
        uv_updates={};rgb_updates={};loss=[];commands={}
        for key,row in attribute_requests.items():
            if key[0] not in commands:
                commands[key[0]]=bmd.get_commands(bmd.submeshes[key[0]])
            command=commands[key[0]][key[1]]
            if not same_uv(row['uv'], command.uvs[key[2]]):uv_updates[key]=row['uv']
            if row['rgb']!=tuple(command.colors[key[2]][:3]):rgb_updates[key]=row['rgb']
            if key in uv_updates or tuple(row['requested_rgb'])!=_float32(tuple(v/255 for v in command.colors[key[2]][:3])):
                loss.append({'source':key,'requested_uv':row['uv'],'requested_rgb':row['requested_rgb'],
                    'encoded_rgb':row['rgb'],'max_rgb_quantization_error':row['max_rgb_quantization_error'],
                    'uv_bytes_changed':key in uv_updates,'rgb_bytes_changed':key in rgb_updates})
        patch=document.with_attributes(uv_updates,rgb_updates)
        patch.repeated_corner_aliases = len(hidden_corners(expected.repeated_records)
                                            & (uv_updates.keys() | rgb_updates.keys()))
        if auto and updates:
            try:
                position_patch = document.with_positions(updates)
            except ValueError:
                return rebuild_or_surface()
            aliases = patch.repeated_corner_aliases
            patch=CombinedPatch(position_patch,patch)
            patch.repeated_corner_aliases = aliases
        patch.quantization=quantization+loss
        return patch
    if positions and (not auto or updates):
        try:
            patch = document.with_positions(updates)
        except ValueError:
            if auto:
                return rebuild_or_surface()
            raise
        patch.quantization = quantization
        return patch
    return document


def export_destination(document, filepath):
    """Shared read-only destination check; exclusive creation remains in the writer."""
    destination = Path(filepath).resolve()
    if isinstance(document, AuthoredBMD):
        source = document.origin.source_path if document.origin else None
    else:
        source = document.document.source_path if hasattr(document, 'document') else document.source_path
    project = next((parent for parent in (source or destination).parents if (parent/'docs/PROJECT_RULES.md').is_file()), None)
    protected = {'elements du jeu', 'elements renderdoc', 'superbmd-2.4.7.1', 'bmd_samples', 'bmd_variant_pairs', 'source_snapshot'}
    if (project is None or not destination.is_relative_to(project)
            or any(part.casefold() in protected for part in destination.relative_to(project).parts)):
        raise ValueError('Choose a new output inside the project, outside protected references')
    if destination.suffix.casefold() != '.bmd':
        raise ValueError('Choose a new .bmd output')
    if destination == source:
        raise ValueError('Choose a new BMD output; the source is read-only')
    if destination.exists():
        raise FileExistsError('Output already exists; choose a new .bmd file')
    if not destination.parent.is_dir():
        raise ValueError('Choose an existing output folder; preflight does not create folders')
    return destination


def export_bmd(context, obj, filepath, positions=False, attributes=False):
    # Never trust a previous UI preflight: read the current mesh/source again.
    document = source_mesh(context, obj, positions=positions,attributes=attributes)
    destination = export_destination(document, filepath)
    result = document.write_new(destination)
    if positions or attributes:
        result['quantization'] = document.quantization
    return result


def preflight_issue(error):
    """Keep the exact refusal and add a bounded suggestion, never an automatic fix."""
    message=str(error)
    rules=(
        ('Object mode','selection','Select the imported mesh and return to Object Mode.'),
        ('Repeated BMD','repeated_command','Inspect Repeated BMD Records in the BMDBattle sidebar; keep their source points, surviving halves and corner data unchanged.'),
        ('source provenance','provenance','Use the imported BMD mesh; keep its bmd_* source properties.'),
        ('hash differs','source_changed','Restore the original source or reimport it; do not rewrite its hash tag.'),
        ('aliased BMD','physical_alias','Keep shared UV/index bytes intact; rebuilding their packets or changing one view alone is unsupported.'),
        ('J4:','fed_lock','Use the guided FED Lock edit on the exact original for this subdivision.'),
        ('Vertex deletion:','vertex_deletion','Only a single original vertex with proven whole-command removal is supported.'),
        ('opaque packet','opaque_packet','Leave the whole opaque packet untouched; only edits preserving its physical streams and position dependencies can export.'),
        ('opaque prefix','opaque_packet','The edit changes a position dependency of an opaque packet; keep the original producer slots and words.'),
        ('Topology reconstruction:','topology','Check the stated encoding constraint; unsupported edits are never dropped.'),
        ('Grouped BMD:','topology','Check the stated grouped packet constraint; unsupported edits are never dropped.'),
        ('topology','topology','Use Automatic Export BMD for supported topology edits from a fresh import.'),
        ('normal direction','normal_direction','This edit requires a normal writer, which is not available; do not force export.'),
        ('Custom Blender normals','normals','Custom normals cannot be converted to BMD collision data by this exporter.'),
        ('face smoothing','normals','Keep the original flat shading; smooth/custom normals are not exported.'),
        ('Edited positions or ownership','positions','Check source ownership; if only base vertices changed, choose Positions (bounded).'),
        ('Edited UVs or colors','attributes','If only UV/color data changed, choose UV / RGB (bounded), not Positions.'),
        ('Conflicting Blender loop copies','corner_conflict','Keep all loop copies of one physical BMD corner identical; no seam averaging is done.'),
        ('Position exceeds packed','position_range','Keep encoded coordinates in [-512,511]; the exporter never clamps positions.'),
        ('Nonfinite position','position_range','Positions must be finite before quantization; no automatic repair is applied.'),
        ('UV exceeds','uv_range','UVs must remain finite float32 values; tiling outside [0,1] is allowed.'),
        ('UV edits require','uv_range','Use two finite UV components; no clamp or V flip is applied.'),
        ('RGB components','rgb_range','Use finite RGB components in [0,1]; no clamping or gamma conversion is applied.'),
        ('Missing original BMD_UV','provenance','Keep the imported BMD_UV layer and BMD_Color corner attribute.'),
        ('alpha','alpha','Keep BMD_Color alpha at 1; BMD color byte four is not editable surface alpha.'),
        ('Additional modifiers','modifiers','Only the imported source-owner armature modifier is supported; shape keys are not exported.'),
        ('rigid source-owner weights','weights','Keep the imported rigid weights; weight painting is not supported by these profiles.'),
        ('Multiple bone influences','weights','These vertices require more than one bone. The BMD writer encodes one rigid influence per point. Edit the weights in Blender only if you intend a different deformation.'),
        ('hierarchy','hierarchy','Keep the imported rest hierarchy; CAD pose and outer placement are separate.'),
        ('converted/direct','layout','This source layout supports no-change export only; no stream conversion is performed.'),
        ('ID0','collision','The edit touches protected collision data; no collision rewrite is available.'),
        ('mixed-owner','ownership','Shared-owner geometry needs an explicit normal/collision writer; this edit is refused.'),
        ('material','materials','Keep BMD material/texture associations; shader edits do not update BMD corner colors.'),
        ('texture associations','materials','Keep original texture associations; new texture references are not exported.'),
        ('Missing BMD','provenance','Keep the original BMD mesh attributes and their domains; do not recreate guessed IDs.'),
    )
    if isinstance(error,FileExistsError):
        return {'code':'destination_exists','message':message,'hint':'Choose a new filename; existing files are never overwritten.'}
    for text,code,hint in rules:
        if text in message:return {'code':code,'message':message,'hint':hint}
    return {'code':'export_refused','message':message,'hint':'Check this exact profile constraint; preflight does not repair or modify the mesh.'}


def preflight_bmd(context, obj, export_mode='NO_CHANGES', filepath=None, *, rebuild_static=False):
    """Validate the CURRENT edited base mesh and encoding in memory; write nothing.

    The same source_mesh/writer guards are used for real export. Return no prepared
    document/cache: a successful check does not authorize later changed geometry.
    Consumer: docs/BMD_EDITING_WORKFLOW.md.
    """
    result={'profile':'bmd_edited_mesh_preflight','mode':export_mode,'ok':False,'issues':[],
        'warnings':[],'destination_checked':False,'files_written':0,
        'scope':'Current base mesh and selected profile only; export revalidates. Not a game-load or arbitrary-edit guarantee.'}
    try:
        if export_mode!='AUTO' and export_mode not in {mode[0] for mode in EXPORT_MODES}:
            raise ValueError('Unknown BMD export mode; choose No Changes, Positions or UV / RGB')
        positions=export_mode=='POSITIONS';attributes=export_mode=='UV_RGB'
        document=source_mesh(context,obj,positions=positions,attributes=attributes,auto=export_mode=='AUTO',
                             rebuild_static=rebuild_static)
        report=document.report()
        if filepath:
            result['destination']=str(export_destination(document,filepath));result['destination_checked']=True
        loss=getattr(document,'quantization',[])
        result['summary']={'size':report['size'],'byte_identical':report['byte_identical'],
            'changed_bytes':report.get('changed_bytes',0),'changed_positions':report.get('changed_positions',0),
            'changed_uv_corners':report.get('changed_uv_corners',0),'changed_rgb_corners':report.get('changed_rgb_corners',0),
            'source_sha256':report['source_sha256'],'output_sha256':report['output_sha256'],
            'quantization_requests':len(loss),
            'max_position_error_packed_units':max((r.get('max_error_packed_units',0) for r in loss),default=0),
            'max_rgb_quantization_error':max((r.get('max_rgb_quantization_error',0) for r in loss),default=0)}
        if 'subdivision' in report:
            result['summary'].update(subdivision=report['subdivision'], center_signed10=report['center_signed10'])
            result['warnings'].append('FED lock: bounded UV interpolation is not identical to the original quad.')
        if 'deleted_position' in report:
            result['summary'].update(deleted_position=report['deleted_position'],
                                     deleted_triangles=report['deleted_triangles'])
            result['warnings'].append('Experimental vertex deletion; the result is not qualified in game.')
        if 'reconstructed_packets' in report:
            result['summary']['reconstructed_packets'] = report['reconstructed_packets']
            if 'packet_layout' in report:
                result['summary']['packet_layout'] = report['packet_layout']
                result['summary']['max_uv_quantization_error'] = max(
                    (r.get('max_uv_quantization_error', 0) for r in loss), default=0)
            if locked := report.get('locked_opaque_packets'):
                result['summary']['locked_opaque_packets'] = locked
                result['warnings'].append('Opaque packets are locked in place; their command semantics remain unknown.')
            result['warnings'].append('Experimental packet reconstruction; not qualified in game.')
        if aliases := getattr(document, 'repeated_corner_aliases', 0):
            result['warnings'].append(f'{aliases} edited physical UV/RGB corner(s) belong to repeated commands; '
                                      'shared slots follow visible edits, corners without a Blender loop are preserved.')
        if isinstance(document, AuthoredBMD) and document.origin is None:
            result['warnings'].append('Object transforms are applied; shader graphs are not exported.')
        else:
            result['warnings'].append('CAD Actions, object placement and shader edits are not baked into BMD data.')
        if not result['destination_checked']:result['warnings'].append('Mesh checked only; no output destination selected or checked.')
        if loss and report['byte_identical']:
            result['warnings'].append('Edited values quantize back to the original bytes; this export would not change the BMD.')
        result['ok']=True
    except (OSError,ValueError,struct.error) as error:
        result['issues'].append(preflight_issue(error))
    return result


def draw_preflight_result(layout, result):
    """Display a detached, one-shot result; never scan/write the mesh from draw()."""
    layout.label(text='No file written. Export checks the mesh again.')
    layout.label(text='Mode: '+str(result['mode']))
    if result['ok']:
        summary=result['summary']
        layout.label(text=f'{summary["size"]} bytes, {summary["changed_bytes"]} changed')
        layout.label(text=f'{summary["changed_positions"]} positions / {summary["changed_uv_corners"]} UV / {summary["changed_rgb_corners"]} RGB corners')
        if 'subdivision' in summary:
            layout.label(text=f'{summary["subdivision"]}: center {summary["center_signed10"]}')
        if 'deleted_position' in summary:
            layout.label(text=f'One vertex and {summary["deleted_triangles"]} triangles removed')
        if 'reconstructed_packets' in summary:
            layout.label(text=f'{len(summary["reconstructed_packets"])} BMD packet(s) reconstructed')
            if 'max_uv_quantization_error' in summary:
                layout.label(text=f'Max compact UV error [0,1]: {summary["max_uv_quantization_error"]:.6g}')
        if summary['quantization_requests']:
            layout.label(text=f'Quantization: {summary["quantization_requests"]} requests')
            layout.label(text=f'Max position error (packed units): {summary["max_position_error_packed_units"]:.6g}')
            layout.label(text=f'Max RGB error [0,1]: {summary["max_rgb_quantization_error"]:.6g}')
    for issue in result['issues']:
        for text in (issue['message'],issue['hint']):
            for line in textwrap.wrap(text,width=72):layout.label(text=line)
    for warning in result['warnings']:
        for line in textwrap.wrap(warning,width=72):layout.label(text=line)


def scoped_meshes(context):
    if context.scene.bmdbattle_export_scope == 'ACTIVE':
        mesh = export_scope.active_bmd_mesh(context)
        return [mesh] if mesh else []
    meshes = [obj for obj in export_scope.objects(context) if obj.type == 'MESH']
    return [obj for obj in meshes if has_source(obj)] or meshes


def _write_with_atlases(outputs, sidecars):
    """Stage complete files before publishing immutable texture dependencies."""
    directory = next(iter(outputs)).parent
    with TemporaryDirectory(prefix='.bmd-export-', dir=directory) as staging:
        staged = {}
        for n, (path, data) in enumerate((sidecars | outputs).items()):
            temporary = Path(staging) / str(n)
            temporary.write_bytes(data)
            if temporary.read_bytes() != data:
                raise OSError('Staged export differs from the validated bytes')
            staged[path] = temporary
        # Report known conflicts before publishing anything. The links below
        # enforce non-overwrite even if another export starts in the meantime.
        for path in outputs:
            if path.exists() or path.is_symlink():
                raise FileExistsError(f'Export destination already exists: {path}')
        for path, data in sidecars.items():
            if path.is_symlink() or (path.exists() and path.read_bytes() != data):
                raise ValueError(f'Existing texture atlas differs: {path}')
        for path, data in sidecars.items():
            try:
                link(staged[path], path)
            except FileExistsError:
                if path.is_symlink() or path.read_bytes() != data:
                    raise ValueError(f'Existing texture atlas differs: {path}') from None
        written = []
        try:
            for path in outputs:
                link(staged[path], path)
                written.append(path)
        except OSError:
            for path in written:
                path.unlink(missing_ok=True)
            # A concurrent export may already use an immutable published atlas.
            raise


def export_scoped(context, filepath, mode='AUTO', *, warnings=None, rebuild_static=False):
    meshes=scoped_meshes(context)
    if not meshes:
        raise ValueError('No mesh in the export scope')
    if rebuild_static and len(meshes) != 1:
        raise ValueError('Select only one imported mesh for a static rebuild')
    if len(meshes) > 1 and not has_source(meshes[0]):
        raise ValueError('Select one authored static mesh to create a BMD')
    if bpy is not None and mode == 'AUTO' and len(meshes) == 1 and any(
            slot.material is not None and getattr(slot.material, 'bmdbattle_image', None) is not None
            for slot in meshes[0].material_slots):
        from .export_mod import build_payload

        doc, data, textures = build_payload(context, meshes[0], Path(filepath).name, rebuild_static=rebuild_static)
        dest = export_destination(doc, filepath)
        _write_with_atlases({dest: data}, {dest.with_name(name): blob for name, blob in textures.items()})
        return [dest]
    outputs={}
    sidecars={}
    topology_sources={}
    grouped_outputs=set()
    for obj in meshes:
        doc=source_mesh(context,obj,positions=mode=='POSITIONS',attributes=mode=='UV_RGB',auto=mode=='AUTO',
                        rebuild_static=rebuild_static)
        source=doc.document if hasattr(doc,'document') else doc
        dest=export_destination(doc, filepath if len(meshes)==1 else Path(filepath).parent/source.source_path.name)
        if dest in outputs:
            raise ValueError('Two meshes have the same source filename; export them individually')
        outputs[dest]=doc.serialize()
        generated = getattr(doc, 'texture_atlas', None)
        textures = [generated] if generated else []
        if texture_atlas.ATLAS_PREFIX.encode() in outputs[dest]:
            from ..bmd.parser import BMDFile

            model = BMDFile.from_bytes(dest, outputs[dest])
            references = {node.texture for node in model.submeshes if node.C0}
            if generated:
                references.discard(generated[0][:-4]+'.bmp')
            for reference in sorted(references):
                if atlas := texture_atlas.sidecar(obj.data, reference):
                    textures.append(atlas)
        for name, image in textures:
            path = dest.with_name(name)
            if path in sidecars and sidecars[path] != image:
                raise ValueError('Two different atlases have the same texture name')
            sidecars[path] = image
        if warnings is not None and (aliases := getattr(doc, 'repeated_corner_aliases', 0)):
            warnings.append(f'{obj.name}: {aliases} edited UV/RGB corner(s) are shared with repeated BMD halves')
        if isinstance(doc, (fed_lock.j4.LockExport, VertexDeletion, Reconstruction)):
            topology_sources[source.source_path] = source.source_bytes
        if isinstance(doc, AuthoredBMD) and doc.origin is not None:
            topology_sources[doc.origin.source_path] = doc.origin.source_bytes
        if isinstance(doc, GroupedReconstruction):
            grouped_outputs.add(dest)
    if any(path.read_bytes() != data for path, data in topology_sources.items()):
        raise ValueError('Original BMD changed before writing')
    if sidecars:
        _write_with_atlases(outputs, sidecars)
        return list(outputs)
    written=[]
    try:
        for path,data in outputs.items():
            with path.open('xb') as handle:
                written.append(path)
                handle.write(data)
            if path in grouped_outputs and path.read_bytes() != data:
                raise OSError('Grouped BMD written file differs from the validated bytes')
    except (OSError,ValueError):
        for path in written:path.unlink(missing_ok=True)
        raise
    return list(outputs)


if bpy is not None:
    def static_rebuild_option():
        return bpy.props.BoolProperty(name='Rebuild from current mesh', default=False, options={'SKIP_SAVE'},
            description='Write a new static BMD from the current geometry, UVs and colors instead of preserving original BMD records')


    class BMDBATTLE_OT_preflight_bmd(bpy.types.Operator):
        """Check current BMD edits without writing, repairing or baking anything."""
        bl_idname='bmdbattle.preflight_bmd'
        bl_label='Check BMD Re-export'
        export_mode: bpy.props.EnumProperty(default='AUTO',items=(('AUTO','Automatic','Detect edits'),)+EXPORT_MODES,options={'HIDDEN','SKIP_SAVE'})
        destination: bpy.props.StringProperty(name='Optional output',subtype='FILE_PATH',default='')
        rebuild_static: static_rebuild_option()

        @classmethod
        def poll(cls, context):
            obj=export_scope.active_bmd_mesh(context)
            return context.mode=='OBJECT' and obj is not None and obj.type=='MESH' and bool(obj.get('bmd_source_path') or obj.get('bmd_armature'))

        def invoke(self, context, _event):
            return context.window_manager.invoke_props_dialog(self,width=560)

        def draw(self, context):
            self.layout.prop(self,'destination')
            if self.export_mode == 'AUTO' and can_rebuild_static(export_scope.active_bmd_mesh(context)):
                self.layout.prop(self, 'rebuild_static')
            self.layout.label(text='Check current edits only; no file is created.')

        def execute(self, context):
            result=preflight_bmd(context,export_scope.active_bmd_mesh(context),self.export_mode,self.destination or None,
                                 rebuild_static=self.rebuild_static)
            def draw_popup(popup, _context):draw_preflight_result(popup.layout,result)
            context.window_manager.popup_menu(draw_popup,title='BMD re-export preflight',icon='CHECKMARK' if result['ok'] else 'ERROR')
            if not result['ok']:
                self.report({'WARNING'},result['issues'][0]['message'])
                return {'CANCELLED'}
            self.report({'INFO'},f'BMD check passed: {result["summary"]["changed_bytes"]} bytes would change; no file written')
            return {'FINISHED'}


    class BMDBATTLE_OT_export_bmd(bpy.types.Operator, ExportHelper):
        """Create a BMD or detect changes to an imported BMD mesh."""

        bl_idname = "bmdbattle.export_bmd"
        bl_label = "Export BMDBattle BMD"
        bl_options = {"REGISTER"}

        filename_ext = ".bmd"
        rebuild_static: static_rebuild_option()
        filter_glob: bpy.props.StringProperty(default="*.bmd", options={"HIDDEN"})
        export_mode: bpy.props.EnumProperty(default='AUTO', items=(('AUTO','Automatic','Detect edits'),)+EXPORT_MODES, options={'HIDDEN','SKIP_SAVE'})

        def draw(self, context):
            self.layout.prop(context.scene,'bmdbattle_export_scope',text='Export')
            meshes = scoped_meshes(context)
            if self.export_mode == 'AUTO' and len(meshes) == 1 and can_rebuild_static(meshes[0]):
                self.layout.prop(self, 'rebuild_static')
            if meshes and has_source(meshes[0]):
                from .translations import text
                self.layout.label(text=text('{count} BMD mesh(es); edits detected automatically', count=len(meshes)))
                if len(meshes)>1:self.layout.label(text='Uses source filenames in the chosen folder.')
            else:
                self.layout.label(text='Create a BMD from one selected mesh.')
                self.layout.label(text='Plain surfaces use a stock PC texture.')

        @classmethod
        def poll(cls, context):
            return context.mode=='OBJECT' and bool(scoped_meshes(context))

        def execute(self, context):
            warnings = []
            try:
                written=export_scoped(context,bpy.path.abspath(self.filepath),self.export_mode,warnings=warnings,
                                      rebuild_static=self.rebuild_static)
            except (OSError, ValueError, struct.error) as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            for warning in warnings:
                self.report({'WARNING'}, warning)
            self.report({'INFO'}, f'Exported {len(written)} BMD file(s)')
            return {'FINISHED'}
else:
    BMDBATTLE_OT_export_bmd = None
    BMDBATTLE_OT_preflight_bmd = None


def menu_func_export(self, _context):
    self.layout.operator(BMDBATTLE_OT_export_bmd.bl_idname, text="BMDBattle BMD (.bmd)")


classes = tuple(cls for cls in (BMDBATTLE_OT_export_bmd, BMDBATTLE_OT_preflight_bmd) if cls is not None)


def register():
    if bpy is None:
        return
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export)


def unregister():
    if bpy is None:
        return
    bpy.types.TOPBAR_MT_file_export.remove(menu_func_export)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
