extends Node3D
## Deployables and short-lived effects: barriers, zones, projectiles, shots,
## explosions and melee swings.
##
## A deployable is drawn from what its hero file gives it:
##   - `model`: glTF pieces, sized and placed as the file says
##   - `look`: a named particle look (fire, frost, heal, dark, dust, gold)
## With neither, it falls back to a plain see-through shape in the team's
## colour (green if it helps, orange if it harms), which is also exactly the
## shape the kernel collides with.

const HeroView := preload("res://scripts/hero_view.gd")

const GOOD := Color8(96, 214, 124)
const HARM := Color8(255, 150, 60)
const SWING := Color8(255, 236, 170)

# The particle looks. Colours run from birth to death; `rise` is how fast the
# particles climb (negative = fall); `add` makes them glow instead of cover.
const LOOKS := {
	"fire": {"from": Color(1.0, 0.72, 0.25, 0.5), "to": Color(0.85, 0.15, 0.02, 0.0), "rise": 2.4, "size": 0.42, "add": true},
	"frost": {"from": Color(0.7, 0.9, 1.0, 0.42), "to": Color(0.35, 0.6, 1.0, 0.0), "rise": 0.5, "size": 0.34, "add": true},
	"heal": {"from": Color(0.45, 1.0, 0.55, 0.6), "to": Color(0.15, 0.8, 0.35, 0.0), "rise": 1.5, "size": 0.22, "add": true},
	"dark": {"from": Color(0.7, 0.3, 0.95, 0.8), "to": Color(0.22, 0.04, 0.38, 0.0), "rise": 0.9, "size": 0.36, "add": false},
	"dust": {"from": Color(0.75, 0.7, 0.62, 0.6), "to": Color(0.55, 0.5, 0.45, 0.0), "rise": 0.6, "size": 0.6, "add": false},
	"gold": {"from": Color(1.0, 0.85, 0.35, 0.6), "to": Color(1.0, 0.6, 0.1, 0.0), "rise": 1.2, "size": 0.24, "add": true},
}

var pack_root := ""
var my_team := ""           # the team this view plays for ("" when watching): decides how a veil is drawn
var hero_states := {}       # hero id -> its latest state, and
var hero_infos := {}        # hero file id -> its entry from `hello`: for a thing drawn as the hero that made it
var things := {}            # id -> {node: Node3D, to: Vector3, from: Vector3, yaw: float}
var fx: Array = []          # [{node, t, life, kind, radius}]
var swings := {}            # hero id -> MeshInstance3D
var streams := {}           # hero id -> {node: CPUParticles3D, last: float} for held jets (flame, frost)
var clock := 0.0
var _mats := {}
var _models := {}           # "file|part" -> {mesh: Mesh, aabb: AABB} or null
var _blob: Texture2D
var _particle_mats := {}


func _mat(color: Color, alpha: float, unshaded := true) -> StandardMaterial3D:
	var key := "%s/%s/%s" % [color.to_html(false), alpha, unshaded]
	if not _mats.has(key):
		var m := StandardMaterial3D.new()
		m.albedo_color = Color(color.r, color.g, color.b, alpha)
		if alpha < 1.0:
			m.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
		if unshaded:
			m.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		m.cull_mode = BaseMaterial3D.CULL_DISABLED
		_mats[key] = m
	return _mats[key]


func _color_for(d: Dictionary) -> Color:
	if d.has("color"):
		var c: Array = d["color"]
		return Color8(int(c[0]), int(c[1]), int(c[2]))
	match str(d.get("tone", "team")):
		"good":
			return GOOD
		"bad":
			return HARM
	return HeroView.team_color(str(d.get("team", "")))


func _shape(mesh: Mesh, mat: Material, at := Vector3.ZERO) -> MeshInstance3D:
	var mi := MeshInstance3D.new()
	mi.mesh = mesh
	mi.material_override = mat
	mi.position = at
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	return mi


# ------------------------------------------------------------------ models
## One piece of a model file, loaded once: its mesh and how big it is.
func _model(file: String, part: String) -> Variant:
	var key := file + "|" + part
	if _models.has(key):
		return _models[key]
	var found = null
	var path := pack_root.path_join("heroes").path_join(file)
	if FileAccess.file_exists(path):
		var doc := GLTFDocument.new()
		var state := GLTFState.new()
		if doc.append_from_file(path, state) == OK:
			var root := doc.generate_scene(state) as Node3D
			for mi: MeshInstance3D in root.find_children("*", "MeshInstance3D", true, false):
				if (part == "" and mi.skin == null) or String(mi.name) == part:
					found = {"mesh": mi.mesh, "aabb": mi.mesh.get_aabb()}
					break
			root.free()
	_models[key] = found
	return found


## Build the pieces a hero file's `model` asks for. Returns how many were made.
func _add_models(node: Node3D, d: Dictionary, team_col: Color) -> int:
	var made := 0
	for m in d.get("models", []):
		var piece = _model(str(m.get("file", "")), str(m.get("part", "")))
		if piece == null:
			continue
		var box: AABB = piece["aabb"]
		var scale := Vector3.ONE
		if m.get("fit") is Array:                      # stretch to exactly this width, height and depth
			var fit: Array = m["fit"]
			scale = Vector3(fit[0] / maxf(box.size.x, 0.001), fit[1] / maxf(box.size.y, 0.001), fit[2] / maxf(box.size.z, 0.001))
		elif m.get("height") != null:                  # keep its proportions, at this height
			var k := float(m["height"]) / maxf(box.size.y, 0.001)
			scale = Vector3(k, k, k)
		var centre_anchor := str(m.get("anchor", "centre" if d.get("flies", false) else "base")) == "centre"
		var anchor := box.get_center() if centre_anchor else Vector3(box.get_center().x, box.position.y, box.get_center().z)
		var at: Array = m.get("at", [0, 0, 0]) if m.get("at") != null else [0, 0, 0]
		var holder := Node3D.new()                     # turns and places; the mesh inside is scaled and centred
		holder.position = Vector3(-at[0], at[1], at[2])
		holder.rotation.y = -deg_to_rad(float(m.get("yaw", 0.0)))
		var mi := MeshInstance3D.new()
		mi.mesh = piece["mesh"]
		mi.scale = scale
		mi.position = -(anchor * scale)
		if bool(m.get("ghost", false)):                # see-through and faintly glowing, in the team's colour
			var src := (piece["mesh"] as Mesh).surface_get_material(0) as BaseMaterial3D
			var gm := StandardMaterial3D.new()
			if src != null:
				gm.albedo_texture = src.albedo_texture
			gm.albedo_color = Color(0.6 + team_col.r * 0.4, 0.6 + team_col.g * 0.4, 0.6 + team_col.b * 0.4, 0.62)
			gm.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
			gm.emission_enabled = true
			gm.emission = team_col
			gm.emission_energy_multiplier = 0.55
			gm.cull_mode = BaseMaterial3D.CULL_DISABLED
			mi.material_override = gm
			mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		holder.add_child(mi)
		if float(m.get("spin", 0.0)) != 0.0:
			holder.set_meta("spin", deg_to_rad(float(m["spin"])))
		node.add_child(holder)
		made += 1
	return made


# --------------------------------------------------------------- particles
func _soft_blob() -> Texture2D:
	if _blob == null:
		var g := Gradient.new()
		g.set_color(0, Color(1, 1, 1, 1))
		g.set_color(1, Color(1, 1, 1, 0))
		var t := GradientTexture2D.new()
		t.gradient = g
		t.fill = GradientTexture2D.FILL_RADIAL
		t.fill_from = Vector2(0.5, 0.5)
		t.fill_to = Vector2(1.0, 0.5)
		t.width = 64
		t.height = 64
		_blob = t
	return _blob


## A particle emitter in one of the named looks. The caller sets where the
## particles are born and how they move.
func _emitter(look: String, amount: int, lifetime: float) -> CPUParticles3D:
	var spec: Dictionary = LOOKS.get(look, LOOKS["dust"])
	var p := CPUParticles3D.new()
	p.amount = maxi(amount, 1)
	p.lifetime = lifetime
	p.local_coords = false
	var quad := QuadMesh.new()
	quad.size = Vector2(1, 1)
	p.mesh = quad
	if not _particle_mats.has(look):
		var mat := StandardMaterial3D.new()
		mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		mat.vertex_color_use_as_albedo = true
		mat.albedo_texture = _soft_blob()
		mat.billboard_mode = BaseMaterial3D.BILLBOARD_PARTICLES
		mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
		if bool(spec["add"]):
			mat.blend_mode = BaseMaterial3D.BLEND_MODE_ADD
		mat.cull_mode = BaseMaterial3D.CULL_DISABLED
		_particle_mats[look] = mat
	p.material_override = _particle_mats[look]
	var ramp := Gradient.new()
	ramp.set_color(0, spec["from"])
	ramp.set_color(1, spec["to"])
	p.color_ramp = ramp
	p.scale_amount_min = float(spec["size"]) * 0.6
	p.scale_amount_max = float(spec["size"]) * 1.2
	p.gravity = Vector3(0, float(spec["rise"]), 0)
	p.direction = Vector3.UP
	p.spread = 30.0
	p.initial_velocity_min = 0.1
	p.initial_velocity_max = 0.5
	p.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	return p


func _build_thing(d: Dictionary) -> Node3D:
	var node := Node3D.new()
	var color := _color_for(d)
	var team_col := HeroView.team_color(str(d.get("team", "")))
	var look := str(d.get("fx", ""))
	if d.get("clone") != null and hero_states.has(int(d["clone"])):
		# an illusion of the hero that made it: drawn exactly as that hero is, name and health bar included
		var owner_state: Dictionary = hero_states[int(d["clone"])]
		var copy := HeroView.new()
		node.add_child(copy)
		copy.setup(-1, hero_infos.get(str(owner_state["def"]), {}), str(owner_state["team"]), str(owner_state["name"]), pack_root)
		node.set_meta("clone", copy)
		return node
	var has_model := _add_models(node, d, team_col) > 0
	if has_model:
		pass                                           # the model stands in for the plain shape
	elif d.has("box"):                                 # a wall or a barrier you cannot walk through
		var size: Array = d["box"]
		var bm := BoxMesh.new()
		bm.size = Vector3(size[0], size[1], size[2])
		node.add_child(_shape(bm, _mat(team_col.lightened(0.35), 0.5), Vector3(0, size[1] / 2.0, 0)))
	elif d.has("ball"):                                # a projectile
		var sm := SphereMesh.new()
		sm.radius = float(d["ball"])
		sm.height = sm.radius * 2.0
		sm.radial_segments = 12
		sm.rings = 6
		var ball_col: Color = (LOOKS[look]["from"] as Color) if LOOKS.has(look) else color
		node.add_child(_shape(sm, _mat(Color(ball_col.r, ball_col.g, ball_col.b), 1.0)))
	if d.get("flies", false) and LOOKS.has(look):       # a trail behind anything thrown or shot
		var trail := _emitter(look, 26, 0.45)
		trail.emission_shape = CPUParticles3D.EMISSION_SHAPE_SPHERE
		trail.emission_sphere_radius = 0.08
		trail.scale_amount_min *= 0.6
		trail.scale_amount_max *= 0.6
		node.add_child(trail)
	if d.has("sensor"):                                # a zone that does something to whoever is inside
		var sd: Dictionary = d["sensor"]
		var zone_col: Color = (LOOKS[look]["from"] as Color) if LOOKS.has(look) else color
		zone_col.a = 1.0
		if sd.has("radius"):
			var r := float(sd["radius"])
			if LOOKS.has(look):                        # the zone is filled with its look instead of a flat disc
				var zp := _emitter(look, clampi(int(r * r * 2.2), 16, 220), 1.1)
				zp.emission_shape = CPUParticles3D.EMISSION_SHAPE_RING
				zp.emission_ring_axis = Vector3.UP
				zp.emission_ring_radius = r * 0.97
				zp.emission_ring_inner_radius = 0.0
				zp.emission_ring_height = 0.1
				zp.position.y = 0.15
				node.add_child(zp)
				color = zone_col
			else:
				var disc := CylinderMesh.new()
				disc.top_radius = r
				disc.bottom_radius = r
				disc.height = 0.04
				disc.radial_segments = 40
				node.add_child(_shape(disc, _mat(color, 0.1), Vector3(0, 0.07, 0)))
			var rim := TorusMesh.new()
			rim.inner_radius = r - 0.06
			rim.outer_radius = r + 0.06
			rim.rings = 48
			rim.ring_segments = 4
			var rim_mi := _shape(rim, _mat(color, 0.9), Vector3(0, 0.08, 0))
			rim_mi.scale = Vector3(1, 0.3, 1)
			node.add_child(rim_mi)
		elif sd.has("size"):
			var size: Array = sd["size"]
			if LOOKS.has(look):                        # a wall of fire, frost...
				var wp := _emitter(look, clampi(int(size[0] * size[1] * 7.0), 24, 260), 0.9)
				wp.emission_shape = CPUParticles3D.EMISSION_SHAPE_BOX
				wp.emission_box_extents = Vector3(size[0] / 2.0, size[1] * 0.3, maxf(size[2] / 2.0, 0.1))
				wp.position.y = size[1] * 0.3
				node.add_child(wp)
			var bm := BoxMesh.new()
			bm.size = Vector3(size[0], size[1], size[2])
			node.add_child(_shape(bm, _mat(zone_col, 0.1 if LOOKS.has(look) else 0.28), Vector3(0, size[1] / 2.0, 0)))
	if bool(d.get("veil", false)) and d.has("sensor") and (d["sensor"] as Dictionary).has("radius"):
		# a cloud nobody outside can see into: its own team sees through it, everyone else sees a dark ball
		var r := float(d["sensor"]["radius"])
		var mine := my_team != "" and str(d.get("team", "")) == my_team
		var veil_col: Color = (LOOKS[look]["to"] as Color).darkened(0.5) if LOOKS.has(look) else Color8(26, 14, 40)
		var veil_mat := _mat(Color(veil_col.r, veil_col.g, veil_col.b), 0.2 if mine or my_team == "" else 0.97)
		if (d["sensor"] as Dictionary).has("height"):      # a column
			var tall := float(d["sensor"]["height"])
			var cm := CylinderMesh.new()
			cm.top_radius = r
			cm.bottom_radius = r
			cm.height = tall
			node.add_child(_shape(cm, veil_mat, Vector3(0, tall / 2.0, 0)))
		else:
			var vm := SphereMesh.new()
			vm.radius = r
			vm.height = r * 2.0
			node.add_child(_shape(vm, veil_mat, Vector3(0, 0.1, 0)))
	if d.has("hit") and not d.has("box") and not has_model:   # something you can shoot that is not a wall (a held shield)
		for h in d["hit"]:
			var at: Array = h["at"]
			var p: Array = d["pos"]
			# the server gives hit shapes in world space; put them back in the thing's own space
			var world := Vector3(-at[0], at[1], at[2]) - Vector3(-p[0], p[1], p[2])
			var local := Basis(Vector3.UP, float(d["yaw"])) * world
			if h.has("size"):
				var size: Array = h["size"]
				var bm := BoxMesh.new()
				bm.size = Vector3(size[0], size[1], size[2])
				node.add_child(_shape(bm, _mat(team_col.lightened(0.3), 0.38), local))
			else:
				var sm := SphereMesh.new()
				sm.radius = float(h.get("radius", 0.3))
				sm.height = sm.radius * 2.0
				node.add_child(_shape(sm, _mat(team_col.lightened(0.3), 0.38), local))
	if node.get_child_count() == 0:                     # nothing to show: a small marker
		var sm := SphereMesh.new()
		sm.radius = 0.15
		sm.height = 0.3
		node.add_child(_shape(sm, _mat(color, 1.0), Vector3(0, 0.2, 0)))
	return node


func apply_state(list: Array) -> void:
	var seen := {}
	for d in list:
		var id := int(d["id"])
		seen[id] = true
		var p: Array = d["pos"]
		var pos := Vector3(-p[0], p[1], p[2])
		if not things.has(id):
			var node := _build_thing(d)
			node.position = pos
			node.rotation.y = -float(d["yaw"])
			add_child(node)
			things[id] = {"node": node, "from": pos, "to": pos, "blend": 1.0}
		var t: Dictionary = things[id]
		var n: Node3D = t["node"]
		if n.has_meta("clone"):                        # an illusion walks when it moves and stands when it does not
			var copy: HeroView = n.get_meta("clone")
			var moving := pos.distance_to(t["to"]) > 0.02
			copy._play(str(copy.slots.get("run", "Running_A")) if moving else str(copy.slots.get("idle", "Idle")), 0.15, 1.0)
		t["from"] = n.position
		t["to"] = pos
		t["blend"] = 0.0
		n.rotation.y = -float(d["yaw"])
	for id in things.keys():
		if not seen.has(id):
			(things[id]["node"] as Node3D).queue_free()
			things.erase(id)


func apply_swings(heroes: Array) -> void:
	var seen := {}
	for h in heroes:
		if not h.has("swing"):
			continue
		var id := int(h["id"])
		seen[id] = true
		var sw: Dictionary = h["swing"]
		if not swings.has(id):
			var mesh: Mesh
			if sw.get("size") != null:
				var size: Array = sw["size"]
				var bm := BoxMesh.new()
				bm.size = Vector3(size[0], size[1], size[2])
				mesh = bm
			else:
				var sm := SphereMesh.new()
				sm.radius = float(sw.get("radius", 0.5))
				sm.height = sm.radius * 2.0
				mesh = sm
			var mi := _shape(mesh, _mat(SWING, 0.22))
			add_child(mi)
			swings[id] = mi
		var at: Array = sw["at"]
		var node: MeshInstance3D = swings[id]
		node.position = Vector3(-at[0], at[1], at[2])
		node.rotation.y = -float(h["yaw"])
	for id in swings.keys():
		if not seen.has(id):
			(swings[id] as Node3D).queue_free()
			swings.erase(id)


# ------------------------------------------------------------------ effects
## A held jet (a flame thrower, a frost cannon): one emitter per hero, pointed
## along the latest shot and switched off a moment after the shots stop.
func add_stream(hero_id: int, a: Vector3, b: Vector3, look: String) -> void:
	var length := a.distance_to(b)
	if length < 0.2:
		return
	if not streams.has(hero_id) or (streams[hero_id]["look"] != look):
		if streams.has(hero_id):
			(streams[hero_id]["node"] as Node).queue_free()
		var p := _emitter(look, 46, 0.4)
		p.spread = 7.0
		p.gravity = Vector3(0, float(LOOKS[look]["rise"]) * 0.4, 0)
		add_child(p)
		streams[hero_id] = {"node": p, "look": look, "last": clock}
	var s: Dictionary = streams[hero_id]
	var node: CPUParticles3D = s["node"]
	var dir := (b - a) / length
	node.global_position = a + dir * 0.4
	node.direction = dir
	node.initial_velocity_min = length / 0.4 * 0.85
	node.initial_velocity_max = length / 0.4
	node.emitting = true
	s["last"] = clock


func add_ray(a: Vector3, b: Vector3, color: Color, wide: bool, look := "") -> void:
	var length := a.distance_to(b)
	if length < 0.05:
		return
	if LOOKS.has(look):
		var lc: Color = LOOKS[look]["from"]
		color = Color(lc.r, lc.g, lc.b)
		var puff := _emitter(look, 10, 0.35)            # a small flash where the shot lands
		puff.one_shot = true
		puff.explosiveness = 1.0
		puff.spread = 180.0
		puff.initial_velocity_max = 1.6
		add_child(puff)
		puff.global_position = b
		puff.emitting = true
		fx.append({"node": puff, "t": 0.0, "life": 0.6, "kind": "puff"})
	var bm := BoxMesh.new()
	var w := 0.09 if wide else 0.04
	bm.size = Vector3(w, w, length)
	var mi := _shape(bm, _mat(color, 0.9))
	add_child(mi)
	mi.position = (a + b) / 2.0
	var dir := (b - a) / length
	mi.look_at(mi.position + dir, Vector3.UP if absf(dir.y) < 0.99 else Vector3.RIGHT)
	fx.append({"node": mi, "t": 0.0, "life": 0.1, "kind": "ray"})


func add_burst(at: Vector3, radius: float, color: Color, look := "") -> void:
	## An explosion or a pulse: a ring that spreads along the ground, and a fainter one at the height it went off.
	if LOOKS.has(look):
		var lc: Color = LOOKS[look]["from"]
		color = Color(lc.r, lc.g, lc.b)
		var boom := _emitter(look, clampi(int(radius * 9.0), 24, 110), 0.55)
		boom.one_shot = true
		boom.explosiveness = 0.95
		boom.spread = 180.0
		boom.emission_shape = CPUParticles3D.EMISSION_SHAPE_SPHERE
		boom.emission_sphere_radius = minf(radius * 0.2, 0.8)
		boom.initial_velocity_min = radius * 0.7
		boom.initial_velocity_max = radius * 1.7
		boom.damping_min = radius * 1.5
		boom.damping_max = radius * 2.5
		boom.scale_amount_min *= 1.1
		boom.scale_amount_max *= 1.4
		add_child(boom)
		boom.global_position = Vector3(at.x, maxf(at.y, 0.5), at.z)
		boom.emitting = true
		fx.append({"node": boom, "t": 0.0, "life": 0.9, "kind": "puff"})
	for level in 2:
		var ring := TorusMesh.new()
		ring.inner_radius = 0.96
		ring.outer_radius = 1.0
		ring.rings = 48
		ring.ring_segments = 4
		var mat := StandardMaterial3D.new()
		mat.albedo_color = Color(color.r, color.g, color.b, 0.9 if level == 0 else 0.45)
		mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
		mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		mat.cull_mode = BaseMaterial3D.CULL_DISABLED
		var y := maxf(at.y - 0.8, 0.08) if level == 0 else at.y
		var mi := _shape(ring, mat, Vector3(at.x, y, at.z))
		add_child(mi)
		fx.append({"node": mi, "t": 0.0, "life": 0.32, "kind": "burst", "radius": radius * (1.0 if level == 0 else 0.8),
				"mat": mat, "alpha": mat.albedo_color.a})
		if absf(at.y - y) < 0.3:
			break                                    # it went off at ground level: one ring is enough


func advance(delta: float, tick_time: float) -> void:
	clock += delta
	for t in things.values():
		t["blend"] = minf(1.0, float(t["blend"]) + delta / tick_time)
		var thing: Node3D = t["node"]
		thing.position = (t["from"] as Vector3).lerp(t["to"], t["blend"])
		for child in thing.get_children():              # thrown things tumble
			if child.has_meta("spin"):
				(child as Node3D).rotate_x(float(child.get_meta("spin")) * delta)
	for id in streams.keys():
		var s: Dictionary = streams[id]
		if clock - float(s["last"]) > 0.18:
			(s["node"] as CPUParticles3D).emitting = false
		if clock - float(s["last"]) > 1.5:
			(s["node"] as Node).queue_free()
			streams.erase(id)
	var keep: Array = []
	for f in fx:
		f["t"] = float(f["t"]) + delta
		var node: Node3D = f["node"]
		if f["t"] >= f["life"]:
			node.queue_free()
			continue
		if f["kind"] == "burst":
			var p := float(f["t"]) / float(f["life"])
			var r := float(f["radius"]) * (0.3 + 0.7 * p)
			node.scale = Vector3(r, maxf(r * 0.12, 0.4), r)
			var mat: StandardMaterial3D = f["mat"]
			var c := mat.albedo_color
			c.a = float(f["alpha"]) * (1.0 - p * p)
			mat.albedo_color = c
		keep.append(f)
	fx = keep
