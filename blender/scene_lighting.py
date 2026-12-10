"""Scene controls shared by the projected and older UV-based materials."""

import bpy
import numpy as np

from . import toon
from .rim_mask import (
    DEPTH_SCALE, DEPTH_SOCKET, FADE_ANGLE_SOCKET, MASK_SOCKET, SECTOR_ANGLE_SOCKET, STRENGTH_SOCKET, edge_depth,
)


SETTINGS = {
    toon.STEPS_SOCKET: "toon_steps",
    toon.SHADOW_COLOR_SOCKET: "shadow_color",
    STRENGTH_SOCKET: "rim_strength",
    FADE_ANGLE_SOCKET: "rim_fade_angle",
    SECTOR_ANGLE_SOCKET: "rim_sector_angle",
}
PROPERTIES = (*SETTINGS.values(), "rim_enabled", "rim_width")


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
    width = setting('rim_width', 1, -1620)
    threshold = toon.math_node(tree, 'ADD', width, .5, at=(-1210, -1620))
    depth = toon.math_node(tree, 'MULTIPLY', inputs[DEPTH_SOCKET], DEPTH_SCALE, at=(-1210, -1870))
    inside = toon.math_node(tree, 'GREATER_THAN', depth, .5, at=(-1010, -1870))
    band = toon.math_node(tree, 'LESS_THAN', depth, threshold, at=(-1010, -1620))
    mask = toon.math_node(tree, 'MULTIPLY', inside, band, at=(-810, -1620))
    inputs[MASK_SOCKET] = toon.math_node(tree, 'MAXIMUM', inputs[MASK_SOCKET], mask, at=(-610, -1620))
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


def _texture_depth(source, cache):
    if source not in cache:
        width, height = source.size
        pixels = np.empty((height, width, 4), dtype=np.float32)
        source.pixels.foreach_get(pixels.ravel())
        pixels[..., 3] = edge_depth(pixels[..., 3] > .5) / DEPTH_SCALE
        pixels[..., :3] = 0
        image = bpy.data.images.new("PB Rim Depth · " + source.name, width=width, height=height,
                                    alpha=True, is_data=True)
        image.alpha_mode = 'CHANNEL_PACKED'
        image.pixels.foreach_set(pixels.ravel())
        image.update()
        image.pack()
        cache[source] = image
    return cache[source]


def _depth_sampler(tree, channel, source, images):
    sampler = tree.nodes.new('ShaderNodeTexImage')
    sampler.label = "Rim Depth"
    sampler.location = (channel.location.x - 250, channel.location.y)
    sampler.image = _texture_depth(source, images)
    sampler.interpolation = 'Closest'
    sampler.extension = channel.extension
    if mapping := channel.inputs['Vector'].links:
        tree.links.new(mapping[0].from_socket, sampler.inputs['Vector'])
    return sampler.outputs['Alpha']


def _legacy_depth(tree, color, images, sockets):
    """Follow Base Color UVs and the frame switches in old exported materials."""
    if color in sockets:
        return sockets[color]
    node = color.node
    output = None
    if node.type == 'TEX_IMAGE' and node.image and all(node.image.size):
        output = _depth_sampler(tree, node, node.image, images)
    elif node.type == 'MIX_RGB' and node.blend_type == 'MIX':
        a, b = node.inputs[1].links, node.inputs[2].links
        if a and b:
            first = _legacy_depth(tree, a[0].from_socket, images, sockets)
            second = _legacy_depth(tree, b[0].from_socket, images, sockets)
            if first is not None and second is not None:
                mix = tree.nodes.new('ShaderNodeMix')
                mix.data_type = 'FLOAT'
                mix.label = "Rim Depth Frame"
                mix.location = (node.location.x, node.location.y - 220)
                mix.inputs['Factor'].default_value = node.inputs[0].default_value
                if factor := node.inputs[0].links:
                    tree.links.new(factor[0].from_socket, mix.inputs['Factor'])
                tree.links.new(first, mix.inputs['A'])
                tree.links.new(second, mix.inputs['B'])
                output = mix.outputs['Result']
    sockets[color] = output
    return output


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

    depth_links = master.inputs[DEPTH_SOCKET].links
    depth = depth_links[0].from_socket if depth_links else None
    if depth is None and (old_mask := master.inputs[MASK_SOCKET].links):
        source = old_mask[0].from_socket
        image = source.node.image if source.node.type == 'TEX_IMAGE' else None
        if image is not None:
            if image.get("pribambase_rim_depth"):
                depth = source
            elif image.get("pribambase_normal_role") == "material":
                reference = next((candidate for candidate in bpy.data.images
                                  if candidate.get("pribambase_normal_role") == "geometry-flat"
                                  and candidate.get("pribambase_normal_asset") == image.get("pribambase_normal_asset")
                                  and candidate.get("pribambase_normal_frame") == image.get("pribambase_normal_frame")
                                  and tuple(candidate.size) == tuple(image.size)), None)
                if reference is not None:
                    depth = _depth_sampler(tree, source.node, reference, images)
    if depth is None and (base := master.inputs['Base Color'].links):
        depth = _legacy_depth(tree, base[0].from_socket, images, {})
    if depth is not None:
        for link in list(master.inputs[MASK_SOCKET].links):
            tree.links.remove(link)
        master.inputs[MASK_SOCKET].default_value = 0
        tree.links.new(depth, master.inputs[DEPTH_SOCKET])

    output = next((node for node in tree.nodes if node.type == 'OUTPUT_MATERIAL' and node.target == 'EEVEE'), None)
    if output is None:
        output = tree.nodes.new('ShaderNodeOutputMaterial')
        output.target = 'EEVEE'
        output.location = (master.location.x + 250, master.location.y)
    tree.links.new(master.outputs['EEVEE Shader'], output.inputs['Surface'])
