"""Original game texture/vertex-color shader, observed on native model draws.

UNorm textures are sampled as numerical color; the shader is unlit and multiplies
interpolated color only if all RGBA components are nonzero. Black output discards.
Texture alpha is retained. Images are packed; Blender filtering/perspective and
transparent-depth ordering are not bit-exact D3D emulation.
Consumers: docs/DROID_F_MATERIALS.md and docs/DESTROYE_MATERIALS.md.
"""
import json


def create_game_material(record):
    import bpy

    image = bpy.data.images.load(record['path'], check_existing=False)
    image.colorspace_settings.name = 'Non-Color'
    image.alpha_mode = 'STRAIGHT'
    image['bmd_original_sha256'] = record['sha256']
    image['bmd_original_path'] = record['path']
    image.pack()
    material = bpy.data.materials.new(record['material']+'_Game')
    material.use_nodes = True
    material.use_backface_culling = False
    if hasattr(material, 'surface_render_method'):
        material.surface_render_method = 'DITHERED'
    elif hasattr(material, 'blend_method'):
        material.blend_method = 'HASHED'
    material['bmd_material_schema'] = 2
    material['bmd_texture_name'] = record['bmd_texture_name']
    material['bmd_texture_sha256'] = record['sha256']
    material['bmd_shader_scope'] = 'Unlit UNorm texture; RGBA nonzero color gate after interpolation; RGB-zero discard; texture alpha. Blender sampler/perspective and transparent depth ordering approximate D3D.'
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    def node(kind, name, x, y):
        result = nodes.new(kind)
        result.name, result.label, result.location = name, name, (x, y)
        return result
    def math_(operation, name, a, b, x, y):
        n = node('ShaderNodeMath', name, x, y)
        n.operation = operation
        for i, value in enumerate((a, b)):
            if isinstance(value, (float, int)):
                n.inputs[i].default_value = value
            else:
                links.new(value, n.inputs[i])
        return n.outputs[0]
    uv = node('ShaderNodeUVMap', 'Original BMD UV', -1050, 400)
    uv.uv_map = 'BMD_UV'
    mapping = node('ShaderNodeMapping', 'D3D top-left UV to Blender image', -950, 650)
    mapping.vector_type = 'POINT'
    mapping.inputs['Location'].default_value = (0, 1, 0)
    mapping.inputs['Scale'].default_value = (1, -1, 1)
    links.new(uv.outputs['UV'], mapping.inputs['Vector'])
    texture = node('ShaderNodeTexImage', 'Original packed texture (UNorm)', -800, 400)
    texture.image, texture.interpolation, texture.extension = image, 'Linear', 'REPEAT'
    links.new(mapping.outputs['Vector'], texture.inputs['Vector'])
    color = node('ShaderNodeVertexColor', 'Original BMD Color', -1050, 0)
    color.layer_name = 'BMD_Color'
    separate = node('ShaderNodeSeparateColor', 'Interpolated RGB', -800, 0)
    separate.mode = 'RGB'
    links.new(color.outputs['Color'], separate.inputs['Color'])
    flags = [math_('GREATER_THAN', name+' nonzero', separate.outputs[name], 0, -570, -i*130)
             for i, name in enumerate(('Red', 'Green', 'Blue'))]
    flags.append(math_('GREATER_THAN', 'Alpha nonzero', color.outputs['Alpha'], 0, -570, -390))
    gate = flags[0]
    for i, flag in enumerate(flags[1:]):
        gate = math_('MULTIPLY', 'All nonzero '+str(i+2), gate, flag, -350+i*160, -200)
    modulation = node('ShaderNodeMixRGB', 'Zero color means unmodulated texture', 180, 120)
    modulation.blend_type = 'MIX'
    modulation.inputs[1].default_value = (1, 1, 1, 1)
    links.new(gate, modulation.inputs[0])
    links.new(color.outputs['Color'], modulation.inputs[2])
    product = node('ShaderNodeMixRGB', 'Texture times gated color', 430, 350)
    product.blend_type, product.inputs[0].default_value = 'MULTIPLY', 1
    links.new(texture.outputs['Color'], product.inputs[1])
    links.new(modulation.outputs[0], product.inputs[2])
    split_output = node('ShaderNodeSeparateColor', 'Output RGB', 670, 100)
    links.new(product.outputs[0], split_output.inputs['Color'])
    maximum = math_('MAXIMUM', 'RGB max RG', split_output.outputs['Red'], split_output.outputs['Green'], 880, 0)
    maximum = math_('MAXIMUM', 'RGB max RGB', maximum, split_output.outputs['Blue'], 1040, 0)
    visible = math_('GREATER_THAN', 'Exact black discards', maximum, 0, 1220, 0)
    opacity = math_('MULTIPLY', 'Texture alpha after black discard', visible, texture.outputs['Alpha'], 1380, 0)
    emission = node('ShaderNodeEmission', 'Game unlit output', 880, 450)
    links.new(product.outputs[0], emission.inputs['Color'])
    emission.inputs['Strength'].default_value = 1
    transparent = node('ShaderNodeBsdfTransparent', 'Discarded fragment', 1040, 650)
    mix = node('ShaderNodeMixShader', 'Black discard and texture alpha', 1580, 430)
    links.new(opacity, mix.inputs[0])
    links.new(transparent.outputs[0], mix.inputs[1])
    links.new(emission.outputs[0], mix.inputs[2])
    output = node('ShaderNodeOutputMaterial', 'Game material output', 1840, 430)
    links.new(mix.outputs[0], output.inputs['Surface'])
    # This reproduces straight RGB/alpha and single-layer SrcAlpha blending.
    # Native D3D also writes depth at alpha0 when RGB is nonblack; Blender's
    # transparent ray traversal is a separately documented occlusion boundary.
    # The fourth raw BMD color byte is not surface alpha.
    return material


def assign_game_materials(obj, records):
    """Replace only this mesh's slots, after all original paths were resolved."""
    previous = list(obj.data.materials)
    indices = [p.material_index for p in obj.data.polygons]
    if len(previous) != len(records):
        raise ValueError('Material slot count differs from source BMD')
    for i, record in enumerate(records):
        if 'error' in record:
            continue
        try:
            material = create_game_material(record)
        except (RuntimeError, OSError) as exc:
            record['error'] = f'External image could not be loaded: {exc}'
            continue
        obj.data.materials[i] = material
        if previous[i].users == 0:
            import bpy
            bpy.data.materials.remove(previous[i])
    assert indices == [p.material_index for p in obj.data.polygons]
    obj['bmd_original_textures_json'] = json.dumps(records, sort_keys=True)
    return list(obj.data.materials)
