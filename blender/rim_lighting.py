"""Camera-facing rim masks with per-light illumination and visibility in Cycles."""

import math

import bpy

from .rim_mask import FADE_ANGLE_SOCKET, MASK_SOCKET, SECTOR_ANGLE_SOCKET, STRENGTH_SOCKET
from .toon import math_node, rim_backlight_weight, rim_sector_weight


CYCLES_COLOR_SOCKET = "Cycles Rim Color"
CYCLES_SUPPORTED = hasattr(bpy.types, 'ShaderNodeRaycast')
_SHADOW_BIAS = 0.0001


def _vector(tree, op, a, b=None, *, at):
    node = tree.nodes.new('ShaderNodeVectorMath')
    node.operation = op
    node.location = at
    tree.links.new(a, node.inputs[0])
    if b is not None:
        tree.links.new(b, node.inputs['Scale'] if op == 'SCALE' else node.inputs[1])
    return node.outputs['Value' if op in {'DOT_PRODUCT', 'LENGTH'} else 'Vector']


def _drive(socket, owner, prop, transform=None):
    driver = socket.driver_add('default_value').driver
    driver.type = 'AVERAGE'
    variable = driver.variables.new()
    target = variable.targets[0]
    if transform is None:
        target.id_type = 'LIGHT'
        target.id = owner
        target.data_path = prop
    else:
        variable.type = 'TRANSFORMS'
        target.id = owner
        target.transform_type = transform
        target.transform_space = 'WORLD_SPACE'
        target.rotation_mode = 'XYZ'


def _transform(tree, obj, kind, at):
    node = tree.nodes.new('ShaderNodeCombineXYZ')
    node.label = f'{obj.name} · {kind}'
    node.location = at
    for axis, socket in zip('XYZ', node.inputs):
        _drive(socket, obj, None, f'{kind}_{axis}')
    return node.outputs[0]


def _value(tree, light, prop, at):
    node = tree.nodes.new('ShaderNodeValue')
    node.label = prop.replace('_', ' ').capitalize()
    node.location = at
    _drive(node.outputs[0], light, prop)
    return node.outputs[0]


def _light_axis(tree, obj):
    rotation = tree.nodes.new('ShaderNodeVectorRotate')
    rotation.rotation_type = 'EULER_XYZ'
    rotation.location = (-820, 120)
    rotation.inputs['Vector'].default_value = (0, 0, 1)
    tree.links.new(_transform(tree, obj, 'ROT', (-1030, 120)), rotation.inputs['Rotation'])
    return rotation.outputs[0]


def _spot_attenuation(tree, light, facing):
    half_size = math_node(tree, 'MULTIPLY', _value(tree, light, 'spot_size', (-710, -400)), .5,
                          at=(-510, -400))
    outer = math_node(tree, 'COSINE', half_size, at=(-310, -400))
    ramp_width = math_node(tree, 'SUBTRACT', 1, outer, at=(-120, -500))
    ramp_width = math_node(tree, 'MULTIPLY', ramp_width,
                          _value(tree, light, 'spot_blend', (-510, -600)), at=(70, -500))
    ramp_width = math_node(tree, 'MAXIMUM', ramp_width, 1e-6, at=(260, -500))
    inner = math_node(tree, 'ADD', outer, ramp_width, at=(450, -500))
    ramp = tree.nodes.new('ShaderNodeMapRange')
    ramp.interpolation_type = 'SMOOTHSTEP'
    ramp.clamp = True
    ramp.location = (640, -450)
    for value, key in ((facing, 'Value'), (outer, 'From Min'), (inner, 'From Max')):
        tree.links.new(value, ramp.inputs[key])
    return ramp.outputs['Result']


def _light_radiance(tree, obj, position, normal, view, shadow_origin, mask, fade_angle, sector_angle, y):
    # A frame-independent group keeps each light's graph readable and allows
    # its animated world transforms and datablock properties to remain drivers.
    light = obj.data
    graph = bpy.data.node_groups.new('PB Rim Light · ' + obj.name, 'ShaderNodeTree')
    for name in ('Position', 'Normal', 'View', 'Shadow Origin'):
        graph.interface.new_socket(name=name, in_out='INPUT', socket_type='NodeSocketVector')
    graph.interface.new_socket(name='Mask', in_out='INPUT', socket_type='NodeSocketFloat')
    graph.interface.new_socket(name=FADE_ANGLE_SOCKET, in_out='INPUT', socket_type='NodeSocketFloat')
    graph.interface.new_socket(name=SECTOR_ANGLE_SOCKET, in_out='INPUT', socket_type='NodeSocketFloat')
    graph.interface.new_socket(name='Radiance', in_out='OUTPUT', socket_type='NodeSocketColor')
    source = graph.nodes.new('NodeGroupInput')
    source.location = (-1030, 500)
    inputs = source.outputs
    axis = _light_axis(graph, obj) if light.type != 'POINT' else None
    if light.type == 'SUN':
        direction = axis
        distance = 1e6
        falloff = 1 / math.pi
    else:
        location = _transform(graph, obj, 'LOC', (-1030, -180))
        delta = _vector(graph, 'SUBTRACT', location, inputs['Position'], at=(-820, -140))
        direction = _vector(graph, 'NORMALIZE', delta, at=(-615, -120))
        distance = _vector(graph, 'LENGTH', delta, at=(-615, -320))
        distance_sq = math_node(graph, 'MULTIPLY', distance, distance, at=(-410, -120))
        falloff = math_node(graph, 'MAXIMUM', distance_sq, .0001, at=(-210, -120))
        falloff = math_node(graph, 'DIVIDE', 1 / (4 * math.pi ** 2), falloff, at=(0, -120))
        if light.type in {'SPOT', 'AREA'}:
            facing = _vector(graph, 'DOT_PRODUCT', direction, axis, at=(-500, 140))
            cone = (_spot_attenuation(graph, light, facing) if light.type == 'SPOT'
                    else math_node(graph, 'MAXIMUM', facing, 0, at=(-310, 120)))
            falloff = math_node(graph, 'MULTIPLY', falloff, cone, at=(840, -100))

    view_angle = _vector(graph, 'DOT_PRODUCT', direction, inputs['View'], at=(-430, 520))
    behind = rim_backlight_weight(graph, view_angle, inputs[FADE_ANGLE_SOCKET], at=(-220, 780))
    cosine = _vector(graph, 'DOT_PRODUCT', direction, inputs['Normal'], at=(-430, 320))
    incidence = math_node(graph, 'MAXIMUM', cosine, 0, at=(-230, 320))
    gate = math_node(graph, 'MULTIPLY', inputs['Mask'], behind, at=(-30, 520))
    weight = math_node(graph, 'MULTIPLY', gate, incidence, at=(170, 520))
    sector = rim_sector_weight(
        graph, inputs['View'], direction, inputs['Normal'], inputs[SECTOR_ANGLE_SOCKET],
        at=(460, 1550),
    )
    weight = math_node(graph, 'MULTIPLY', weight, sector, at=(170, 730))

    # A zero length skips the shadow ray away from the band or in front light.
    shadows = _value(graph, light, 'use_shadow', (170, 260))
    lit = math_node(graph, 'GREATER_THAN', weight, 0, at=(370, 520))
    trace = math_node(graph, 'MULTIPLY', lit, shadows, at=(570, 520))
    ray_length = math_node(graph, 'MULTIPLY', trace, distance, at=(770, 520))
    ray = graph.nodes.new('ShaderNodeRaycast')
    ray.location = (970, 520)
    graph.links.new(inputs['Shadow Origin'], ray.inputs['Position'])
    graph.links.new(direction, ray.inputs['Direction'])
    graph.links.new(ray_length, ray.inputs['Length'])
    visible = math_node(graph, 'SUBTRACT', 1, ray.outputs['Is Hit'], at=(1160, 520))
    weight = math_node(graph, 'MULTIPLY', visible, weight, at=(1360, 520))
    power = _value(graph, light, 'energy', (970, 190))
    diffuse = _value(graph, light, 'diffuse_factor', (970, 20))
    energy = math_node(graph, 'MULTIPLY', power, diffuse, at=(1160, 200))
    if hasattr(light, 'exposure'):
        exposure = _value(graph, light, 'exposure', (970, -150))
        multiplier = math_node(graph, 'POWER', 2, exposure, at=(1160, -150))
        energy = math_node(graph, 'MULTIPLY', energy, multiplier, at=(1360, 200))
    strength = math_node(graph, 'MULTIPLY', energy, falloff, at=(1550, 200))
    strength = math_node(graph, 'MULTIPLY', strength, weight, at=(1740, 520))
    color = graph.nodes.new('ShaderNodeCombineXYZ')
    color.label = 'Light color'
    color.location = (1550, 0)
    for index, socket in enumerate(color.inputs):
        _drive(socket, light, f'color[{index}]')
    radiance = _vector(graph, 'SCALE', color.outputs[0], strength, at=(1940, 520))
    output = graph.nodes.new('NodeGroupOutput')
    output.location = (2140, 520)
    graph.links.new(radiance, output.inputs[0])

    group = tree.nodes.new('ShaderNodeGroup')
    group.node_tree = graph
    group.location = (120, y)
    for name, value in zip(
        ('Position', 'Normal', 'View', 'Shadow Origin', 'Mask', FADE_ANGLE_SOCKET, SECTOR_ANGLE_SOCKET),
        (position, normal, view, shadow_origin, mask, fade_angle, sector_angle),
    ):
        tree.links.new(value, group.inputs[name])
    return group.outputs['Radiance']


def _cycles_lights_tree(lights):
    tree = bpy.data.node_groups.new('PB Cycles Rim Lighting', 'ShaderNodeTree')
    tree.interface.new_socket(name='Surface Normal', in_out='INPUT', socket_type='NodeSocketVector')
    tree.interface.new_socket(name='Mask', in_out='INPUT', socket_type='NodeSocketFloat')
    tree.interface.new_socket(name=FADE_ANGLE_SOCKET, in_out='INPUT', socket_type='NodeSocketFloat')
    tree.interface.new_socket(name=SECTOR_ANGLE_SOCKET, in_out='INPUT', socket_type='NodeSocketFloat')
    tree.interface.new_socket(name='Radiance', in_out='OUTPUT', socket_type='NodeSocketColor')
    inputs = tree.nodes.new('NodeGroupInput')
    inputs.location = (-850, 350)
    geometry = tree.nodes.new('ShaderNodeNewGeometry')
    geometry.location = (-850, 100)
    normal = _vector(tree, 'NORMALIZE', inputs.outputs['Surface Normal'], at=(-640, 320))
    bias = tree.nodes.new('ShaderNodeVectorMath')
    bias.operation = 'SCALE'
    bias.location = (-640, -210)
    bias.inputs['Scale'].default_value = _SHADOW_BIAS
    tree.links.new(geometry.outputs['True Normal'], bias.inputs[0])
    origin = _vector(tree, 'ADD', geometry.outputs['Position'], bias.outputs['Vector'], at=(-430, -160))
    light_path = tree.nodes.new('ShaderNodeLightPath')
    light_path.location = (-850, -470)
    mask = math_node(tree, 'MULTIPLY', inputs.outputs['Mask'], light_path.outputs['Is Camera Ray'],
                     at=(-420, 400))
    radiance = None
    for index, obj in enumerate(lights):
        y = 400 - 250 * index
        contribution = _light_radiance(
            tree, obj, geometry.outputs['Position'], normal, geometry.outputs['Incoming'],
            origin, mask, inputs.outputs[FADE_ANGLE_SOCKET], inputs.outputs[SECTOR_ANGLE_SOCKET], y,
        )
        radiance = contribution if radiance is None else _vector(
            tree, 'ADD', radiance, contribution, at=(340, y),
        )
    output = tree.nodes.new('NodeGroupOutput')
    output.location = (540, 400)
    output.inputs[0].default_value = (0, 0, 0, 1)
    if radiance is not None:
        tree.links.new(radiance, output.inputs[0])
    return tree


def discard_lights_tree(tree):
    if tree is None or tree.users or not tree.get('pribambase_rim_lights'):
        return
    groups = [node.node_tree for node in tree.nodes if node.type == 'GROUP']
    bpy.data.node_groups.remove(tree)
    for group in groups:
        if group.users == 0:
            bpy.data.node_groups.remove(group)


def sync_cycles_lights(scene, tree, master, normal, mask):
    if not CYCLES_SUPPORTED:
        return
    state = scene.sb_state
    layer = bpy.context.view_layer if bpy.context.scene == scene else None
    lights = tuple(obj for obj in (layer.objects if layer else scene.objects)
                   if obj.type == 'LIGHT' and obj.data.type in {'SUN', 'POINT', 'SPOT', 'AREA'}
                   and not obj.hide_render) if state.rim_enabled and state.rim_strength else ()
    group = next((node for node in tree.nodes if node.get('pribambase_role') == 'cycles-rim'), None)
    if not lights:
        if group is not None:
            old = group.node_tree
            tree.nodes.remove(group)
            discard_lights_tree(old)
        return
    signature = repr([(obj.session_uid, obj.data.session_uid, obj.data.type) for obj in lights])
    if (group is not None and group.node_tree is not None
            and group.node_tree.get('pribambase_rim_lights') == signature
            and group.inputs.get(SECTOR_ANGLE_SOCKET) is not None):
        _set_angles(group, state)
        return
    old = group.node_tree if group is not None else None
    if group is None:
        group = tree.nodes.new('ShaderNodeGroup')
        group['pribambase_role'] = 'cycles-rim'
        group.location = (260, -315)
    group.node_tree = _cycles_lights_tree(lights)
    group.node_tree['pribambase_rim_lights'] = signature
    _set_angles(group, state)
    tree.links.new(normal, group.inputs['Surface Normal'])
    tree.links.new(mask, group.inputs['Mask'])
    tree.links.new(group.outputs['Radiance'], master.inputs[CYCLES_COLOR_SOCKET])
    discard_lights_tree(old)


def _set_angles(group, state):
    for socket, angle in ((FADE_ANGLE_SOCKET, state.rim_fade_angle),
                          (SECTOR_ANGLE_SOCKET, state.rim_sector_angle)):
        if group.inputs[socket].default_value != angle:
            group.inputs[socket].default_value = angle
