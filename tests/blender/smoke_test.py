"""Blender-side smoke test for add-on import, registration, and cleanup."""

from __future__ import annotations

import importlib
import asyncio
import math
import socket
import struct
import sys
from pathlib import Path

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector


def script_arguments() -> list[str]:
    try:
        separator = sys.argv.index("--")
    except ValueError:
        return []
    return sys.argv[separator + 1 :]


def assert_property(owner: type, name: str, expected: bool) -> None:
    present = hasattr(owner, name)
    assert present is expected, f"{owner.__name__}.{name}: expected present={expected}"


def main() -> None:
    arguments = script_arguments()
    if len(arguments) != 2:
        raise RuntimeError("Expected the project and dependency paths after '--'.")

    project_root = Path(arguments[0]).resolve()
    dependencies = str(Path(arguments[1]).resolve())
    sys.path.insert(0, dependencies)
    sys.path.insert(0, str(project_root / "tools"))
    from addon_loader import ADDON_MODULE_NAME, load_addon_module

    addon = load_addon_module(project_root)

    assert addon.bl_info["name"] == "Pribambase"

    registered = False
    preferences_entry = None
    created_preferences = False
    try:
        addon.register()
        registered = True

        preferences_entry = bpy.context.preferences.addons.get(ADDON_MODULE_NAME)
        if preferences_entry is None:
            preferences_entry = bpy.context.preferences.addons.new()
            preferences_entry.module = ADDON_MODULE_NAME
            created_preferences = True

        for owner, name in (
            (bpy.types.Scene, "sb_state"),
            (bpy.types.Image, "sb_source"),
        ):
            assert_property(owner, name, True)
        assert_property(bpy.types.Image, "sb_scale", False)
        assert_property(bpy.types.Image, "sb_offset", False)

        state = bpy.context.scene.sb_state
        assert state.auto_render_current
        assert state.follow_frame
        assert state.guide_layer == "Pribambase Render"
        assert hasattr(bpy.ops.pribambase, "sync_start")
        assert hasattr(bpy.ops.pribambase, "projection_current")
        assert hasattr(bpy.ops.pribambase, "projection_recalculate")
        assert hasattr(bpy.ops.pribambase, "projection_restore_camera")
        assert hasattr(bpy.ops.pribambase, "projection_view_camera")
        assert hasattr(bpy.ops.pribambase, "projection_setup_material")
        assert hasattr(bpy.ops.pribambase, "normal_generate")
        assert not hasattr(state, "detail_brush_mode")
        assert not hasattr(state, "detail_preview_mode")
        projection = importlib.import_module(f"{ADDON_MODULE_NAME}.projection")
        scene = bpy.context.scene
        if projection.renderer_error(scene):
            try:
                projection.configure_renderer(scene)
            except RuntimeError as error:
                assert "Blender 5.3 or later with EEVEE" in str(error)
            else:
                raise AssertionError("An unsupported Blender was allowed to render a project")
            print(f"Pribambase rejected unsupported EEVEE on Blender {bpy.app.version_string}")
            return
        assert tuple(addon.bl_info["blender"]) <= tuple(bpy.app.version)
        density = projection.pixels_per_unit(scene)
        assert density == 32
        assert projection.project_world_point(Vector((1, 0, 0)), density) == (32, 0)
        cube = bpy.data.objects["Cube"]
        scene.frame_start = 1
        scene.frame_end = 2
        scene.frame_set(1)
        cube.scale = (1.0, 1.0, 1.0)
        cube.keyframe_insert(data_path="scale")
        scene.frame_set(2)
        cube.scale = (2.0, 1.0, 1.0)
        cube.keyframe_insert(data_path="scale")
        scene.frame_set(1)

        canvas = projection.calculate_animation_layout(scene)
        assert canvas.width >= 132, "Canvas did not include the largest animation frame at 32 px/unit"
        assert canvas.min_x <= 0 <= canvas.max_x
        assert canvas.min_y <= 0 <= canvas.max_y
        projection.set_state_layout(scene, canvas)

        resize_test = bpy.data.images.new(
            "PribambaseCanvasResize",
            width=2,
            height=3,
            alpha=True,
        )
        resize_pixels = [0.0] * (2 * 3 * 4)
        resize_pixels[0:4] = (1.0, 0.0, 0.0, 1.0)
        resize_test.pixels.foreach_set(resize_pixels)
        projection.resize_image_canvas(
            resize_test,
            projection.Layout(-1, -1, 1, 2),
            projection.Layout(-3, -4, 2, 3),
        )
        assert tuple(resize_test.size) == (5, 7)
        shifted_index = (3 * 5 + 2) * 4
        assert tuple(resize_test.pixels[shifted_index : shifted_index + 4]) == (
            1.0,
            0.0,
            0.0,
            1.0,
        )

        image = bpy.data.images.new(
            "PribambaseSmokeTexture",
            width=canvas.width,
            height=canvas.height,
            alpha=True,
        )
        scene.render.engine = 'CYCLES'
        scene.eevee.use_raytracing = True
        scene.eevee.use_fast_gi = True
        scene.eevee.use_shadows = False
        scene.eevee.indirect_light_intensity = 0.75
        material = projection.ensure_project_material(scene, image)
        assert scene.render.engine == 'BLENDER_EEVEE'
        assert not scene.eevee.use_raytracing and not scene.eevee.use_fast_gi
        assert scene.eevee.indirect_light_intensity == 0 and scene.eevee.use_shadows
        assert projection.assign_project_material(scene, material) == 1
        assert material.get("pribambase_project_material")
        assert any(
            node.get("pribambase_role") == "projection"
            for node in material.node_tree.nodes
        )
        orme = state.material_image
        assert orme is not None
        assert orme.colorspace_settings.name == "Non-Color"
        assert any(
            node.get("pribambase_role") == "orme" and node.image == orme
            for node in material.node_tree.nodes
        )
        master = next(
            node
            for node in material.node_tree.nodes
            if node.get("pribambase_role") == "master"
        )
        master_tree = master.node_tree
        assert material.get("pribambase_material_schema") == projection.PROJECT_MATERIAL_SCHEMA
        assert master_tree.name == projection.MASTER_GROUP_NAME
        assert master_tree.get("pribambase_material_schema") == projection.MASTER_GROUP_SCHEMA
        assert master_tree.get("pribambase_ao_mode") == "light-weighted-eevee"
        assert master.outputs.get("EEVEE Shader") is not None
        assert tuple(master.inputs["Shadow Color"].default_value) == (0.25, 0.25, 0.25, 1)
        assert master.inputs.get("Ambient Occlusion") is not None
        assert master.inputs.get("Roughness") is not None
        assert master.inputs.get("Metallic") is not None
        assert master.inputs.get("Emission Mask") is not None
        assert master.inputs.get("Emission Strength") is None
        assert not hasattr(state, "emission_strength")
        assert master.inputs.get("Surface Normal") is not None
        assert master.inputs["Toon Steps"].default_value == 6
        assert state.rim_enabled
        assert master.inputs["Rim Strength"].default_value == 1
        assert math.isclose(math.degrees(state.rim_fade_angle), 30, abs_tol=1e-4)
        assert master.inputs["Rim Fade Angle"].default_value == state.rim_fade_angle
        assert math.isclose(math.degrees(state.rim_sector_angle), 30, abs_tol=1e-4)
        assert master.inputs["Rim Sector Angle"].default_value == state.rim_sector_angle

        def role(name):
            return next(
                node
                for node in master_tree.nodes
                if node.get("pribambase_role") == name
            )

        def linked_from(socket, source_role):
            return any(
                link.from_node.get("pribambase_role") == source_role
                for link in socket.links
            )

        group_input = next(node for node in master_tree.nodes if node.type == 'GROUP_INPUT')
        eevee_pbr = role("eevee-pbr-lighting")
        for socket_name in ('Base Color', 'Roughness', 'Metallic', 'Surface Normal'):
            target = 'Normal' if socket_name == 'Surface Normal' else socket_name
            assert any(
                link.from_node == group_input and link.from_socket.name == socket_name
                for link in eevee_pbr.inputs[target].links
            )
        assert not any(
            link.to_node == eevee_pbr
            for link in group_input.outputs['Ambient Occlusion'].links
        ), "AO must not modify Base Color or another Principled input"
        assert any(
            link.from_node == group_input and link.from_socket.name == "Ambient Occlusion"
            for link in role("ao-inverse").inputs[1].links
        )
        assert any(
            link.from_node == group_input and link.from_socket.name == "Roughness"
            for link in role("ao-inverse-roughness").inputs[1].links
        )
        assert any(
            link.from_node == group_input and link.from_socket.name == "Metallic"
            for link in role("ao-smooth-metal").inputs[0].links
        )
        assert linked_from(role("ao-smooth-metal").inputs[1], "ao-inverse-roughness")
        assert linked_from(role("ao-material-weight").inputs[1], "ao-smooth-metal")
        assert linked_from(role("ao-by-material").inputs[1], "ao-material-weight")
        assert linked_from(role("ao-lit-color").inputs[1], "eevee-reflections")
        emission_color = role("emission-color")
        assert emission_color.operation == 'SCALE'
        assert emission_color.inputs[0].links[0].from_socket == group_input.outputs['Base Color']
        assert emission_color.inputs['Scale'].links[0].from_socket == group_input.outputs['Emission Mask']
        assert linked_from(role("eevee-final-color").inputs[2], "emission-color")
        assert linked_from(role("eevee-output").inputs['Color'], "eevee-final-color")
        output_targets = {
            node.get("pribambase_role"): node.target
            for node in material.node_tree.nodes
            if node.type == 'OUTPUT_MATERIAL'
        }
        assert output_targets == {"eevee-material-output": "EEVEE"}
        state.toon_steps = 8
        assert master.inputs["Toon Steps"].default_value == 8
        state.shadow_color = (0.125, 0.25, 0.5)
        assert tuple(master.inputs["Shadow Color"].default_value) == (0.125, 0.25, 0.5, 1)
        state.rim_strength = 0.75
        state.rim_fade_angle = math.radians(45)
        state.rim_sector_angle = math.radians(50)

        # Existing project materials are rebuilt in-place and keep their
        # scene-level controls when the add-on is reloaded.
        del state["shadow_color"]
        state["shadow_fill_strength"] = 0.5
        state["shadow_fill_color"] = (0.25, 0.5, 1)
        state["emission_strength"] = 3.5
        material["pribambase_material_schema"] = 14
        projection.update_project_material(scene)
        assert material.get("pribambase_material_schema") == projection.PROJECT_MATERIAL_SCHEMA
        master = next(
            node
            for node in material.node_tree.nodes
            if node.get("pribambase_role") == "master"
        )
        assert master.node_tree.name == projection.MASTER_GROUP_NAME
        assert master.inputs.get("Emission Strength") is None and "emission_strength" not in state
        assert master.inputs["Toon Steps"].default_value == 8
        assert tuple(state.shadow_color) == (0.125, 0.25, 0.5)
        assert tuple(master.inputs["Shadow Color"].default_value) == (0.125, 0.25, 0.5, 1)
        assert master.inputs["Rim Strength"].default_value == 0.75
        assert master.inputs["Rim Fade Angle"].default_value == state.rim_fade_angle
        assert master.inputs["Rim Sector Angle"].default_value == state.rim_sector_angle
        state.rim_fade_angle = 0
        assert master.inputs["Rim Fade Angle"].default_value == 0
        state.rim_strength = 1
        state.rim_fade_angle = math.radians(30)
        state.rim_sector_angle = math.radians(30)
        assert master.inputs["Rim Sector Angle"].default_value == state.rim_sector_angle

        normals = importlib.import_module(f"{ADDON_MODULE_NAME}.normals")
        # Smooth shading must not alter the polygon-normal geometric reference.
        for index, polygon in enumerate(cube.data.polygons):
            polygon.use_smooth = index % 2 == 0
        smoothing_flags = tuple(p.use_smooth for p in cube.data.polygons)
        reference = normals.generate_default(scene, force=True)
        assert tuple(reference.size) == (canvas.width, canvas.height)
        assert reference.colorspace_settings.name == "Non-Color"
        covered = np.asarray(reference.pixels[:], dtype=np.float32).reshape(-1, 4)
        covered = covered[covered[:, 3] > 0.5, :3] * 2 - 1
        assert len(covered) > 100
        assert np.allclose(np.linalg.norm(covered, axis=1), 1, atol=0.015)
        assert np.all(np.max(np.abs(covered), axis=1) > 0.98), "Bake used smoothed vertex normals"
        assert len({tuple(np.round(n, 2)) for n in covered}) >= 2
        message = normals.default_message(scene)
        assert message[:1] == b"D" and b"geometry-normal" in message
        assert normals.generate_default(scene) == reference, "Reference cache is not reused"
        reference_pixels = tuple(reference.pixels[:])
        smooth_reference = normals.default_image(scene, mode="SMOOTH")
        assert smooth_reference is not None and tuple(smooth_reference.size) == tuple(reference.size)
        assert smooth_reference.colorspace_settings.name == "Non-Color"
        assert not np.allclose(reference.pixels[:], smooth_reference.pixels[:]), "Smooth bake equals polygon bake"
        assert normals.material_image(scene) == smooth_reference
        assert tuple(p.use_smooth for p in cube.data.polygons) == smoothing_flags, "Bake changed mesh shading"
        assert b"geometry-normal-smooth" in normals.default_message(scene, mode="SMOOTH")

        raw = np.zeros((canvas.height, canvas.width, 4), dtype=np.uint8)
        raw[:] = (128, 128, 255, 255)
        raw[0, 0] = (255, 128, 128, 255)
        painted = normals.receive_painted(scene, canvas.width, canvas.height, 1, raw.ravel())
        assert painted.colorspace_settings.name == "Non-Color"
        top_left = (canvas.height - 1)*canvas.width*4
        assert np.allclose(painted.pixels[top_left:top_left+4], raw[0,0]/255, atol=1e-5)
        painted_pixels = tuple(painted.pixels[:])
        normals.generate_default(scene, force=True)
        assert tuple(painted.pixels[:]) == painted_pixels, "Reference rebuild overwrote artist paint"
        assert tuple(reference.pixels[:]) == reference_pixels
        normal_texture = next(n for n in material.node_tree.nodes
                              if n.get("pribambase_role") == "world-normal")
        normal_map = next(n for n in material.node_tree.nodes
                          if n.get("pribambase_role") == "world-normal-map")
        packed_normal = normal_texture.image
        assert packed_normal == normals.material_texture(scene) and packed_normal != painted
        assert packed_normal.alpha_mode == 'CHANNEL_PACKED'
        assert master.inputs.get("Rim Depth") is None
        assert master.inputs["Rim Mask"].links[0].from_socket == normal_texture.outputs["Alpha"]
        rgba = np.asarray(packed_normal.pixels[:]).reshape(canvas.height, canvas.width, 4)
        assert np.allclose(rgba[..., :3], np.asarray(painted_pixels).reshape(rgba.shape)[..., :3])
        silhouette = np.asarray(reference_pixels).reshape(rgba.shape)[..., 3] > .5
        neighbors = np.pad(silhouette, 1)
        interior = (neighbors[2:, 1:-1] & neighbors[:-2, 1:-1]
                    & neighbors[1:-1, 2:] & neighbors[1:-1, :-2])
        assert np.array_equal(rgba[..., 3], silhouette & ~interior)
        expanded = projection.Layout(canvas.min_x, canvas.min_y, canvas.max_x + 2, canvas.max_y + 2)
        projection.set_state_layout(scene, expanded)
        projection.update_project_material(scene)
        assert tuple(normal_texture.image.size) == (expanded.width, expanded.height)
        projection.set_state_layout(scene, canvas)
        projection.update_project_material(scene)
        assert tuple(normal_texture.image.size) == (canvas.width, canvas.height)
        assert normal_texture.interpolation == "Closest" and normal_map.space == "WORLD"
        assert normal_map.inputs['Strength'].default_value == 1.0
        assert not any("preview" in str(n.get("pribambase_role"))
                       for n in material.node_tree.nodes)
        state.apply_world_normal = False
        assert normal_map.inputs['Strength'].default_value == 0.0
        assert normal_texture.image == packed_normal
        state.apply_world_normal = True
        state.rim_enabled = False
        assert master.inputs["Rim Strength"].default_value == 0
        assert normal_texture.image == packed_normal
        state.rim_enabled = True

        # A second asset keeps its texture bindings when the old shader is upgraded.
        other_material = material.copy()
        other_nodes = {node.get("pribambase_role"): node for node in other_material.node_tree.nodes}
        other_master = other_nodes["master"]
        legacy_master = other_master.node_tree.copy()
        legacy_master.name = "PB_MasterShader_v11_Legacy"
        legacy_master.interface.new_socket(name='Emission Strength', in_out='INPUT', socket_type='NodeSocketFloat')
        legacy_master.interface.new_socket(name='Rim Depth', in_out='INPUT', socket_type='NodeSocketFloat')
        other_master.node_tree = legacy_master
        other_master.inputs['Emission Strength'].default_value = 0.75
        other_albedo = image.copy()
        other_orme = orme.copy()
        other_normal = packed_normal.copy()
        depth_pixels = rgba.copy()
        depth_pixels[..., 3] = (rgba[..., 3] + 2 * interior) / 255
        other_normal.pixels.foreach_set(depth_pixels.astype(np.float32).ravel())
        other_normal["pribambase_rim_depth"] = True
        other_nodes["world-normal"].image = other_normal
        for link in list(other_master.inputs["Rim Mask"].links):
            other_material.node_tree.links.remove(link)
        other_material.node_tree.links.new(other_nodes["world-normal"].outputs["Alpha"],
                                          other_master.inputs["Rim Depth"])
        other_nodes["albedo"].image = other_albedo
        other_nodes["orme"].image = other_orme
        other_mesh = bpy.data.meshes.new("Other Asset")
        other_mesh.materials.append(other_material)
        other_object = bpy.data.objects.new("Other Asset", other_mesh)
        scene.collection.objects.link(other_object)
        state.shadow_color = (0.25, 0.25, 0.5)
        assert other_master.node_tree == master.node_tree
        assert other_master.inputs.get('Emission Strength') is None
        assert other_nodes["albedo"].image == other_albedo
        assert other_nodes["orme"].image == other_orme
        assert other_master.inputs['Base Color'].links[0].from_node == other_nodes["albedo"]
        assert other_master.inputs['Emission Mask'].links[0].from_node == other_nodes["orme"]
        assert other_master.inputs['Rim Mask'].links[0].from_node == other_nodes["world-normal"]
        assert np.allclose(np.asarray(other_normal.pixels[:]).reshape(rgba.shape), rgba)
        bpy.data.objects.remove(other_object, do_unlink=True)
        bpy.data.meshes.remove(other_mesh)
        bpy.data.materials.remove(other_material)
        bpy.data.images.remove(other_normal)

        # Per-frame binding never displays the preceding frame's painted map.
        scene.frame_set(2)
        assert normals.painted_image(scene) is None
        assert normals.material_image(scene) is None
        normals.generate_default(scene)
        assert normal_texture.image == normals.material_texture(scene)
        normals.generate_default(scene, 1, force=True)
        assert scene.frame_current == 2, "Off-screen reference bake changed the active frame"
        assert normal_texture.image == normals.material_texture(scene)
        assert tuple(p.use_smooth for p in cube.data.polygons) == smoothing_flags
        scene.frame_set(1)
        projection.update_project_material(scene)
        assert normal_texture.image == packed_normal
        try:
            normals.generate_default(scene, scene.frame_end+1)
        except RuntimeError:
            pass
        else:
            raise AssertionError("Accepted an out-of-range normal frame")

        legacy = bpy.data.images.new("LegacyNormal", width=2, height=2)
        legacy["pribambase_detail_role"] = "world-normal-source"
        legacy["pribambase_detail_asset"] = normals._asset(scene)
        state["detail_brush_mode"] = "BULGE"
        state["apply_generated_normal"] = False
        state.normal_schema = 0
        assert normals.migrate_scene(scene)
        assert bpy.data.images.get("LegacyNormal") is None
        assert "detail_brush_mode" not in state and "apply_generated_normal" not in state
        assert not state.apply_world_normal
        assert normals.painted_image(scene) == painted
        assert not normals.migrate_scene(scene), "Migration must be idempotent"
        state.apply_world_normal = True

        preferences_entry.preferences.skip_modal = True
        image_name = image.name.encode("utf-8")
        disabled_pixels = bytes((204, 204, 204, 255)) * (canvas.width * canvas.height)
        restored_pixels = bytes((17, 34, 51, 255)) * (canvas.width * canvas.height)

        def image_message(pixels):
            return (
                b"I"
                + struct.pack("<HHI", canvas.width, canvas.height, len(image_name))
                + image_name
                + struct.pack("<I", len(pixels))
                + pixels
            )

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(addon.addon.handlers.process(image_message(disabled_pixels)))
        assert all(abs(value - 204 / 255) < 1e-5 for value in image.pixels[:3])
        loop.run_until_complete(addon.addon.handlers.process(image_message(restored_pixels)))
        assert all(
            abs(actual - expected) < 1e-5
            for actual, expected in zip(image.pixels[:3], (17 / 255, 34 / 255, 51 / 255))
        ), "A re-enabled Base Color texture was not restored in Blender"

        channel_pixels = bytes((255, 64, 128, 32)) * (canvas.width * canvas.height)
        channel = b"orme"
        source = b"roundtrip_texture.aseprite"
        channel_message = (
            b"P"
            + struct.pack("<HHI", canvas.width, canvas.height, 1)
            + struct.pack("<I", len(channel))
            + channel
            + struct.pack("<I", len(source))
            + source
            + struct.pack("<I", len(channel_pixels))
            + channel_pixels
        )
        loop.run_until_complete(addon.addon.handlers.process(channel_message))
        assert state.material_frame == 1
        received = tuple(orme.pixels[:4])
        assert all(
            abs(actual - expected) < 1e-5
            for actual, expected in zip(received, (1.0, 64 / 255, 128 / 255, 32 / 255))
        ), received

        normal_channel = b"world-normal"
        normal_payload = bytes((255, 128, 128, 255)) * (canvas.width*canvas.height)
        normal_message = (b"P" + struct.pack("<HHI", canvas.width, canvas.height, 1)
                          + struct.pack("<I", len(normal_channel)) + normal_channel
                          + struct.pack("<I", len(source)) + source
                          + struct.pack("<I", len(normal_payload)) + normal_payload)
        loop.run_until_complete(addon.addon.handlers.process(normal_message))
        assert np.allclose(normals.painted_image(scene).pixels[:4], (1,128/255,128/255,1))

        rim = np.zeros((canvas.height, canvas.width), dtype=np.uint8)
        rim[0, 0], rim[-1, -1] = 128, 255
        rim_channel = b"rim-mask"
        for frame, values in ((1, rim), (2, np.zeros_like(rim))):
            rim_payload = values.tobytes()
            rim_message = (b"P" + struct.pack("<HHI", canvas.width, canvas.height, frame)
                           + struct.pack("<I", len(rim_channel)) + rim_channel
                           + struct.pack("<I", len(source)) + source
                           + struct.pack("<I", len(rim_payload)) + rim_payload)
            loop.run_until_complete(addon.addon.handlers.process(rim_message))
        for frame, values in ((2, np.zeros_like(rim)), (1, rim)):
            scene.frame_set(frame)
            projection.update_project_material(scene)
            pixels = np.asarray(normal_texture.image.pixels[:]).reshape(rgba.shape)
            assert np.array_equal(np.rint(pixels[::-1, :, 3] * 255).astype(np.uint8), values)
        assert np.allclose(pixels[..., :3], (1, 128/255, 128/255))
        normals.generate_default(scene, force=True)
        pixels = np.asarray(normal_texture.image.pixels[:]).reshape(rgba.shape)
        assert np.array_equal(np.rint(pixels[::-1, :, 3] * 255).astype(np.uint8), rim)

        camera = projection.restore_projection_camera(scene)
        assert camera.data.type == 'ORTHO'
        assert scene.render.resolution_x == canvas.width
        assert scene.render.resolution_y == canvas.height
        assert math.isclose(
            scene.render.filter_size,
            projection.PIXEL_FILTER_SIZE,
            rel_tol=1e-6,
        )
        for pixel, expected in (
            ((canvas.min_x, canvas.min_y), (0.0, 0.0)),
            ((canvas.max_x, canvas.max_y), (1.0, 1.0)),
        ):
            projected_y = pixel[1] / density
            point = Vector(
                (
                    pixel[0] / density,
                    projected_y * math.sin(projection.PROJECTION_ELEVATION),
                    projected_y * math.cos(projection.PROJECTION_ELEVATION),
                )
            )
            ndc = world_to_camera_view(scene, camera, point)
            details = (
                pixel,
                expected,
                tuple(ndc),
                canvas,
                (scene.render.resolution_x, scene.render.resolution_y),
                camera.data.ortho_scale,
                tuple(camera.scale),
                tuple(camera.matrix_world.normalized().inverted() @ point),
            )
            assert abs(ndc.x - expected[0]) < 1e-5, details
            assert abs(ndc.y - expected[1]) < 1e-5, details

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            preferences_entry.preferences.port = probe.getsockname()[1]
        preferences_entry.preferences.localhost = True

        assert bpy.ops.pribambase.start_server() == {"FINISHED"}
        assert addon.addon.server_up
        assert not addon.addon.connected
        assert bpy.ops.pribambase.stop_server() == {"FINISHED"}
        assert not addon.addon.server_up

        state.sprite_path = str(project_root / "examples" / "roundtrip" / "roundtrip_texture.aseprite")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            preferences_entry.preferences.port = probe.getsockname()[1]
        assert bpy.ops.pribambase.sync_start() == {"FINISHED"}
        assert addon.addon.server_up
        workspace = importlib.import_module(f"{ADDON_MODULE_NAME}.workspace")
        util = importlib.import_module(f"{ADDON_MODULE_NAME}.util")

        class ModalProbe(util.ModalExecuteMixin):
            def __init__(self):
                self.timer = object()
                self.applied = 0

            def modal_execute(self, _context):
                self.applied += 1
                return {"FINISHED"}

        class WindowManagerProbe:
            def __init__(self):
                self.removed = []

            def event_timer_remove(self, timer):
                self.removed.append(timer)

        class ContextProbe:
            def __init__(self):
                self.window_manager = WindowManagerProbe()

        class EventProbe:
            def __init__(self, event_type):
                self.type = event_type

        modal_probe = ModalProbe()
        context_probe = ContextProbe()
        assert modal_probe.modal(context_probe, EventProbe("MOUSEMOVE")) == {"RUNNING_MODAL"}
        assert modal_probe.applied == 0
        assert modal_probe.modal(
            context_probe,
            EventProbe("TIMER"),
        ) == {"FINISHED"}
        assert modal_probe.applied == 1
        assert context_probe.window_manager.removed == [modal_probe.timer]

        state.projection_bounds_dirty = True
        assert bpy.ops.pribambase.projection_recalculate() == {"FINISHED"}
        bpy.context.view_layer.update()
        assert not state.projection_bounds_dirty, (
            "A material refresh brought the bounds warning back after recalculation"
        )

        class Update:
            def __init__(self, item, *, geometry=False, transform=False, shading=False):
                self.id = item
                self.is_updated_geometry = geometry
                self.is_updated_transform = transform
                self.is_updated_shading = shading

        shading_updates = (
            Update(cube, shading=True),
            Update(cube.data, shading=True),
            Update(material, shading=True),
        )
        assert not workspace._projection_bounds_changed(scene, shading_updates)
        assert workspace._projection_bounds_changed(
            scene,
            (Update(cube, transform=True),),
        )

        class Depsgraph:
            def __init__(self, updates):
                self.updates = updates

        state.projection_bounds_dirty = False
        workspace.on_depsgraph_update(scene, Depsgraph(shading_updates))
        assert not state.projection_bounds_dirty
        workspace.on_depsgraph_update(
            scene,
            Depsgraph((Update(cube, transform=True),)),
        )
        assert state.projection_bounds_dirty
        projection.set_state_layout(scene, canvas)

        workspace.mark_current_frame_dirty(bpy.context.scene)
        assert workspace.dirty_frames() == (bpy.context.scene.frame_current,)
        assert bpy.ops.pribambase.sync_stop() == {"FINISHED"}
        assert not addon.addon.server_up
        assert workspace.dirty_frames() == ()
        loop.close()
    finally:
        if addon.addon.server_up:
            addon.addon.stop_server()
        if created_preferences:
            bpy.context.preferences.addons.remove(preferences_entry)
        if registered:
            addon.unregister()

    for owner, name in (
        (bpy.types.Scene, "sb_state"),
        (bpy.types.Image, "sb_source"),
    ):
        assert_property(owner, name, False)

    print(f"Pribambase smoke test passed on Blender {bpy.app.version_string}")


main()
