# Copyright (c) 2021 lampysprites
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Persistent Blender properties and add-on preferences."""

import math

import bpy

from .addon import addon
from .rim_mask import DEFAULT_FADE_ANGLE, DEFAULT_SECTOR_ANGLE, DEFAULT_WIDTH, MAX_WIDTH, MIN_SECTOR_ANGLE
from .toon import DEFAULT_SHADOW_COLOR, DEFAULT_STEPS, MAX_STEPS


def _update_project_material(self, context) -> None:
    from . import projection

    projection.update_project_material(context.scene)


def _update_surface(self, context) -> None:
    from . import projection, workspace

    projection.update_project_material(context.scene)
    workspace.mark_current_frame_dirty(context.scene)


class SB_State(bpy.types.PropertyGroup):
    asset_name: bpy.props.StringProperty(
        name="Asset",
        description="Shared name of the Blender and Aseprite source pair",
    )

    sprite_path: bpy.props.StringProperty(
        name="Aseprite Source",
        description="Aseprite file that owns the painted texture",
        subtype='FILE_PATH',
        options={'PATH_SUPPORTS_BLEND_RELATIVE'},
    )

    manifest_path: bpy.props.StringProperty(
        name="Pair Manifest",
        description="JSON file describing this Blender and Aseprite source pair",
        subtype='FILE_PATH',
        options={'PATH_SUPPORTS_BLEND_RELATIVE'},
    )

    pack_output_directory: bpy.props.StringProperty(
        name="Export Folder",
        description="Choose the parent folder for prop packs before exporting",
        subtype='DIR_PATH',
        options={'PATH_SUPPORTS_BLEND_RELATIVE'},
    )

    guide_layer: bpy.props.StringProperty(
        name="Projection Layer",
        description="Reference layer updated by automatic Blender projections",
        default="Pribambase Render",
    )

    auto_render_current: bpy.props.BoolProperty(
        name="Auto-render Current Frame",
        description="Update the current Aseprite guide after geometry, material, or light changes",
        default=True,
    )

    auto_render_on_save: bpy.props.BoolProperty(
        name="Render Dirty Frames on Save",
        description="Render all changed animation frames after saving the Blender file",
        default=False,
    )

    follow_frame: bpy.props.BoolProperty(
        name="Follow Animation Frame",
        description="Keep the Blender and Aseprite animation frames aligned",
        default=True,
    )

    auto_render_delay: bpy.props.FloatProperty(
        name="Auto-render Delay",
        description="Idle time before automatically rendering the current frame",
        default=0.75,
        min=0.1,
        max=10.0,
        subtype='TIME',
    )

    projection_collection: bpy.props.PointerProperty(
        name="Projected Collection",
        description="Collection whose renderable mesh objects share the global projection",
        type=bpy.types.Collection,
    )

    projection_material: bpy.props.PointerProperty(
        name="Project Material",
        description="Single Pribambase material assigned to the projected collection",
        type=bpy.types.Material,
    )

    projection_image: bpy.props.PointerProperty(
        name="Paint Texture",
        description="Image datablock updated from the paired Aseprite sprite",
        type=bpy.types.Image,
    )

    material_image: bpy.props.PointerProperty(
        name="Material ORME",
        description="Packed AO, Roughness, Metallic, and Emission texture generated from Aseprite channels",
        type=bpy.types.Image,
    )

    material_frame: bpy.props.IntProperty(default=0, options={'HIDDEN'})

    emission_strength: bpy.props.FloatProperty(
        name="Emission Strength",
        description="Brightness applied where the Aseprite Emission channel is white",
        default=2.0,
        min=0.0,
        max=100.0,
        update=_update_project_material,
    )

    toon_steps: bpy.props.IntProperty(
        name="Toon Steps",
        description="Angular diffuse bands over 90 degrees. Set 0 for smooth lighting",
        default=DEFAULT_STEPS,
        min=0,
        max=MAX_STEPS,
        update=_update_project_material,
    )

    shadow_color: bpy.props.FloatVectorProperty(
        name="Shadow Color",
        description="Color multiplier on Base Color in shadow",
        subtype='COLOR',
        size=3,
        default=DEFAULT_SHADOW_COLOR,
        min=0.0,
        max=1.0,
        update=_update_surface,
    )

    rim_enabled: bpy.props.BoolProperty(
        name="Rim Lighting",
        description="Light the projected silhouette from sources behind the object",
        default=True,
        update=_update_surface,
    )

    rim_width: bpy.props.IntProperty(
        name="Rim Width",
        description="Inner width of the silhouette band in projection pixels",
        default=DEFAULT_WIDTH,
        min=1,
        max=MAX_WIDTH,
        update=_update_surface,
    )

    rim_strength: bpy.props.FloatProperty(
        name="Rim Strength",
        description="Brightness of the rim light",
        default=1.0,
        min=0.0,
        soft_max=4.0,
        update=_update_surface,
    )

    rim_fade_angle: bpy.props.FloatProperty(
        name="Rim Fade Angle",
        description="Angle over which the rim reaches full strength past 90 degrees. Set 0 for a hard switch",
        subtype='ANGLE',
        default=DEFAULT_FADE_ANGLE,
        min=0.0,
        max=math.pi / 2,
        update=_update_surface,
    )

    rim_sector_angle: bpy.props.FloatProperty(
        name="Rim Sector Angle",
        description="Angle from the projected light direction at which the rim fades to zero",
        subtype='ANGLE',
        default=DEFAULT_SECTOR_ANGLE,
        min=MIN_SECTOR_ANGLE,
        max=math.pi / 2,
        update=_update_surface,
    )

    normal_schema: bpy.props.IntProperty(default=0, options={'HIDDEN'})

    apply_world_normal: bpy.props.BoolProperty(
        name="Apply World Normal",
        description="Use the world-space normal texture painted in Aseprite",
        default=True,
        update=_update_surface,
    )

    projection_padding: bpy.props.IntProperty(
        name="Canvas Padding",
        description="Transparent pixels kept around the maximum projected animation bounds",
        default=2,
        min=0,
        max=256,
    )

    projection_auto_grow: bpy.props.BoolProperty(
        name="Automatically Grow Canvas",
        description="Expand the shared Blender and Aseprite canvas when animation bounds grow",
        default=True,
    )

    projection_pixels_per_unit: bpy.props.FloatProperty(default=0.0, options={'HIDDEN'})
    projection_canvas_ready: bpy.props.BoolProperty(default=False, options={'HIDDEN'})
    projection_bounds_dirty: bpy.props.BoolProperty(default=True, options={'HIDDEN'})
    projection_min_x: bpy.props.IntProperty(default=0, options={'HIDDEN'})
    projection_min_y: bpy.props.IntProperty(default=0, options={'HIDDEN'})
    projection_max_x: bpy.props.IntProperty(default=0, options={'HIDDEN'})
    projection_max_y: bpy.props.IntProperty(default=0, options={'HIDDEN'})


class SB_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    port: bpy.props.IntProperty(
        name="Port",
        description="Port used by the websocket server. Aseprite plugin must have the same value to connect",
        default=34613,
        min=1025,
        max=65535)

    localhost: bpy.props.BoolProperty(
        name="Only Local Connections",
        description="Only accept connections from localhost (127.0.0.1)",
        default=True)

    autostart: bpy.props.BoolProperty(
        name="Start Automatically",
        description="Set up the connection when Blender starts. Enabling increases blender's launch time",
        default=False)

    skip_modal: bpy.props.BoolProperty(
        name="No modal timers",
        description="Change the way the changes are applied to blender data. Degrades the experience but might fix some crashes",
        default=False)


    def template_box(self, layout, label="Box"):
        row = layout.row().split(factor=0.15)
        row.label(text=label)
        return row.box()


    def draw(self, context):
        layout = self.layout

        box = self.template_box(layout, label="Connection:")

        box.row().prop(self, "autostart")

        row = box.row()
        row.enabled = not addon.server_up
        row.prop(self, "localhost")
        row.prop(self, "port")

        if addon.server_up:
            box.row().operator("pribambase.stop_server")
        else:
            box.row().operator("pribambase.start_server")

        box = self.template_box(layout, label="Misc:")

        box.row().prop(self, "skip_modal")


class SB_OT_preferences(bpy.types.Operator):
    bl_idname = "pribambase.preferences"
    bl_label = "Preferences"
    bl_description = "Open this addon's settings"

    def execute(self, context):
        bpy.ops.preferences.addon_show(module=__package__)

        return {'FINISHED'}
