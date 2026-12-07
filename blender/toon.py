"""Angular diffuse lighting for the project material."""

import math

import bpy

from .rim_mask import FADE_ANGLE_SOCKET, MASK_SOCKET, SECTOR_ANGLE_SOCKET, STRENGTH_SOCKET


DEFAULT_STEPS = 6
MAX_STEPS = 16
STEPS_SOCKET = "Toon Steps"
EEVEE_SUPPORTED = hasattr(bpy.types, 'ShaderNodeLightAccumulation')


def math_node(tree, operation, first, second=0.0, *, at, label=""):
    node = tree.nodes.new('ShaderNodeMath')
    node.operation = operation
    node.location = at
    node.label = label
    for socket, value in zip(node.inputs, (first, second)):
        if isinstance(value, bpy.types.NodeSocket):
            tree.links.new(value, socket)
        else:
            socket.default_value = value
    return node.outputs[0]


def rim_backlight_weight(tree, view_dot, fade_angle, *, at):
    """Fade in over the configured interval behind the camera-facing hemisphere."""
    x, y = at
    limit = math.pi / 2
    angle = math_node(tree, 'ARCCOSINE', view_dot, at=(x, y))
    width = math_node(tree, 'MAXIMUM', fade_angle, 1e-6, at=(x, y - 180))
    end = math_node(tree, 'ADD', limit, width, at=(x + 190, y - 180))
    curve = tree.nodes.new('ShaderNodeMapRange')
    curve.label = "Backlight Fade"
    curve.interpolation_type = 'SMOOTHSTEP'
    curve.clamp = True
    curve.location = (x + 380, y)
    curve.inputs['From Min'].default_value = limit
    tree.links.new(angle, curve.inputs['Value'])
    tree.links.new(end, curve.inputs['From Max'])
    hard = math_node(tree, 'LESS_THAN', view_dot, 0, at=(x + 380, y + 180))
    use_fade = math_node(tree, 'GREATER_THAN', fade_angle, 0, at=(x + 380, y + 360))
    mix = tree.nodes.new('ShaderNodeMix')
    mix.data_type = 'FLOAT'
    mix.location = (x + 580, y)
    tree.links.new(use_fade, mix.inputs['Factor'])
    tree.links.new(hard, mix.inputs['A'])
    tree.links.new(curve.outputs['Result'], mix.inputs['B'])
    return mix.outputs['Result']


def rim_sector_weight(tree, view, light, normal, sector_angle, *, at):
    """Weight the silhouette by the signed alignment of its screen-space directions."""
    x, y = at
    link = tree.links.new

    def vector(operation, inputs, output, location):
        node = tree.nodes.new('ShaderNodeVectorMath')
        node.operation = operation
        node.location = location
        for value, socket in zip(inputs, node.inputs):
            link(value, socket)
        return node.outputs[output]

    def curve(value, end, limits, label, location):
        node = tree.nodes.new('ShaderNodeMapRange')
        node.label = label
        node.interpolation_type = 'SMOOTHSTEP'
        node.clamp = True
        node.location = location
        node.inputs['From Min'].default_value = 0
        node.inputs['To Min'].default_value, node.inputs['To Max'].default_value = limits
        link(value, node.inputs['Value'])
        if isinstance(end, bpy.types.NodeSocket):
            link(end, node.inputs['From Max'])
        else:
            node.inputs['From Max'].default_value = end
        return node.outputs['Result']

    # Crossing both vectors with view projects them into the image plane and
    # rotates both projections equally, preserving their signed alignment.
    light_plane = vector('CROSS_PRODUCT', (view, light), 'Vector', (x, y))
    normal_plane = vector('CROSS_PRODUCT', (view, normal), 'Vector', (x, y - 230))
    light_direction = vector('NORMALIZE', (light_plane,), 'Vector', (x + 170, y))
    normal_direction = vector('NORMALIZE', (normal_plane,), 'Vector', (x + 170, y - 230))
    alignment = vector('DOT_PRODUCT', (light_direction, normal_direction), 'Value', (x + 340, y))
    azimuth = math_node(tree, 'ARCCOSINE', alignment, at=(x + 530, y))
    arc = curve(azimuth, sector_angle, (1, 0), "Rim Sector", (x + 720, y))
    projected_length = vector('LENGTH', (light_plane,), 'Value', (x + 340, y - 230))
    axis = curve(projected_length, math.sin(math.radians(10)), (0, 1),
                 "View Axis Fade", (x + 720, y - 300))
    return math_node(tree, 'MULTIPLY', arc, axis, at=(x + 920, y))


def _cycles_band_group():
    tree = bpy.data.node_groups.new("PB Cycles Toon Band", 'ShaderNodeTree')
    for name, kind in (
        ("Base Color", 'NodeSocketColor'),
        ("Normal", 'NodeSocketVector'),
        ("Angle Step", 'NodeSocketFloat'),
        ("Band", 'NodeSocketFloat'),
    ):
        tree.interface.new_socket(name=name, in_out='INPUT', socket_type=kind)
    tree.interface.new_socket(name="Diffuse", in_out='OUTPUT', socket_type='NodeSocketShader')
    inputs = tree.nodes.new('NodeGroupInput').outputs
    inputs[0].node.location = (-400, 0)
    step = inputs['Angle Step']
    band = inputs['Band']

    def cosine(offset, y):
        center = math_node(tree, 'ADD', band, offset, at=(-200, y))
        angle = math_node(tree, 'MULTIPLY', step, center, at=(0, y))
        # Clamp the angle before evaluating cosine so inactive bands stay zero,
        # including past 270 degrees when only one or two bands are active.
        bounded = math_node(tree, 'MINIMUM', angle, math.pi / 2, at=(180, y))
        cosine = math_node(tree, 'COSINE', bounded, at=(360, y))
        return math_node(tree, 'MAXIMUM', cosine, 0, at=(540, y))

    # Each hard Toon BSDF contributes inside one cone. Sum the differences
    # between adjacent cosine levels to get non-overlapping brightness steps.
    inner_level = cosine(-0.5, 100)
    outer_level = cosine(0.5, -120)
    level = math_node(tree, 'SUBTRACT', inner_level, outer_level, at=(720, 100))
    angle = math_node(tree, 'MULTIPLY', step, band, at=(-200, -380))
    extent = math_node(tree, 'MINIMUM', angle, math.pi / 2, at=(0, -380))
    edge_cosine = math_node(tree, 'COSINE', extent, at=(200, -380))
    cone_solid_angle = math_node(tree, 'SUBTRACT', 1, edge_cosine, at=(380, -380))
    # Cycles normalizes each cone by its solid angle. Undo that normalization
    # and keep the same 1/pi scale as the original Lambert diffuse term.
    normalization = math_node(tree, 'MULTIPLY', cone_solid_angle, 2, at=(560, -380))
    weight = math_node(tree, 'MULTIPLY', level, normalization, at=(900, 100))
    color = tree.nodes.new('ShaderNodeVectorMath')
    color.operation = 'SCALE'
    color.location = (1080, 100)
    tree.links.new(inputs['Base Color'], color.inputs[0])
    tree.links.new(weight, color.inputs['Scale'])

    diffuse = tree.nodes.new('ShaderNodeBsdfToon')
    diffuse.component = 'DIFFUSE'
    diffuse.location = (1260, 100)
    tree.links.new(color.outputs['Vector'], diffuse.inputs['Color'])
    size = math_node(tree, 'DIVIDE', extent, math.pi / 2, at=(940, -380))
    tree.links.new(size, diffuse.inputs['Size'])
    tree.links.new(inputs['Normal'], diffuse.inputs['Normal'])
    output = tree.nodes.new('NodeGroupOutput')
    output.location = (1460, 100)
    tree.links.new(diffuse.outputs['BSDF'], output.inputs['Diffuse'])
    return tree


def _cycles_diffuse_group():
    tree = bpy.data.node_groups.new("PB Cycles Toon Diffuse", 'ShaderNodeTree')
    for name, kind in (
        ("Base Color", 'NodeSocketColor'),
        ("Surface Normal", 'NodeSocketVector'),
        (STEPS_SOCKET, 'NodeSocketInt'),
    ):
        tree.interface.new_socket(name=name, in_out='INPUT', socket_type=kind)
    tree.interface.new_socket(name="Diffuse", in_out='OUTPUT', socket_type='NodeSocketShader')
    nodes = tree.nodes
    link = tree.links.new
    group_input = nodes.new('NodeGroupInput')
    group_input.location = (-400, 0)
    inputs = group_input.outputs
    count = math_node(tree, 'MAXIMUM', inputs[STEPS_SOCKET], 1, at=(-200, 0))
    step = math_node(tree, 'DIVIDE', math.pi / 2, count, at=(0, 0), label="Band Width")

    band_group = _cycles_band_group()
    diffuse = None
    for index in range(1, MAX_STEPS + 1):
        band = nodes.new('ShaderNodeGroup')
        band.node_tree = band_group
        band.label = f"Diffuse Band {index}"
        band.location = (200, -165 * (index - 1))
        band.inputs['Band'].default_value = index
        link(inputs['Base Color'], band.inputs['Base Color'])
        link(inputs['Surface Normal'], band.inputs['Normal'])
        link(step, band.inputs['Angle Step'])
        if diffuse is None:
            diffuse = band.outputs['Diffuse']
        else:
            add_band = nodes.new('ShaderNodeAddShader')
            add_band.location = (420, band.location.y)
            link(diffuse, add_band.inputs[0])
            link(band.outputs['Diffuse'], add_band.inputs[1])
            diffuse = add_band.outputs[0]
    output = nodes.new('NodeGroupOutput')
    output.location = (620, diffuse.node.location.y)
    link(diffuse, output.inputs['Diffuse'])
    return tree


def reflections(tree, inputs, *, at):
    """Return the two Principled reflection endpoints of the Metallic blend."""
    nodes = tree.nodes
    link = tree.links.new
    x, y = at
    dielectric = nodes.new('ShaderNodeBsdfPrincipled')
    dielectric.label = "Dielectric Reflection"
    dielectric.inputs['Base Color'].default_value = (0, 0, 0, 1)
    dielectric.location = (x, y)
    metal = nodes.new('ShaderNodeBsdfPrincipled')
    metal.label = "Metallic Reflection"
    metal.inputs['Metallic'].default_value = 1.0
    metal.location = (x, y - 310)
    link(inputs['Base Color'], metal.inputs['Base Color'])
    for reflection in (dielectric, metal):
        link(inputs['Surface Normal'], reflection.inputs['Normal'])
        link(inputs['Roughness'], reflection.inputs['Roughness'])
    return dielectric, metal


def cycles_surface(tree, inputs, regular, emission_strength):
    nodes = tree.nodes
    link = tree.links.new
    enabled = math_node(tree, 'GREATER_THAN', inputs[STEPS_SOCKET], 0, at=(40, -1100))
    diffuse = nodes.new('ShaderNodeGroup')
    diffuse.node_tree = _cycles_diffuse_group()
    diffuse.location = (460, -1300)
    for name in ('Base Color', 'Surface Normal', STEPS_SOCKET):
        link(inputs[name], diffuse.inputs[name])
    dielectric, metal = reflections(tree, inputs, at=(460, -1510))
    for reflection in (dielectric, metal):
        link(inputs['Base Color'], reflection.inputs['Emission Color'])
        link(emission_strength, reflection.inputs['Emission Strength'])
    dielectric_surface = nodes.new('ShaderNodeAddShader')
    dielectric_surface.location = (680, -1300)
    link(dielectric.outputs['BSDF'], dielectric_surface.inputs[0])
    link(diffuse.outputs['Diffuse'], dielectric_surface.inputs[1])
    surface = nodes.new('ShaderNodeMixShader')
    surface.label = "Metallic Weight"
    surface.location = (880, -1300)
    link(inputs['Metallic'], surface.inputs[0])
    link(dielectric_surface.outputs[0], surface.inputs[1])
    link(metal.outputs['BSDF'], surface.inputs[2])

    toggle = nodes.new('ShaderNodeMixShader')
    toggle.label = "Toon Steps > 0"
    toggle.location = (1080, -1100)
    link(enabled, toggle.inputs[0])
    link(regular, toggle.inputs[1])
    link(surface.outputs[0], toggle.inputs[2])
    return toggle.outputs[0]


def _eevee_diffuse_group():
    tree = bpy.data.node_groups.new("PB EEVEE Toon Diffuse", 'ShaderNodeTree')
    for name, kind in (
        ("Base Color", 'NodeSocketColor'),
        ("Surface Normal", 'NodeSocketVector'),
        (STEPS_SOCKET, 'NodeSocketInt'),
        ("Metallic", 'NodeSocketFloat'),
        ("AO Weight", 'NodeSocketFloat'),
        (MASK_SOCKET, 'NodeSocketFloat'),
        (STRENGTH_SOCKET, 'NodeSocketFloat'),
        (FADE_ANGLE_SOCKET, 'NodeSocketFloat'),
        (SECTOR_ANGLE_SOCKET, 'NodeSocketFloat'),
    ):
        tree.interface.new_socket(name=name, in_out='INPUT', socket_type=kind)
    tree.interface.new_socket(name="Diffuse", in_out='OUTPUT', socket_type='NodeSocketShader')
    nodes = tree.nodes
    link = tree.links.new
    group_input = nodes.new('NodeGroupInput')
    group_input.location = (-1120, -180)
    inputs = group_input.outputs
    surface_light = nodes.new('ShaderNodeLightEvaluation')
    surface_light.location = (-900, -380)
    light = nodes.new('ShaderNodeLightInfo')
    light.location = (-900, -610)
    shadow = nodes.new('ShaderNodeShadowRaycast')
    shadow.location = (-900, -810)

    face_light = nodes.new('ShaderNodeLightEvaluation')
    face_light.location = (-680, -680)
    link(surface_light.outputs['Direction'], face_light.inputs['Normal'])
    # Evaluate attenuation and source size at normal incidence. Replace only
    # the angular response using the actual surface normal, including paint.
    direction_cosine = nodes.new('ShaderNodeVectorMath')
    direction_cosine.operation = 'DOT_PRODUCT'
    direction_cosine.location = (-690, -380)
    normal = nodes.new('ShaderNodeVectorMath')
    normal.operation = 'NORMALIZE'
    normal.location = (-900, -170)
    link(inputs['Surface Normal'], normal.inputs[0])
    link(surface_light.outputs['Direction'], direction_cosine.inputs[0])
    link(normal.outputs['Vector'], direction_cosine.inputs[1])
    cosine = direction_cosine.outputs['Value']  # Blender's Arccosine clamps to [-1, 1].
    angle = math_node(tree, 'ARCCOSINE', cosine, at=(-100, -230))
    count = math_node(tree, 'MAXIMUM', inputs[STEPS_SOCKET], 1, at=(-470, -20))
    width = math_node(tree, 'DIVIDE', math.pi / 2, count, at=(-290, -20))
    index = math_node(tree, 'DIVIDE', angle, width, at=(90, -220))
    band = math_node(tree, 'FLOOR', index, at=(280, -220))
    center = math_node(tree, 'ADD', band, 0.5, at=(470, -220))
    angle_center = math_node(tree, 'MULTIPLY', center, width, at=(660, -220))
    level = math_node(tree, 'COSINE', angle_center, at=(850, -220))
    lit = math_node(tree, 'GREATER_THAN', cosine, 0, at=(-100, -450))
    level = math_node(tree, 'MULTIPLY', level, lit, at=(1040, -220))

    energy = math_node(
        tree, 'MULTIPLY', surface_light.outputs['Mask'], light.outputs['Power'], at=(-470, -570),
    )
    energy = math_node(tree, 'MULTIPLY', energy, shadow.outputs['Color'], at=(-280, -570))
    irradiance = math_node(tree, 'MULTIPLY', energy, face_light.outputs['Factor'], at=(-90, -650))
    illumination = math_node(tree, 'MULTIPLY', irradiance, level, at=(1230, -220))
    color = nodes.new('ShaderNodeVectorMath')
    color.operation = 'SCALE'
    color.location = (1420, -220)
    link(light.outputs['Color'], color.inputs[0])
    link(illumination, color.inputs['Scale'])

    # Light Accumulation cannot evaluate Shader to RGB in its per-light loop.
    # Estimate the painted AO weight from this light's unstepped diffuse radiance.
    albedo_under_light = nodes.new('ShaderNodeMixRGB')
    albedo_under_light.blend_type = 'MULTIPLY'
    albedo_under_light.inputs[0].default_value = 1.0
    albedo_under_light.location = (70, -700)
    link(light.outputs['Color'], albedo_under_light.inputs[1])
    link(inputs['Base Color'], albedo_under_light.inputs[2])
    luminance = nodes.new('ShaderNodeRGBToBW')
    luminance.location = (260, -700)
    link(albedo_under_light.outputs[0], luminance.inputs['Color'])
    incidence = math_node(tree, 'MAXIMUM', cosine, 0, at=(90, -480))
    unstepped = math_node(tree, 'MULTIPLY', incidence, irradiance, at=(280, -480))
    brightness = math_node(
        tree, 'MULTIPLY', unstepped, luminance.outputs[0], at=(450, -560),
    )
    brightness.node.use_clamp = True
    occlusion = math_node(tree, 'MULTIPLY', brightness, inputs['AO Weight'], at=(830, -660))
    ao_factor = math_node(tree, 'SUBTRACT', 1, occlusion, at=(1040, -690))
    nonmetal = math_node(tree, 'SUBTRACT', 1, inputs['Metallic'], at=(830, -450))
    opacity = math_node(tree, 'MULTIPLY', nonmetal, ao_factor, at=(1050, -480))
    enabled = math_node(tree, 'GREATER_THAN', inputs[STEPS_SOCKET], 0, at=(1030, -890))
    opacity = math_node(tree, 'MULTIPLY', opacity, enabled, at=(1240, -480))
    albedo = nodes.new('ShaderNodeVectorMath')
    albedo.operation = 'SCALE'
    albedo.location = (1430, -480)
    link(inputs['Base Color'], albedo.inputs[0])
    link(opacity, albedo.inputs['Scale'])

    # Combine the inputs before accumulation. Blender 5.3 can underweight
    # the diffuse contribution when both accumulation inputs are linked.
    radiance = nodes.new('ShaderNodeVectorMath')
    radiance.operation = 'MULTIPLY'
    radiance.location = (1640, -220)
    link(color.outputs['Vector'], radiance.inputs[0])
    link(albedo.outputs['Vector'], radiance.inputs[1])

    geometry = nodes.new('ShaderNodeNewGeometry')
    geometry.location = (80, -1100)
    angle = nodes.new('ShaderNodeVectorMath')
    angle.operation = 'DOT_PRODUCT'
    angle.location = (280, -1100)
    link(geometry.outputs['Incoming'], angle.inputs[0])
    link(surface_light.outputs['Direction'], angle.inputs[1])
    behind = rim_backlight_weight(tree, angle.outputs['Value'], inputs[FADE_ANGLE_SOCKET],
                                 at=(470, -1750))
    rim = math_node(tree, 'MULTIPLY', inputs[MASK_SOCKET], inputs[STRENGTH_SOCKET], at=(470, -1300))
    rim = math_node(tree, 'MULTIPLY', rim, behind, at=(670, -1110))
    rim = math_node(tree, 'MULTIPLY', rim, unstepped, at=(870, -1110))
    sector = rim_sector_weight(
        tree, geometry.outputs['Incoming'], surface_light.outputs['Direction'],
        normal.outputs['Vector'], inputs[SECTOR_ANGLE_SOCKET], at=(470, -2350),
    )
    rim = math_node(tree, 'MULTIPLY', rim, sector, at=(1080, -1110))
    rim_color = nodes.new('ShaderNodeVectorMath')
    rim_color.operation = 'SCALE'
    rim_color.location = (1280, -1110)
    link(light.outputs['Color'], rim_color.inputs[0])
    link(rim, rim_color.inputs['Scale'])
    combined = nodes.new('ShaderNodeVectorMath')
    combined.operation = 'ADD'
    combined.location = (1840, -220)
    link(radiance.outputs['Vector'], combined.inputs[0])
    link(rim_color.outputs['Vector'], combined.inputs[1])
    accumulate = nodes.new('ShaderNodeLightAccumulation')
    accumulate.location = (2050, -220)
    link(combined.outputs['Vector'], accumulate.inputs['Diffuse Light'])
    output = nodes.new('NodeGroupOutput')
    output.location = (2250, -220)
    link(accumulate.outputs['Shader'], output.inputs['Diffuse'])
    return tree


def eevee_diffuse(tree, inputs, inverse_ao, ao_material_weight):
    ao_weight = math_node(
        tree, 'MULTIPLY', inverse_ao, ao_material_weight, at=(560, 500), label="Painted AO Weight",
    )
    diffuse = tree.nodes.new('ShaderNodeGroup')
    diffuse.node_tree = _eevee_diffuse_group()
    diffuse.location = (760, 500)
    for name in ('Base Color', 'Surface Normal', STEPS_SOCKET, 'Metallic',
                 MASK_SOCKET, STRENGTH_SOCKET, FADE_ANGLE_SOCKET, SECTOR_ANGLE_SOCKET):
        tree.links.new(inputs[name], diffuse.inputs[name])
    tree.links.new(ao_weight, diffuse.inputs['AO Weight'])
    return diffuse.outputs['Diffuse']
