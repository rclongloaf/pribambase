"""Scene controls shared by the projected and older UV-based materials."""

import bpy
import numpy as np

from . import toon
from .rim_mask import DEFAULT_WIDTH, FADE_ANGLE_SOCKET, MASK_SOCKET, SECTOR_ANGLE_SOCKET, STRENGTH_SOCKET, inner_band


SETTINGS = {
    toon.STEPS_SOCKET: "toon_steps",
    toon.SHADOW_COLOR_SOCKET: "shadow_color",
    STRENGTH_SOCKET: "rim_strength",
    FADE_ANGLE_SOCKET: "rim_fade_angle",
    SECTOR_ANGLE_SOCKET: "rim_sector_angle",
}
PROPERTIES = (*SETTINGS.values(), "rim_enabled")


def shader_inputs(tree, group_input):
    """Use the render scene's values, with material fallbacks outside Pribambase."""
    inputs = dict(group_input.outputs.items())
    nodes, link = tree.nodes, tree.links.new

    def setting(name, fallback, row, *, color=False):
        source = nodes.new('ShaderNodeAttribute')
        source.attribute_type = 'VIEW_LAYER'
        source.attribute_name = 'sb_state.' + name
        source.location = (-1650, row)
        mix = nodes.new('ShaderNodeMixRGB' if color else 'ShaderNodeMix')
        mix.location = (-1430, row)
        if color:
            factor, original, value = mix.inputs[:3]
        else:
            mix.data_type = 'FLOAT'
            factor, original, value = (mix.inputs[key] for key in ('Factor', 'A', 'B'))
        link(source.outputs['Alpha'], factor)
        if isinstance(fallback, bpy.types.NodeSocket):
            link(fallback, original)
        else:
            original.default_value = fallback
        link(source.outputs['Color' if color else 'Fac'], value)
        return mix.outputs[0]

    for row, (socket, name) in enumerate(SETTINGS.items()):
        inputs[socket] = setting(name, inputs[socket], -270 * row, color=socket == toon.SHADOW_COLOR_SOCKET)

    enabled = setting('rim_enabled', 1, -1350)
    inputs[STRENGTH_SOCKET] = toon.math_node(tree, 'MULTIPLY', inputs[STRENGTH_SOCKET], enabled,
                                           at=(-1210, -1350))
    return inputs


def materials(scene):
    """Find Pribambase master nodes on used materials, including collection instances."""
    collections = {scene.collection}
    visited = set()
    seen = set()
    while collections:
        collection = collections.pop()
        visited.add(collection)
        for obj in collection.all_objects:
            if obj.instance_collection and obj.instance_collection not in visited:
                collections.add(obj.instance_collection)
            for slot in obj.material_slots:
                material = slot.material
                if material is None or material in seen or not material.use_nodes:
                    continue
                seen.add(material)
                for node in material.node_tree.nodes:
                    if (node.type == 'GROUP' and node.node_tree
                            and node.node_tree.name.startswith("PB_MasterShader_")):
                        yield material, node
                        break


def _texture_mask(source, cache):
    if source not in cache:
        width, height = source.size
        pixels = np.empty((height, width, 4), dtype=np.float32)
        source.pixels.foreach_get(pixels.ravel())
        pixels[..., 3] = inner_band(pixels[..., 3] > .5, DEFAULT_WIDTH)
        pixels[..., :3] = 0
        image = bpy.data.images.new("PB Rim Mask · " + source.name, width=width, height=height,
                                    alpha=True, is_data=True)
        image.alpha_mode = 'CHANNEL_PACKED'
        image.pixels.foreach_set(pixels.ravel())
        image.update()
        image.pack()
        cache[source] = image
    return cache[source]


def _mask_sampler(tree, channel, source, images):
    sampler = tree.nodes.new('ShaderNodeTexImage')
    sampler.label = "Rim Mask"
    sampler.location = (channel.location.x - 250, channel.location.y)
    sampler.image = _texture_mask(source, images)
    sampler.interpolation = 'Closest'
    sampler.extension = channel.extension
    if mapping := channel.inputs['Vector'].links:
        tree.links.new(mapping[0].from_socket, sampler.inputs['Vector'])
    return sampler.outputs['Alpha']


def _legacy_mask(tree, color, images, sockets):
    """Follow Base Color UVs and the frame switches in old exported materials."""
    if color in sockets:
        return sockets[color]
    node = color.node
    output = None
    if node.type == 'TEX_IMAGE' and node.image and all(node.image.size):
        output = _mask_sampler(tree, node, node.image, images)
    elif node.type == 'MIX_RGB' and node.blend_type == 'MIX':
        a, b = node.inputs[1].links, node.inputs[2].links
        if a and b:
            first = _legacy_mask(tree, a[0].from_socket, images, sockets)
            second = _legacy_mask(tree, b[0].from_socket, images, sockets)
            if first is not None and second is not None:
                mix = tree.nodes.new('ShaderNodeMix')
                mix.data_type = 'FLOAT'
                mix.label = "Rim Mask Frame"
                mix.location = (node.location.x, node.location.y - 220)
                mix.inputs['Factor'].default_value = node.inputs[0].default_value
                if factor := node.inputs[0].links:
                    tree.links.new(factor[0].from_socket, mix.inputs['Factor'])
                tree.links.new(first, mix.inputs['A'])
                tree.links.new(second, mix.inputs['B'])
                output = mix.outputs['Result']
    sockets[color] = output
    return output


def _upgrade_depth_image(image):
    if not image.get("pribambase_rim_depth"):
        return
    pixels = np.asarray(image.pixels[:], dtype=np.float32).reshape(-1, 4)
    pixels[:, 3] = np.rint(pixels[:, 3] * 255) == 1
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    image.pack()
    del image["pribambase_rim_depth"]


def upgrade_material(material, master, current, images):
    """Refresh the shared shader while retaining the asset's existing input links."""
    tree = material.node_tree
    inputs = {}
    for socket in master.inputs:
        if hasattr(socket, 'default_value'):
            value = socket.default_value
            default = tuple(value) if socket.type in {'RGBA', 'VECTOR'} else value
            inputs[socket.name] = (default, socket.links[0].from_socket if socket.is_linked else None)
    master.node_tree = current
    for name, (value, source) in inputs.items():
        if target := master.inputs.get(name):
            target.default_value = value
            if source is not None:
                tree.links.new(source, target)
    if not master.inputs['Surface Normal'].is_linked:
        geometry = tree.nodes.new('ShaderNodeNewGeometry')
        geometry.location = (master.location.x - 230, master.location.y - 350)
        tree.links.new(geometry.outputs['Normal'], master.inputs['Surface Normal'])

    mask = master.inputs[MASK_SOCKET]
    former_mask = inputs.get(MASK_SOCKET, (0, None))[1]
    former_depth = inputs.get("Rim Depth", (0, None))[1]
    source = former_mask or former_depth
    image = source.node.image if source is not None and source.node.type == 'TEX_IMAGE' else None
    if image is not None and image.get("pribambase_normal_role") == "material":
        _upgrade_depth_image(image)
        tree.links.new(source, mask)
    elif not mask.is_linked and mask.default_value == 0 and (base := master.inputs['Base Color'].links):
        source = _legacy_mask(tree, base[0].from_socket, images, {})
        if source is not None:
            tree.links.new(source, mask)

    output = next((node for node in tree.nodes if node.type == 'OUTPUT_MATERIAL' and node.target == 'EEVEE'), None)
    if output is None:
        output = tree.nodes.new('ShaderNodeOutputMaterial')
        output.target = 'EEVEE'
        output.location = (master.location.x + 250, master.location.y)
    tree.links.new(master.outputs['EEVEE Shader'], output.inputs['Surface'])
