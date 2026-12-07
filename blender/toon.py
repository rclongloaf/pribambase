"""Angular diffuse lighting for the project material."""

import math

import bpy

from .rim_mask import FADE_ANGLE_SOCKET, MASK_SOCKET, SECTOR_ANGLE_SOCKET, STRENGTH_SOCKET


DEFAULT_STEPS = 6
MAX_STEPS = 16
STEPS_SOCKET = "Toon Steps"
SHADOW_COLOR_SOCKET = "Shadow Color"
DEFAULT_SHADOW_COLOR = (0.25, 0.25, 0.25)
EEVEE_SUPPORTED = (
    bpy.app.version >= (5, 3, 0)
    and all(hasattr(bpy.types, node) for node in (
        'ShaderNodeLightAccumulation', 'ShaderNodeLightEvaluation',
        'ShaderNodeLightInfo', 'ShaderNodeShadowRaycast',
    ))
)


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


def _eevee_diffuse_group():
    tree = bpy.data.node_groups.new("PB EEVEE Toon Diffuse", 'ShaderNodeTree')
    for name, kind in (
        ("Base Color", 'NodeSocketColor'),
        (SHADOW_COLOR_SOCKET, 'NodeSocketColor'),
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
    incidence = math_node(tree, 'MAXIMUM', cosine, 0, at=(90, -480))
    enabled = math_node(tree, 'GREATER_THAN', inputs[STEPS_SOCKET], 0, at=(1030, -890))
    angular_response = nodes.new('ShaderNodeMix')
    angular_response.data_type = 'FLOAT'
    angular_response.location = (1230, -180)
    link(enabled, angular_response.inputs['Factor'])
    link(incidence, angular_response.inputs['A'])
    link(level, angular_response.inputs['B'])

    energy = math_node(
        tree, 'MULTIPLY', surface_light.outputs['Mask'], light.outputs['Power'], at=(-470, -570),
    )
    energy = math_node(tree, 'MULTIPLY', energy, shadow.outputs['Color'], at=(-280, -570))
    irradiance = math_node(tree, 'MULTIPLY', energy, face_light.outputs['Factor'], at=(-90, -650))
    illumination = math_node(tree, 'MULTIPLY', irradiance, angular_response.outputs['Result'],
                             at=(1430, -180))
    color = nodes.new('ShaderNodeVectorMath')
    color.operation = 'SCALE'
    color.location = (1620, -180)
    link(light.outputs['Color'], color.inputs[0])
    link(illumination, color.inputs['Scale'])

    # Shadow Color sets the dark endpoint. Each light replaces that color in
    # proportion to its response through 1.0, and contributes excess energy normally.
    bounded = nodes.new('ShaderNodeVectorMath')
    bounded.operation = 'MINIMUM'
    bounded.location = (1810, -180)
    bounded.inputs[1].default_value = (1, 1, 1)
    link(color.outputs['Vector'], bounded.inputs[0])
    shadow_reduction = nodes.new('ShaderNodeVectorMath')
    shadow_reduction.operation = 'MULTIPLY'
    shadow_reduction.location = (2000, -410)
    link(bounded.outputs['Vector'], shadow_reduction.inputs[0])
    link(inputs[SHADOW_COLOR_SOCKET], shadow_reduction.inputs[1])
    direct = nodes.new('ShaderNodeVectorMath')
    direct.operation = 'SUBTRACT'
    direct.location = (2190, -180)
    link(color.outputs['Vector'], direct.inputs[0])
    link(shadow_reduction.outputs['Vector'], direct.inputs[1])

    # Estimate the painted AO weight using the same angular response as the light.
    albedo_under_light = nodes.new('ShaderNodeMixRGB')
    albedo_under_light.blend_type = 'MULTIPLY'
    albedo_under_light.inputs[0].default_value = 1.0
    albedo_under_light.location = (70, -700)
    link(light.outputs['Color'], albedo_under_light.inputs[1])
    link(inputs['Base Color'], albedo_under_light.inputs[2])
    luminance = nodes.new('ShaderNodeRGBToBW')
    luminance.location = (260, -700)
    link(albedo_under_light.outputs[0], luminance.inputs['Color'])
    unstepped = math_node(tree, 'MULTIPLY', incidence, irradiance, at=(280, -480))
    brightness = math_node(
        tree, 'MULTIPLY', illumination, luminance.outputs[0], at=(450, -560),
    )
    brightness.node.use_clamp = True
    occlusion = math_node(tree, 'MULTIPLY', brightness, inputs['AO Weight'], at=(830, -660))
    ao_factor = math_node(tree, 'SUBTRACT', 1, occlusion, at=(1040, -690))
    nonmetal = math_node(tree, 'SUBTRACT', 1, inputs['Metallic'], at=(830, -450))
    opacity = math_node(tree, 'MULTIPLY', nonmetal, ao_factor, at=(1050, -480))
    albedo = nodes.new('ShaderNodeVectorMath')
    albedo.operation = 'SCALE'
    albedo.location = (1430, -480)
    link(inputs['Base Color'], albedo.inputs[0])
    link(opacity, albedo.inputs['Scale'])

    # Combine the inputs before accumulation. Blender 5.3 can underweight
    # the diffuse contribution when both accumulation inputs are linked.
    radiance = nodes.new('ShaderNodeVectorMath')
    radiance.operation = 'MULTIPLY'
    radiance.location = (2380, -180)
    link(direct.outputs['Vector'], radiance.inputs[0])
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
    combined.location = (2570, -180)
    link(radiance.outputs['Vector'], combined.inputs[0])
    link(rim_color.outputs['Vector'], combined.inputs[1])
    accumulate = nodes.new('ShaderNodeLightAccumulation')
    accumulate.location = (2760, -180)
    link(combined.outputs['Vector'], accumulate.inputs['Diffuse Light'])
    output = nodes.new('NodeGroupOutput')
    output.location = (2960, -180)
    link(accumulate.outputs['Shader'], output.inputs['Diffuse'])
    return tree


def eevee_diffuse(tree, inputs, inverse_ao, ao_material_weight):
    ao_weight = math_node(
        tree, 'MULTIPLY', inverse_ao, ao_material_weight, at=(560, 500), label="Painted AO Weight",
    )
    diffuse = tree.nodes.new('ShaderNodeGroup')
    diffuse.node_tree = _eevee_diffuse_group()
    diffuse.location = (760, 500)
    for name in ('Base Color', SHADOW_COLOR_SOCKET, 'Surface Normal', STEPS_SOCKET, 'Metallic',
                 MASK_SOCKET, STRENGTH_SOCKET, FADE_ANGLE_SOCKET, SECTOR_ANGLE_SOCKET):
        tree.links.new(inputs[name], diffuse.inputs[name])
    tree.links.new(ao_weight, diffuse.inputs['AO Weight'])
    return diffuse.outputs['Diffuse']


def shadow_color(tree, inputs):
    nodes = tree.nodes
    link = tree.links.new

    tinted = nodes.new('ShaderNodeVectorMath')
    tinted.operation = 'MULTIPLY'
    tinted.location = (390, -650)
    link(inputs['Base Color'], tinted.inputs[0])
    link(inputs[SHADOW_COLOR_SOCKET], tinted.inputs[1])
    nonmetal = math_node(tree, 'SUBTRACT', 1, inputs['Metallic'], at=(390, -470))
    shadow = nodes.new('ShaderNodeEmission')
    shadow['pribambase_role'] = 'shadow-color'
    shadow.location = (590, -550)
    link(tinted.outputs['Vector'], shadow.inputs['Color'])
    link(nonmetal, shadow.inputs['Strength'])
    return shadow.outputs['Emission']
