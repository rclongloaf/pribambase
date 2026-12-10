"""Polygon-normal references from Blender; artist normal textures arrive from Aseprite."""

from __future__ import annotations

import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

import bpy
import numpy as np

from . import projection, util
from .addon import addon
from .messaging import encode
from .rim_mask import DEFAULT_WIDTH, inner_band

SCHEMA = 1
REFERENCE_MODES = ("FLAT", "SMOOTH")
BAKE_MATERIAL_NAME = "PB_GeometryNormalBake_v3"
_generating = False
_dirty: set[tuple[int, int]] = set()
_default_rim_masks = {}
_material_bindings = {}


def is_generating() -> bool:
    return _generating


def _asset(scene):
    return "".join(c if c.isalnum() else "_" for c in scene.sb_state.asset_name).strip("_") or scene.name


def images(scene, role):
    return tuple(image for image in bpy.data.images
                 if image.get("pribambase_normal_role") == role
                 and image.get("pribambase_normal_asset") == _asset(scene))


def image_for(scene, role, frame=None):
    target = scene.frame_current if frame is None else frame
    return next((image for image in images(scene, role)
                 if image.get("pribambase_normal_frame") == target), None)


def default_image(scene, frame=None, mode="FLAT"):
    return image_for(scene, "geometry-" + mode.lower(), frame)


def painted_image(scene, frame=None):
    return image_for(scene, "painted", frame)


def material_image(scene):
    return painted_image(scene) or default_image(scene, mode="SMOOTH") or default_image(scene)


def _projected_coverage(scene, layout):
    """Rasterize texel centers when a current geometry-normal bake is unavailable."""
    coverage = np.zeros((layout.height, layout.width), dtype=bool)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    density = projection.pixels_per_unit(scene)
    for obj in projection.projection_objects(scene):
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            mesh.calc_loop_triangles()
            vertices = np.asarray([
                projection.project_world_point(evaluated.matrix_world @ vertex.co, density)
                for vertex in mesh.vertices
            ]).reshape(-1, 2) - (layout.min_x, layout.min_y)
            for triangle in mesh.loop_triangles:
                a, b, c = vertices[list(triangle.vertices)]
                p, q = b - a, c - a
                area = p[0] * q[1] - p[1] * q[0]
                if abs(area) < 1e-10:
                    continue
                x0, y0 = np.maximum(0, np.ceil(np.minimum(np.minimum(a, b), c) - .5)).astype(int)
                x1, y1 = np.minimum(
                    (layout.width - 1, layout.height - 1),
                    np.floor(np.maximum(np.maximum(a, b), c) - .5),
                ).astype(int)
                if x0 > x1 or y0 > y1:
                    continue
                x = np.arange(x0, x1 + 1)[None, :] + .5 - a[0]
                y = np.arange(y0, y1 + 1)[:, None] + .5 - a[1]
                u = (x * q[1] - y * q[0]) / area
                v = (p[0] * y - p[1] * x) / area
                coverage[y0:y1 + 1, x0:x1 + 1] |= (u >= 0) & (v >= 0) & (u + v <= 1)
        finally:
            evaluated.to_mesh_clear()
    return coverage


def material_texture(scene):
    """Pack World Normal RGB and the Aseprite rim mask into one shader texture."""
    source = material_image(scene)
    rim = image_for(scene, "rim-mask")
    layout = projection.state_layout(scene)
    if layout is None:
        return source
    key = (scene.as_pointer(), scene.frame_current)
    projection_key = (layout, projection.pixels_per_unit(scene), projection.projection_collection(scene), _asset(scene))
    image = ensure_image(scene, "material", scene.frame_current, layout.width, layout.height)
    if image.alpha_mode != 'CHANNEL_PACKED':
        image.alpha_mode = 'CHANNEL_PACKED'
    binding = (image, source, rim, projection_key)
    if _material_bindings.get(key) == binding:
        return image

    shape = (layout.height, layout.width, 4)
    pixels = np.empty(shape, dtype=np.float32)
    if source is not None and tuple(source.size) == (layout.width, layout.height):
        source.pixels.foreach_get(pixels.ravel())
    else:
        pixels[..., :3] = (.5, .5, 1)
    if rim is not None and tuple(rim.size) == (layout.width, layout.height):
        rim_pixels = np.empty(shape, dtype=np.float32)
        rim.pixels.foreach_get(rim_pixels.ravel())
        pixels[..., 3] = rim_pixels[..., 3]
    else:
        pixels[..., 3] = _default_rim_mask(scene, key, projection_key, shape)
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    _pack_image(image)
    if "pribambase_rim_depth" in image:
        del image["pribambase_rim_depth"]
    _material_bindings[key] = binding
    return image


def _default_rim_mask(scene, key, projection_key, shape):
    if (cached := _default_rim_masks.get(key)) is not None and cached[0] == projection_key:
        return cached[1]
    layout = projection_key[0]
    reference = default_image(scene)
    if reference is not None and key not in _dirty and tuple(reference.size) == (layout.width, layout.height):
        pixels = np.empty(shape, dtype=np.float32)
        reference.pixels.foreach_get(pixels.ravel())
        coverage = pixels[..., 3] > .5
    else:
        coverage = _projected_coverage(scene, layout)
    mask = inner_band(coverage, DEFAULT_WIDTH)
    _default_rim_masks[key] = (projection_key, mask)
    return mask


def _pack_image(image):
    try:
        image.pack()
    except RuntimeError:
        pass


def ensure_image(scene, role, frame, width, height):
    image = image_for(scene, role, frame)
    if image is not None and tuple(image.size) != (width, height):
        image.scale(width, height)
    if image is None:
        image = bpy.data.images.new(
            f"PB_{_asset(scene)}_{role.replace('-', '_').title()}_F{frame:04d}",
            width=width, height=height, alpha=True, is_data=True,
        )
        image["pribambase_normal_role"] = role
        image["pribambase_normal_asset"] = _asset(scene)
        image["pribambase_normal_frame"] = frame
        image.use_fake_user = True
    if image.colorspace_settings.name != 'Non-Color':
        image.colorspace_settings.name = 'Non-Color'
    return image


def migrate_scene(scene):
    """Discard legacy Blender brush data once; never touch Aseprite-authored maps."""
    state = scene.sb_state
    if state.normal_schema >= SCHEMA:
        return False
    if "apply_generated_normal" in state:
        state.apply_world_normal = bool(state["apply_generated_normal"])
    for key in tuple(state.keys()):
        if key.startswith("detail_") or key == "apply_generated_normal":
            del state[key]
    for image in tuple(bpy.data.images):
        if (image.get("pribambase_detail_role") is not None
                and image.get("pribambase_detail_asset") == _asset(scene)):
            bpy.data.images.remove(image)
    state.normal_schema = SCHEMA
    mark_geometry_dirty(scene, all_frames=True)
    return True


def mark_geometry_dirty(scene, *, all_frames=False):
    frames = range(scene.frame_start, scene.frame_end + 1) if all_frames else (scene.frame_current,)
    for frame in frames:
        key = (scene.as_pointer(), frame)
        _dirty.add(key)
        _default_rim_masks.pop(key, None)
        _material_bindings.pop(key, None)


def reset_runtime():
    _dirty.clear()
    _default_rim_masks.clear()
    _material_bindings.clear()


def resize_images(scene, old_layout, new_layout):
    for role in ("geometry-flat", "geometry-smooth", "painted"):
        for image in images(scene, role):
            projection.resize_image_canvas(image, old_layout, new_layout,
                                           fill_color=(0.5, 0.5, 1.0, 0.0))
            _pack_image(image)
    for image in images(scene, "rim-mask"):
        projection.resize_image_canvas(image, old_layout, new_layout)
        _pack_image(image)
    mark_geometry_dirty(scene, all_frames=True)


def _geometry_bake_material(smooth=False) -> bpy.types.Material:
    name = BAKE_MATERIAL_NAME + ("_Smooth" if smooth else "_Flat")
    material = bpy.data.materials.get(name)
    if material is None:
        material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    links = material.node_tree.links

    output = nodes.new('ShaderNodeOutputMaterial')
    emission = nodes.new('ShaderNodeEmission')
    emission.inputs['Strength'].default_value = 1.0
    add = nodes.new('ShaderNodeVectorMath')
    add.operation = 'ADD'
    add.inputs[1].default_value = (0.5, 0.5, 0.5)
    scale = nodes.new('ShaderNodeVectorMath')
    scale.operation = 'SCALE'
    scale.inputs['Scale'].default_value = 0.5
    geometry = nodes.new('ShaderNodeNewGeometry')

    links.new(geometry.outputs['Normal' if smooth else 'True Normal'], scale.inputs[0])
    links.new(scale.outputs['Vector'], add.inputs[0])
    links.new(add.outputs['Vector'], emission.inputs['Color'])
    links.new(emission.outputs['Emission'], output.inputs['Surface'])
    material["pribambase_normal_bake"] = True
    return material


@contextmanager
def _normal_bake_context(scene: bpy.types.Scene, material: bpy.types.Material, *, smooth=False):
    global _generating
    view_layer = bpy.context.view_layer
    original_override = view_layer.material_override
    original_hide = {obj: obj.hide_render for obj in scene.objects}
    allowed = {obj.as_pointer() for obj in projection.projection_objects(scene)}
    eevee = getattr(scene, "eevee", None)
    original_samples = None
    original_smoothing = {}
    previous_generating = _generating
    _generating = True
    try:
        if smooth:
            for obj in projection.projection_objects(scene):
                mesh = obj.data
                if mesh in original_smoothing:
                    continue
                flags = np.empty(len(mesh.polygons), dtype=np.bool_)
                mesh.polygons.foreach_get("use_smooth", flags)
                original_smoothing[mesh] = flags
                mesh.polygons.foreach_set("use_smooth", np.ones(len(mesh.polygons), dtype=np.bool_))
                mesh.update()
        for obj in scene.objects:
            if hasattr(obj, "hide_render") and obj.type not in {'CAMERA', 'LIGHT'}:
                obj.hide_render = obj.as_pointer() not in allowed
        view_layer.material_override = material
        if eevee is not None and hasattr(eevee, "taa_render_samples"):
            original_samples = eevee.taa_render_samples
            eevee.taa_render_samples = 1
        yield
    finally:
        if original_samples is not None:
            eevee.taa_render_samples = original_samples
        view_layer.material_override = original_override
        for obj, hidden in original_hide.items():
            obj.hide_render = hidden
        try:
            for mesh, flags in original_smoothing.items():
                mesh.polygons.foreach_set("use_smooth", flags)
                mesh.update()
            bpy.context.view_layer.update()
        finally:
            _generating = previous_generating


def _render_float_pixels(scene: bpy.types.Scene) -> tuple[np.ndarray, tuple[int, int]]:
    directory = tempfile.mkdtemp(prefix="pribambase-normal-source-")
    path = Path(directory) / "world-normal.exr"
    original = (
        scene.render.filepath,
        scene.render.image_settings.file_format,
        scene.render.image_settings.color_mode,
        scene.render.image_settings.color_depth,
    )
    image = None
    try:
        scene.render.filepath = str(path)
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_mode = 'RGBA'
        scene.render.image_settings.color_depth = '32'
        bpy.ops.render.render(write_still=True)
        if not path.is_file():
            raise RuntimeError("Blender did not write the World Normal source bake")
        image = bpy.data.images.load(str(path), check_existing=False)
        image.colorspace_settings.name = 'Non-Color'
        pixels = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(pixels)
        return pixels, (image.size[0], image.size[1])
    finally:
        if image is not None:
            bpy.data.images.remove(image)
        (
            scene.render.filepath,
            scene.render.image_settings.file_format,
            scene.render.image_settings.color_mode,
            scene.render.image_settings.color_depth,
        ) = original
        shutil.rmtree(directory, ignore_errors=True)


def _normalize_encoded_pixels(pixels: np.ndarray, width: int, height: int) -> np.ndarray:
    result = pixels.reshape(height, width, 4).copy()
    vectors = result[..., :3] * 2.0 - 1.0
    lengths = np.linalg.norm(vectors, axis=2, keepdims=True)
    covered = result[..., 3] > 1e-6
    vectors[covered] /= np.maximum(lengths[covered], 1e-8)
    vectors[~covered] = (0.0, 0.0, 1.0)
    result[..., :3] = vectors * 0.5 + 0.5
    result[..., 3] = covered.astype(np.float32)
    return result


def generate_default(scene, frame=None, *, send=False, force=False):
    """Bake both flat polygon and smooth references; no artist texture is changed."""
    projection.configure_renderer(scene)
    target = scene.frame_current if frame is None else frame
    if not scene.frame_start <= target <= scene.frame_end:
        raise RuntimeError(f"Frame {target} is outside the animation range")
    migrate_scene(scene)
    layout = projection.state_layout(scene)
    if layout is None:
        raise RuntimeError("Calculate the animation canvas first")
    key = (scene.as_pointer(), target)
    needs_bake = force or key in _dirty or any(
        default_image(scene, target, mode) is None
        or tuple(default_image(scene, target, mode).size) != (layout.width, layout.height)
        for mode in REFERENCE_MODES
    )
    if needs_bake:
        original_frame = scene.frame_current
        try:
            if scene.frame_current != target:
                scene.frame_set(target)
            for mode in REFERENCE_MODES:
                smooth = mode == "SMOOTH"
                with _normal_bake_context(scene, _geometry_bake_material(smooth), smooth=smooth):
                    with projection.projection_render_context(scene):
                        scene.render.film_transparent = True
                        raw, actual = _render_float_pixels(scene)
                    if actual != (layout.width, layout.height):
                        raise RuntimeError(f"Geometry normal bake has unexpected size: {actual}")
                    pixels = _normalize_encoded_pixels(raw, *actual)
                    image = ensure_image(scene, "geometry-" + mode.lower(), target, *actual)
                    image.pixels.foreach_set(pixels.ravel())
                    image.update()
                    _pack_image(image)
        finally:
            if scene.frame_current != original_frame:
                scene.frame_set(original_frame)
        _dirty.discard(key)
        _default_rim_masks.pop(key, None)
        _material_bindings.pop(key, None)
        projection.update_project_material(scene)
    if send:
        send_default(scene, target)
    return default_image(scene, target)


def default_message(scene, frame=None, mode="FLAT"):
    from . import workspace
    target = scene.frame_current if frame is None else frame
    image = default_image(scene, target, mode)
    if image is None:
        return None
    return encode.generated_image(
        size=tuple(image.size), frame=target, kind="geometry-normal-" + mode.lower(),
        sprite=workspace.resolved_sprite_path(scene), pixels=util.get_mirrored_pixels(image),
    )


def send_default(scene, frame=None):
    if not addon.connected:
        return False
    sent = False
    for mode in REFERENCE_MODES:
        message = default_message(scene, frame, mode)
        if message is not None:
            addon.server.send(message)
            sent = True
    return sent


def _received_pixels(scene, width, height, frame, data, channels):
    if not scene.frame_start <= frame <= scene.frame_end:
        raise RuntimeError(f"Texture frame {frame} is outside the animation range")
    layout = projection.state_layout(scene)
    if layout is None or (width, height) != (layout.width, layout.height):
        raise RuntimeError("Texture does not match the shared projection canvas")
    raw = np.asarray(data, dtype=np.uint8)
    if raw.size != width * height * channels:
        raise RuntimeError("Invalid texture payload length")
    return raw.reshape(height, width, channels)[::-1].astype(np.float32) / 255.0


def _store_received(scene, role, frame, pixels):
    height, width, _ = pixels.shape
    image = ensure_image(scene, role, frame, width, height)
    if role == "rim-mask":
        image.alpha_mode = 'CHANNEL_PACKED'
    image.pixels.foreach_set(pixels.ravel())
    image.update()
    _pack_image(image)
    _material_bindings.pop((scene.as_pointer(), frame), None)
    if frame == scene.frame_current:
        projection.update_project_material(scene)
    return image


def receive_painted(scene, width, height, frame, data):
    """Receive world RGB and normal coverage with Aseprite's top-left origin."""
    pixels = _received_pixels(scene, width, height, frame, data, 4)
    return _store_received(scene, "painted", frame, pixels)


def receive_rim_mask(scene, width, height, frame, data):
    """Keep the per-frame mask available independently of reference normals."""
    values = _received_pixels(scene, width, height, frame, data, 1)
    pixels = np.zeros((height, width, 4), dtype=np.float32)
    pixels[..., 3] = values[..., 0]
    return _store_received(scene, "rim-mask", frame, pixels)


class SB_OT_normal_generate(bpy.types.Operator):
    bl_idname = "pribambase.normal_generate"
    bl_label = "Generate Geometry Normals"
    bl_description = "Bake flat and smooth world normals and send both references to Aseprite"

    @classmethod
    def poll(cls, context):
        return projection.state_layout(context.scene) is not None and not is_generating()

    def execute(self, context):
        try:
            generate_default(context.scene, force=True, send=True)
        except Exception as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}
