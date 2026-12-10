-- Material-channel editor for artist-friendly grayscale source layers.
local Channels = dofile(app.fs.joinPath(
    app.fs.userConfigPath,
    "extensions",
    "pribambase",
    "Channels.lua"
))
local Guide = dofile(app.fs.joinPath(
    app.fs.userConfigPath,
    "extensions",
    "pribambase",
    "Guide.lua"
))
local Normals = dofile(app.fs.joinPath(app.fs.userConfigPath,
    "extensions", "pribambase", "Normals.lua"))
if pribambase_channels_dlg then
    pribambase_channels_dlg:show{wait=false}
    return
end

local labels = {"Base Color", "Ambient Occlusion", "Roughness", "Metallic", "Emission", "World Normal", "Rim Mask"}
local ids = {
    ["Base Color"]="base_color",
    ["Ambient Occlusion"]="ao",
    ["Roughness"]="roughness",
    ["Metallic"]="metallic",
    ["Emission"]="emission",
    ["World Normal"]="normal",
    ["Rim Mask"]="rim_mask"
}
local settings = pribambase_settings
local initialChannel = settings and settings.channelEditorChannel or "Base Color"
if ids[initialChannel] == nil then initialChannel = "Base Color" end
local initialTab = settings and settings.channelEditorTab or "paint_tab"
if initialTab ~= "paint_tab"
    and initialTab ~= "view_tab"
    and initialTab ~= "generated_tab"
    and initialTab ~= "actions_tab" then
    initialTab = "paint_tab"
end
local dlg
local updatingOverlay = false
local updatingVisibility = false
local updatingSend = false
local updatingBaseOpacity = false
local onSiteChange
local siteChangeRegistered = false
local controlsSpriteId


local function saveDialogState()
    if settings ~= nil and dlg ~= nil then
        local bounds = dlg.bounds
        settings.channelEditorX = bounds.x
        settings.channelEditorY = bounds.y
        settings.channelEditorWidth = bounds.width
        settings.channelEditorHeight = bounds.height
        settings.channelEditorChannel = dlg.data.channel or initialChannel
        settings.channelEditorTab = dlg.data.channel_tabs or initialTab
    end
    if siteChangeRegistered and onSiteChange ~= nil then
        app.events:off(onSiteChange)
        siteChangeRegistered = false
    end
    pribambase_generated_refresh = nil
    pribambase_channels_dlg = nil
end


dlg = Dialog{
    title="Pribambase Channels",
    resizeable=false,
    onclose=saveDialogState
}

local function currentSprite()
    local sprite = app.activeSprite
    if sprite == nil then error("Open an Aseprite sprite first") end
    return sprite
end


local function notifySync(allFrames, sprite)
    if pribambase_channel_refresh then
        pribambase_channel_refresh(allFrames == true, sprite or app.activeSprite)
    end
end


local function mutate(label, callback, refresh)
    pribambase_channel_mutating = true
    local ok, message = pcall(function()
        app.transaction(label, callback)
    end)
    pribambase_channel_mutating = false
    if not ok then
        app.alert{title="Pribambase", text=tostring(message)}
        return false
    end
    app.refresh()
    if refresh then notifySync(false) end
    return true
end


local function selectedId()
    return ids[dlg.data.channel] or "base_color"
end


local function setBrushValue(value)
    value = math.max(0, math.min(255, math.floor(value)))
    dlg:modify{id="value", value=value}
    dlg:modify{id="value_label", text=string.format("%.3f · %d", value / 255, value)}
    app.fgColor = Color{r=value, g=value, b=value, a=255}
end


local function updateOverlayControls()
    local item = Channels.definition(selectedId())
    local sprite = app.activeSprite
    local opacity = item and sprite and Channels.previewOpacity(sprite, item.id)
        or (item and item.previewOpacity or 96)
    updatingOverlay = true
    dlg:modify{id="overlay", value=opacity, enabled=item ~= nil}
    dlg:modify{
        id="overlay_label",
        text=string.format("%d%% · preview only", math.floor(opacity * 100 / 255 + 0.5))
    }
    dlg:modify{id="overlay_default", enabled=item ~= nil}
    updatingOverlay = false
end


local function updateVisibilityControls()
    if dlg == nil then return end
    local sprite = app.activeSprite
    local base = sprite and Channels.group(sprite, "base_color") or nil
    local guide = Guide.findRenderLayer(sprite)
    local normal = Normals.defaultLayer(sprite)
    updatingVisibility = true
    dlg:modify{
        id="base_visible",
        selected=base ~= nil and base.isVisible,
        enabled=base ~= nil
    }
    dlg:modify{
        id="guide_visible",
        selected=guide ~= nil and guide.isVisible,
        enabled=guide ~= nil
    }
    dlg:modify{
        id="normal_visible",
        selected=normal ~= nil and normal.isVisible,
        enabled=normal ~= nil
    }
    local frame = app.activeFrame and app.activeFrame.frameNumber or 1
    local guideCel = guide and guide:cel(frame) or nil
    local normalCel = normal and normal:cel(frame) or nil
    local smooth = Normals.defaultLayer(sprite, "SMOOTH")
    local smoothCel = smooth and smooth:cel(frame) or nil
    dlg:modify{
        id="render_status",
        text=guideCel and string.format("Frame %d · %d×%d", frame, guideCel.image.width, guideCel.image.height)
            or "Waiting for Blender"
    }
    dlg:modify{
        id="normal_status",
        text=normalCel and string.format("Frame %d · Flat %s / Smooth %s · read-only",
            frame, normalCel and "ready" or "waiting", smoothCel and "ready" or "waiting")
            or "Waiting for polygon normals from Blender"
    }
    updatingVisibility = false
end


local function setBaseVisibility()
    if updatingVisibility then return end
    local sprite = app.activeSprite
    local base = sprite and Channels.group(sprite, "base_color") or nil
    if base ~= nil then base.isVisible = dlg.data.base_visible end
    app.refresh()
    updateVisibilityControls()
end


local function setGuideVisibility()
    if updatingVisibility then return end
    local guide = Guide.findRenderLayer(app.activeSprite)
    if guide ~= nil then guide.isVisible = dlg.data.guide_visible end
    app.refresh()
    updateVisibilityControls()
end


local function setNormalVisibility()
    if updatingVisibility then return end
    local sprite = app.activeSprite
    local normal = Normals.defaultLayer(sprite)
    if normal ~= nil then
        normal.isVisible = dlg.data.normal_visible
        if normal.isVisible then normal.stackIndex = 1 end
    end
    app.refresh()
    updateVisibilityControls()
end


local function requestWorldNormal()
    local frame = app.activeFrame and app.activeFrame.frameNumber or 1
    if not pribambase_normal_request or not pribambase_normal_request(frame) then
        app.alert{title="Pribambase", text="Start Sync before requesting Geometry Normal."}
    end
end


local function updateBaseOpacityControls()
    if dlg == nil or updatingBaseOpacity then return end
    local sprite = app.activeSprite
    local base = sprite and Channels.group(sprite, "base_color") or nil
    local opacity = base and Channels.basePreviewOpacity(sprite) or 255
    dlg:modify{id="base_opacity", value=opacity, enabled=base ~= nil}
    dlg:modify{
        id="base_opacity_label",
        text=string.format("%d%% · preview only", math.floor(opacity * 100 / 255 + 0.5))
    }
    dlg:modify{id="base_opacity_default", enabled=base ~= nil}
end


local function setBaseOpacity(value)
    if updatingBaseOpacity then return end
    local sprite = app.activeSprite
    if sprite == nil or Channels.group(sprite, "base_color") == nil then return end
    updatingBaseOpacity = true
    pribambase_channel_mutating = true
    local ok, message = pcall(function()
        app.transaction("Change Base Color preview opacity", function()
            Channels.setBasePreviewOpacity(sprite, value)
        end)
    end)
    pribambase_channel_mutating = false
    updatingBaseOpacity = false
    if not ok then
        app.alert{title="Pribambase", text=tostring(message)}
        return
    end
    app.refresh()
    updateBaseOpacityControls()
end


local sendControls = {
    {id="send_base_color", channel="base_color"},
    {id="send_ao", channel="ao"},
    {id="send_roughness", channel="roughness"},
    {id="send_metallic", channel="metallic"},
    {id="send_emission", channel="emission"},
    {id="send_normal", channel="normal"},
    {id="send_rim_mask", channel="rim_mask"}
}


local function updateSendControls()
    if dlg == nil then return end
    local sprite = app.activeSprite
    controlsSpriteId = sprite and sprite.id or nil
    local enabled = sprite ~= nil and Channels.hasStructure(sprite)
    updatingSend = true
    for _,control in ipairs(sendControls) do
        dlg:modify{
            id=control.id,
            selected=enabled and Channels.sendEnabled(sprite, control.channel) or true,
            enabled=enabled
        }
    end
    updatingSend = false
end


local function setSendEnabled(controlId, channel)
    if updatingSend or dlg == nil then return end
    local sprite = app.activeSprite
    if sprite == nil or not Channels.hasStructure(sprite) then return end
    if sprite.id ~= controlsSpriteId then
        updateSendControls()
        return
    end
    local selected = dlg.data[controlId] == true
    local before = Channels.sendEnabled(sprite, channel)
    if selected == before then return end
    local changed, message = pcall(function()
        Channels.setSendEnabled(sprite, channel, selected)
    end)
    if not changed then
        app.alert{title="Pribambase", text=tostring(message)}
        updateSendControls()
        return
    end
    app.refresh()
    if changed then notifySync(false, sprite) end
end


local function setOverlayOpacity(value)
    if updatingOverlay then return end
    local item = Channels.definition(selectedId())
    if item == nil then return end
    value = math.max(0, math.min(255, math.floor(value)))
    mutate("Change channel preview opacity", function()
        Channels.setPreviewOpacity(currentSprite(), item.id, value)
    end, false)
    updateOverlayControls()
end


local function updatePresets()
    local editingNormal = selectedId() == "normal"
    dlg:modify{id="value", enabled=not editingNormal}
    dlg:modify{id="normal_picker", visible=editingNormal}
    local item = Channels.definition(selectedId())
    for index=1,4 do
        local preset = item and item.presets[index] or nil
        dlg:modify{
            id="preset" .. tostring(index),
            text=preset and preset.name or "—",
            enabled=preset ~= nil
        }
    end
    if item ~= nil then setBrushValue(item.default) end
    updateOverlayControls()
    updateVisibilityControls()
    updateBaseOpacityControls()
    updateSendControls()
end


local function activate()
    if settings ~= nil then settings.channelEditorChannel = dlg.data.channel end
    local sprite = app.activeSprite
    local migrating = not Channels.hasStructure(sprite) or Channels.needsMigration(sprite)
    mutate("Select Pribambase channel", function()
        Channels.activate(currentSprite(), selectedId(), dlg.data.value)
    end, migrating)
    updatePresets()
end


local function initialize()
    mutate("Initialize Pribambase channels", function()
        Channels.initialize(currentSprite())
        Channels.activate(currentSprite(), selectedId(), dlg.data.value)
    end, true)
    updatePresets()
end


local function addPaintLayer()
    local channel = selectedId()
    if channel ~= "normal" and Channels.definition(channel) == nil then
        app.alert{title="Pribambase", text="Select a material or World Normal channel first."}
        return
    end
    mutate("Add Pribambase paint layer", function()
        Channels.initialize(currentSprite())
        app.activeLayer = Channels.paintLayer(currentSprite(), channel, true)
    end, false)
end


local function usePreset(index)
    local item = Channels.definition(selectedId())
    local preset = item and item.presets[index] or nil
    if preset ~= nil then setBrushValue(preset.value) end
end


dlg:combobox{id="channel", label="Channel", options=labels, option=initialChannel, onchange=activate}

dlg:tab{id="paint_tab", text="Paint"}
dlg:button{id="normal_picker", text="Open Normal Picker / Compare Pixel", visible=false,
    onclick=function() app.command.SbNormalPicker() end}
dlg:slider{
    id="value",
    label="Brush value",
    min=0,
    max=255,
    value=128,
    onchange=function() setBrushValue(dlg.data.value) end
}
dlg:label{id="value_label", label="Value", text="0.502 · 128"}
dlg:newrow()
for index=1,4 do
    local presetIndex = index
    dlg:button{
        id="preset" .. tostring(index),
        text="—",
        onclick=function() usePreset(presetIndex) end
    }
end
dlg:newrow()
dlg:button{id="add_layer", text="Add Paint Layer", onclick=addPaintLayer}

dlg:tab{id="view_tab", text="View"}
dlg:separator{text="Layer Visibility"}
dlg:check{id="base_visible", label="Base Color", selected=true, onclick=setBaseVisibility}
dlg:slider{
    id="base_opacity",
    label="Base opacity",
    min=0,
    max=255,
    value=255,
    onchange=function() setBaseOpacity(dlg.data.base_opacity) end
}
dlg:label{id="base_opacity_label", label="Preview", text="100% · preview only"}
dlg:button{id="base_opacity_default", text="Reset Base Opacity", onclick=function()
    setBaseOpacity(255)
end}
dlg:separator{text="Send to Blender"}
dlg:check{id="send_base_color", label="Base Color", selected=true, onclick=function()
    setSendEnabled("send_base_color", "base_color")
end}
dlg:check{id="send_ao", label="Ambient Occlusion", selected=true, onclick=function()
    setSendEnabled("send_ao", "ao")
end}
dlg:check{id="send_roughness", label="Roughness", selected=true, onclick=function()
    setSendEnabled("send_roughness", "roughness")
end}
dlg:check{id="send_metallic", label="Metallic", selected=true, onclick=function()
    setSendEnabled("send_metallic", "metallic")
end}
dlg:check{id="send_emission", label="Emission", selected=true, onclick=function()
    setSendEnabled("send_emission", "emission")
end}
dlg:check{id="send_normal", label="World Normal", selected=true, onclick=function()
    setSendEnabled("send_normal", "normal")
end}
dlg:check{id="send_rim_mask", label="Rim Mask", selected=true, onclick=function()
    setSendEnabled("send_rim_mask", "rim_mask")
end}
dlg:separator{text="Channel Overlay"}
dlg:slider{
    id="overlay",
    label="Overlay opacity",
    min=0,
    max=255,
    value=96,
    onchange=function() setOverlayOpacity(dlg.data.overlay) end
}
dlg:label{id="overlay_label", label="Preview", text="38% · preview only"}
dlg:button{id="overlay_default", text="Reset Overlay", onclick=function()
    local item = Channels.definition(selectedId())
    if item ~= nil then setOverlayOpacity(item.previewOpacity) end
end}

dlg:tab{id="generated_tab", text="Generated"}
dlg:separator{text="Render Guide"}
dlg:check{id="guide_visible", label="Show", selected=true, onclick=setGuideVisibility}
dlg:label{id="render_status", label="Status", text="Waiting for Blender"}
dlg:separator{text="Geometry Normals · Flat + Smooth"}
dlg:check{id="normal_visible", label="Show", selected=false, onclick=setNormalVisibility}
dlg:label{id="normal_status", label="Status", text="Waiting for polygon normals from Blender"}
dlg:button{id="normal_rebuild", text="Request Rebuild", onclick=requestWorldNormal}
dlg:label{text="Both references from Blender · paint World Normal in Aseprite"}
dlg:button{text="Compare Flat / Smooth in Normal Picker", onclick=function() app.command.SbNormalPicker() end}

dlg:tab{id="actions_tab", text="Actions"}
dlg:button{id="initialize", text="Initialize / Migrate", onclick=initialize}
dlg:newrow()
dlg:button{id="rebuild", text="Refresh Blender", onclick=function() notifySync(false) end}
dlg:button{id="preview", text="Show Packed ORME", onclick=function()
    local sprite = currentSprite()
    Channels.showPacked(sprite, app.activeFrame.frameNumber)
end}
dlg:endtabs{
    id="channel_tabs",
    selected=initialTab,
    align=Align.CENTER | Align.TOP,
    onchange=function(ev)
        if settings ~= nil then settings.channelEditorTab = ev.tab end
    end
}

pribambase_channels_dlg = dlg
pribambase_generated_refresh = function()
    pcall(updateVisibilityControls)
end
updatePresets()
onSiteChange = function()
    pcall(updateVisibilityControls)
    pcall(updateBaseOpacityControls)
    local sprite = app.activeSprite
    local spriteId = sprite and sprite.id or nil
    if spriteId ~= controlsSpriteId then pcall(updateSendControls) end
end
app.events:on("sitechange", onSiteChange)
siteChangeRegistered = true
local x = settings and tonumber(settings.channelEditorX) or nil
local y = settings and tonumber(settings.channelEditorY) or nil
local width = settings and tonumber(settings.channelEditorWidth) or nil
local height = settings and tonumber(settings.channelEditorHeight) or nil
if x ~= nil and y ~= nil and width ~= nil and height ~= nil and width > 0 and height > 0 then
    dlg:show{wait=false, bounds=Rectangle(x, y, width, height)}
else
    dlg:show{wait=false}
end
