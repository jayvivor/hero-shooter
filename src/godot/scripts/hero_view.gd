extends Node3D
## One hero on screen: its model, its animation, and the markers around it.
##
## Everything here comes from the hero's file (the `model` block, sent by the
## server in `hello`) and from the per-tick state. Nothing here decides
## anything about the game.

const TEAM_COLORS := {"blue": Color8(84, 142, 255), "red": Color8(255, 98, 84)}
const STATUS_COLORS := {
	"burning": Color8(255, 140, 40), "slowed": Color8(110, 170, 255), "stunned": Color8(255, 235, 90),
	"rooted": Color8(150, 110, 70), "regenerating": Color8(90, 220, 130), "invulnerable": Color8(255, 255, 255),
	"damage_boost": Color8(255, 90, 200), "damage_resist": Color8(150, 200, 230), "hasted": Color8(160, 255, 200),
	"unstoppable": Color8(230, 180, 90),
	"vulnerable": Color8(255, 120, 120), "silenced": Color8(150, 150, 170), "pacified": Color8(250, 190, 220),
	"parrying": Color8(255, 240, 190), "marked": Color8(240, 70, 70), "charmed": Color8(255, 130, 210),
	"blinded": Color8(60, 60, 70), "deafened": Color8(120, 120, 130), "inspired": Color8(255, 220, 110),
	"mocked": Color8(190, 120, 240), "flying": Color8(200, 235, 255), "channeling": Color8(140, 200, 255),
}
const BAR_W := 0.07     # the health bar over a hero's head keeps its size on screen:
const BAR_H := 0.008    # these are fractions of the screen's height

var hero_id := 0
var info: Dictionary                 # this hero's entry from `hello`
var team := ""
var model_root: Node3D               # the loaded glTF scene, or null if it could not be loaded
var player: AnimationPlayer
var slots: Dictionary = {}           # idle / run / jump / defeat -> clip name
var height := 1.8
var top := 2.0                       # where the name plate sits

# for smooth movement between server ticks
var from_pos := Vector3.ZERO
var to_pos := Vector3.ZERO
var from_yaw := 0.0
var to_yaw := 0.0
var blend := 1.0

var alive := true
var current_clip := ""
var last_anim_t := 0.0
var last_trigger := -9.0
var clock := 0.0

var ring: MeshInstance3D
var status_rings: Array[MeshInstance3D] = []
var plate: Node3D
var name_label: Label3D
var bar_back: MeshInstance3D
var bar_fill: MeshInstance3D
var bar_mesh: QuadMesh
var reveal_mark: Label3D
var fallback: Node3D

# forms: a hero in another form (a druid's bear, a polymorphed hero) is drawn at the
# form's size inside a haze of the form's colour, with the form's name under its own
var all_heroes: Dictionary = {}      # every hero's entry from `hello`, for a form that is another hero's
var form_key := ""
var form_scale := 1.0
var base_scale := Vector3.ONE
var base_name := ""
var haze: MeshInstance3D


static func team_color(t: String) -> Color:
	return TEAM_COLORS.get(t, Color8(190, 190, 190))


func setup(id: int, hero_info: Dictionary, hero_team: String, hero_name: String, pack_root: String) -> void:
	hero_id = id
	info = hero_info
	team = hero_team
	height = float(info.get("height", 1.8))
	var radius := float(info.get("radius", 0.4))
	var model = info.get("model")
	if model is Dictionary and model.has("file"):
		_load_model(model, pack_root.path_join("heroes"))
	if model_root == null:
		_build_from_hit_shapes(radius)
		top = height + 0.3
	base_name = hero_name
	_build_markers(radius, hero_name)


# ---------------------------------------------------------------- the model
func _load_model(model: Dictionary, hero_dir: String) -> void:
	var root := _load_gltf(hero_dir.path_join(str(model["file"])))
	if root == null:
		return
	model_root = root
	add_child(root)
	var skeleton: Skeleton3D = root.find_child("Skeleton3D", true, false)
	var parts: Array = model.get("parts", []) if model.get("parts") != null else []

	# Optional pieces (hats, weapons) ride on a bone. Show only the ones the hero file names.
	var body_top := 0.0
	for mi: MeshInstance3D in root.find_children("*", "MeshInstance3D", true, false):
		if mi.get_parent() is BoneAttachment3D:
			mi.visible = parts.has(String(mi.name))
		elif mi.skin != null:
			body_top = maxf(body_top, mi.get_aabb().end.y)

	# Separate models held at a bone (the skeleton heroes' weapons).
	var attach = model.get("attach")
	if attach is Array and skeleton != null:
		for item in attach:
			var prop := _load_gltf(hero_dir.path_join(str(item["file"])))
			if prop == null or skeleton.find_bone(str(item["to"])) < 0:
				continue
			var holder := BoneAttachment3D.new()
			skeleton.add_child(holder)
			holder.bone_name = str(item["to"])
			holder.add_child(prop)
			var off = item.get("offset")
			if off is Array and off.size() == 3:
				prop.position = Vector3(off[0], off[1], off[2])

	var tint = model.get("tint")
	if tint is Array and not tint.is_empty():
		_apply_tint(root, tint)

	# Scale the model so its body is as tall as the hero file says.
	if body_top <= 0.01:
		body_top = 2.2
	var k := height / body_top
	root.scale = Vector3(k, k, k)
	base_scale = root.scale
	var full_top := 0.0
	for mi: MeshInstance3D in root.find_children("*", "MeshInstance3D", true, false):
		if mi.visible and mi.skin != null:
			full_top = maxf(full_top, mi.get_aabb().end.y)
	top = full_top * k + 0.4

	player = root.find_child("AnimationPlayer", true, false)
	var anims = model.get("animations")
	if anims is Dictionary:
		slots = anims
	if player != null:
		# clips that are held for as long as something lasts must loop
		var looping := [slots.get("idle"), slots.get("run"), slots.get("jump")]
		for ab in (info.get("abilities", {}) as Dictionary).values():
			if ab.get("slot") == "secondary" and ab.get("animation") != null:
				looping.append(ab["animation"])      # a raised shield
		for clip in looping:
			if clip != null and player.has_animation(clip):
				player.get_animation(clip).loop_mode = Animation.LOOP_LINEAR
		_play(str(slots.get("idle", "Idle")), 0.0, 1.0)
		player.seek(randf() * 1.0, true)             # so twelve heroes do not breathe in step


## No model (or it would not load): draw the hero from its hit shapes, in the
## team colour, with the critical shapes lighter. This is what you are
## actually shooting at.
func _build_from_hit_shapes(radius: float) -> void:
	fallback = Node3D.new()
	add_child(fallback)
	var color := team_color(team)
	var shapes: Dictionary = info.get("hit_shapes", {})
	if shapes.is_empty():
		shapes = {"body": {"shape": "capsule", "height": height, "radius": radius, "at": [0, height / 2.0, 0]}}
	for shape_name in shapes:
		var sd: Dictionary = shapes[shape_name]
		var mesh: Mesh
		match str(sd.get("shape")):
			"capsule":
				var cm := CapsuleMesh.new()
				cm.radius = float(sd.get("radius", 0.3))
				cm.height = maxf(float(sd.get("height", 1.0)), cm.radius * 2.0)
				mesh = cm
			"sphere":
				var sm := SphereMesh.new()
				sm.radius = float(sd.get("radius", 0.3))
				sm.height = sm.radius * 2.0
				mesh = sm
			_:
				var bm := BoxMesh.new()
				var size: Array = sd.get("size", [0.5, 0.5, 0.5])
				bm.size = Vector3(size[0], size[1], size[2])
				mesh = bm
		var mi := MeshInstance3D.new()
		mi.mesh = mesh
		var at: Array = sd.get("at", [0, 0, 0])
		mi.position = Vector3(-at[0], at[1], at[2])
		var mat := StandardMaterial3D.new()
		var tags: Array = sd.get("tags", []) if sd.get("tags") != null else []
		mat.albedo_color = color.lightened(0.4) if tags.has("critical") else color
		mat.roughness = 0.8
		mi.material_override = mat
		fallback.add_child(mi)
	var nose := MeshInstance3D.new()                 # a stand-in weapon: shows which way it faces
	var nb := BoxMesh.new()
	nb.size = Vector3(0.1, 0.1, 0.6)
	nose.mesh = nb
	nose.position = Vector3(-0.24, float(info.get("eye_height", height * 0.9)) - 0.4, 0.4)
	var nm := StandardMaterial3D.new()
	nm.albedo_color = Color8(46, 48, 56)
	nose.material_override = nm
	fallback.add_child(nose)


func _load_gltf(path: String) -> Node3D:
	if not FileAccess.file_exists(path):
		return null                                  # a hero file may name a model that has not been made yet
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	if doc.append_from_file(path, state) != OK:
		push_warning("could not read model: " + path)
		return null
	return doc.generate_scene(state) as Node3D


func _apply_tint(root: Node3D, rules: Array) -> void:
	var shader: Shader = load("res://shaders/hero_tint.gdshader")
	var a := []
	var b := []
	for i in 4:
		if i < rules.size():
			var r: Dictionary = rules[i]
			a.append(Vector4(float(r.get("hue", 0)), float(r.get("to", 0)), float(r.get("width", 40)),
					float(r.get("min_saturation", 0.18))))
			b.append(Vector4(float(r.get("saturation", 1.0)), float(r.get("value", 1.0)), 0, 0))
		else:
			a.append(Vector4.ZERO)
			b.append(Vector4.ZERO)
	var made := {}      # one tinted material per source texture
	for mi: MeshInstance3D in root.find_children("*", "MeshInstance3D", true, false):
		for s in mi.mesh.get_surface_count():
			var src := mi.mesh.surface_get_material(s) as BaseMaterial3D
			if src == null or src.albedo_texture == null:
				continue
			var key := src.albedo_texture.get_rid()
			if not made.has(key):
				var mat := ShaderMaterial.new()
				mat.shader = shader
				mat.set_shader_parameter("albedo_tex", src.albedo_texture)
				mat.set_shader_parameter("rule_count", mini(rules.size(), 4))
				mat.set_shader_parameter("rule_a", a)
				mat.set_shader_parameter("rule_b", b)
				made[key] = mat
			mi.set_surface_override_material(s, made[key])


# ------------------------------------------------------------- the markers
func _build_markers(radius: float, hero_name: String) -> void:
	var color := team_color(team)
	ring = _make_ring(radius + 0.14, 0.035, color)
	ring.position.y = 0.05
	add_child(ring)
	for i in 2:
		var sr := _make_ring(radius + 0.26, 0.025, Color.WHITE)
		sr.position.y = 0.12 + 0.12 * i
		sr.visible = false
		add_child(sr)
		status_rings.append(sr)

	plate = Node3D.new()
	plate.position.y = top
	add_child(plate)
	name_label = Label3D.new()
	name_label.text = hero_name
	name_label.modulate = color
	name_label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	name_label.fixed_size = true
	name_label.pixel_size = 0.0011
	name_label.font_size = 28
	name_label.outline_size = 8
	name_label.offset = Vector2(0, 22)             # pixels above the bar
	plate.add_child(name_label)
	bar_back = _make_bar(Color(0.07, 0.08, 0.1, 0.85), 0)
	(bar_back.mesh as QuadMesh).size = Vector2(BAR_W, BAR_H)
	plate.add_child(bar_back)
	bar_fill = _make_bar(Color8(96, 214, 124), 1)
	bar_mesh = bar_fill.mesh
	plate.add_child(bar_fill)

	reveal_mark = Label3D.new()          # shown through walls while an enemy is revealed
	reveal_mark.text = "◆"
	reveal_mark.modulate = Color8(240, 96, 84)
	reveal_mark.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	reveal_mark.fixed_size = true
	reveal_mark.pixel_size = 0.0011
	reveal_mark.font_size = 30
	reveal_mark.no_depth_test = true
	reveal_mark.position.y = height * 0.5
	reveal_mark.visible = false
	add_child(reveal_mark)


func _make_ring(r: float, thickness: float, color: Color) -> MeshInstance3D:
	var mesh := TorusMesh.new()
	mesh.inner_radius = r - thickness
	mesh.outer_radius = r + thickness
	mesh.rings = 28
	mesh.ring_segments = 4
	var mi := MeshInstance3D.new()
	mi.mesh = mesh
	mi.scale = Vector3(1, 0.3, 1)
	var mat := StandardMaterial3D.new()
	mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	mat.albedo_color = color
	mi.material_override = mat
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	return mi


func _make_bar(color: Color, priority: int) -> MeshInstance3D:
	var mesh := QuadMesh.new()
	mesh.size = Vector2(BAR_W, BAR_H)
	var mat := StandardMaterial3D.new()
	mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	mat.billboard_mode = BaseMaterial3D.BILLBOARD_ENABLED
	mat.fixed_size = true
	mat.albedo_color = color
	mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA      # both layers, so the fill can be ordered on top of the back
	mat.render_priority = priority
	mat.no_depth_test = false
	var mi := MeshInstance3D.new()
	mi.mesh = mesh
	mi.material_override = mat
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	return mi


# -------------------------------------------------------------- each tick
## Take a fresh state from the server. `tick_time` is the gap between states.
func apply_state(s: Dictionary, snap: bool) -> void:
	var p: Array = s["pos"]
	var target := Vector3(-p[0], p[1], p[2])
	var yaw := -float(s["yaw"])
	if snap or target.distance_to(to_pos) > 4.0:      # a respawn or a teleport: do not glide there
		from_pos = target
		from_yaw = yaw
	else:
		from_pos = position
		from_yaw = rotation.y
	to_pos = target
	to_yaw = yaw
	blend = 0.0

	var was_alive := alive
	alive = bool(s["alive"])
	var hp := float(s["hp"])
	bar_mesh.size = Vector2(BAR_W * clampf(hp, 0.0, 1.0), BAR_H)
	bar_mesh.center_offset = Vector3(-BAR_W * (1.0 - clampf(hp, 0.0, 1.0)) / 2.0, 0, 0)
	(bar_fill.material_override as StandardMaterial3D).albedo_color = (
			Color8(96, 214, 124) if hp > 0.5 else Color8(250, 204, 96) if hp > 0.25 else Color8(240, 96, 84))
	plate.visible = alive
	ring.visible = alive
	reveal_mark.visible = bool(s.get("revealed", false))
	var form = s.get("form")
	var key := ("%s@%s" % [str(form[0]), str(form[1])]) if form is Array and alive else ""
	if key != form_key:
		_show_form(key, form)

	var statuses: Array = s.get("status", [])
	var shown := 0
	for st in statuses:
		if shown >= status_rings.size():
			break
		if STATUS_COLORS.has(st):
			var sr := status_rings[shown]
			(sr.material_override as StandardMaterial3D).albedo_color = STATUS_COLORS[st]
			sr.visible = alive
			shown += 1
	for i in range(shown, status_rings.size()):
		status_rings[i].visible = false

	if player != null:
		_choose_clip(s, was_alive)


## Change how the hero is drawn for the form it is in ("" = its own shape).
func _show_form(key: String, form) -> void:
	form_key = key
	var look: Dictionary = {}
	if key != "":
		var owner_info: Dictionary = all_heroes.get(str(form[0]), info)
		look = (owner_info.get("forms", {}) as Dictionary).get(str(form[1]), {})
	form_scale = float(look.get("scale", 1.0)) if look.get("scale") != null else 1.0
	if model_root != null:
		model_root.scale = base_scale * form_scale
	if fallback != null:
		fallback.scale = Vector3.ONE * form_scale
	plate.position.y = top * form_scale
	if haze != null:
		haze.queue_free()
		haze = null
	var color = look.get("color")
	if key != "" and color is Array and color.size() >= 3:
		var mesh := CapsuleMesh.new()
		mesh.radius = float(info.get("radius", 0.4)) * 1.25 * form_scale
		mesh.height = maxf(height * 1.05 * form_scale, mesh.radius * 2.0)
		haze = MeshInstance3D.new()
		haze.mesh = mesh
		haze.position.y = mesh.height / 2.0
		var mat := StandardMaterial3D.new()
		mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
		mat.albedo_color = Color(int(color[0]) / 255.0, int(color[1]) / 255.0, int(color[2]) / 255.0, 0.3)
		haze.material_override = mat
		haze.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		add_child(haze)


## Pick the animation clip from what the hero is doing. The kernel only says
## "this ability's clip started this long ago"; walking, jumping and falling
## over are read from the state.
func _choose_clip(s: Dictionary, was_alive: bool) -> void:
	if not alive:
		if was_alive or current_clip != str(slots.get("defeat", "")):
			_play(str(slots.get("defeat", "Death_A")), 0.08, 1.0, true)
		return
	var held = s.get("held")
	if held != null:
		var ab: Dictionary = (info.get("abilities", {}) as Dictionary).get(held, {})
		var hc = ab.get("animation")
		if hc != null and player.has_animation(hc):
			_play(hc, 0.1, 1.0)
			return
	var clip = s.get("anim")
	var t := float(s.get("anim_t", 0.0))
	if clip != null and player.has_animation(clip):
		var length := player.get_animation(clip).length
		var speed := 1.0
		var gap := float((info.get("clip_speed", {}) as Dictionary).get(clip, 0.0))
		if gap >= 0.25 and gap < length:
			speed = minf(2.5, length / gap)       # fits a whole swing between two uses
		if t * speed < length:
			var retriggered := t < last_anim_t
			if current_clip != clip:
				_play(clip, 0.06, speed, true)
				last_trigger = clock
			elif retriggered:
				if clock - last_trigger >= 0.25:  # a fresh use: start the clip again
					_play(clip, 0.04, speed, true)
				last_trigger = clock              # rapid re-use (a held beam): keep it flowing
			last_anim_t = t
			return
	last_anim_t = 0.0
	if not bool(s["grounded"]):
		_play(str(slots.get("jump", "Jump_Idle")), 0.12, 1.0)
	elif float(s["speed"]) > 0.8:
		_play(str(slots.get("run", "Running_A")), 0.15, clampf(float(s["speed"]) / 5.5, 0.6, 1.6))
	else:
		_play(str(slots.get("idle", "Idle")), 0.2, 1.0)


func _play(clip: String, fade: float, speed: float, restart := false) -> void:
	if player == null or not player.has_animation(clip):
		return
	if current_clip == clip and not restart:
		player.speed_scale = speed
		return
	current_clip = clip
	player.speed_scale = speed
	if restart:
		player.stop()
	player.play(clip, fade)


func _process(delta: float) -> void:
	clock += delta


## Called every frame by the main script: glide toward the latest state.
func advance(delta: float, tick_time: float) -> void:
	blend = minf(1.0, blend + delta / tick_time)
	position = from_pos.lerp(to_pos, blend)
	rotation.y = lerp_angle(from_yaw, to_yaw, blend)


## `own` is true for the hero the camera belongs to: its name plate is not shown.
func set_model_visible(v: bool, own := false) -> void:
	if model_root != null:
		model_root.visible = v
	if fallback != null:
		fallback.visible = v
	if haze != null:
		haze.visible = v
	ring.visible = v and alive
	plate.visible = v and alive and not own
