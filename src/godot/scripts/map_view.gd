extends Node3D
## Draws the map the server describes: models for a map built from a kit, or
## plain boxes for a map that is only a list of solids. It also keeps the
## solids as boxes, so the camera can be kept out of walls.

const MAX_LIGHTS := 24          # torches that actually cast light; the rest are only models

var solids: Array = []          # [{centre: Vector3, half: Vector3, yaw: float}] in Godot coordinates
var bounds := Rect2()
var pieces := 0
var triangles := 0
var _meshes := {}               # model path -> [{mesh, xform}] for each drawable part in it


func build(map: Dictionary, pack_root: String) -> void:
	var b: Array = map["bounds"]
	bounds = Rect2(b[0], b[1], b[2] - b[0], b[3] - b[1])
	for s in map.get("solids", []):
		var at: Array = s["at"]
		var size: Array = s["size"]
		solids.append({
			"centre": Vector3(-at[0], at[1] + size[1] / 2.0, at[2]),
			"half": Vector3(size[0], size[1], size[2]) / 2.0,
			"yaw": -deg_to_rad(float(s.get("yaw", 0.0))),
		})
	var scenery: Array = map.get("scenery", [])
	var indoors := not scenery.is_empty()
	_environment(indoors)
	if indoors:
		_build_scenery(scenery, pack_root)
	else:
		_build_boxes(map.get("solids", []))


# ------------------------------------------------------------ light and sky
func _environment(indoors: bool) -> void:
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.tonemap_mode = Environment.TONE_MAPPER_FILMIC
	var sun := DirectionalLight3D.new()
	sun.shadow_enabled = true
	sun.directional_shadow_mode = DirectionalLight3D.SHADOW_PARALLEL_2_SPLITS
	sun.directional_shadow_max_distance = 60.0
	if indoors:                                    # a dungeon: cool dim light from above, warm torches
		env.background_color = Color(0.03, 0.03, 0.045)
		env.ambient_light_color = Color(0.6, 0.63, 0.74)
		env.ambient_light_energy = 0.38
		sun.light_color = Color(0.86, 0.9, 1.0)
		sun.light_energy = 0.55
		sun.rotation_degrees = Vector3(-62, 28, 0)
	else:
		env.background_color = Color(0.56, 0.7, 0.86)
		env.ambient_light_color = Color(0.75, 0.8, 0.9)
		env.ambient_light_energy = 0.42
		sun.light_energy = 0.7
		sun.rotation_degrees = Vector3(-55, 35, 0)
	var we := WorldEnvironment.new()
	we.environment = env
	add_child(we)
	add_child(sun)


# ---------------------------------------------------------------- kit maps
func _build_scenery(scenery: Array, pack_root: String) -> void:
	var box_meshes := {}
	var box_mats := {}
	var lights := 0
	for s in scenery:
		var at: Array = s["at"]
		var pos := Vector3(-at[0], at[1], at[2])
		var yaw := -deg_to_rad(float(s.get("yaw", 0.0)))
		if s.has("box"):
			var size: Array = s["box"]
			var key := "%s,%s,%s" % [size[0], size[1], size[2]]
			if not box_meshes.has(key):
				var bm := BoxMesh.new()
				bm.size = Vector3(size[0], size[1], size[2])
				box_meshes[key] = bm
			var c: Array = s.get("color", [44, 42, 50])
			var ckey := "%s,%s,%s" % [c[0], c[1], c[2]]
			if not box_mats.has(ckey):
				var mat := StandardMaterial3D.new()
				mat.albedo_color = Color8(int(c[0]), int(c[1]), int(c[2]))
				mat.roughness = 1.0
				box_mats[ckey] = mat
			var mi := MeshInstance3D.new()
			mi.mesh = box_meshes[key]
			mi.material_override = box_mats[ckey]
			mi.position = pos + Vector3(0, size[1] / 2.0, 0)
			mi.rotation.y = yaw
			mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
			add_child(mi)
			continue
		var path := pack_root.path_join(str(s["model"]))
		var parts: Array = _model_parts(path)
		var k := float(s.get("scale", 1.0))
		var base := Transform3D(Basis(Vector3.UP, yaw).scaled(Vector3(k, k, k)), pos)
		var is_floor := str(s["model"]).get_file().begins_with("floor_tile") or str(s["model"]).get_file().begins_with("floor_wood")
		for part in parts:
			var mi := MeshInstance3D.new()
			mi.mesh = part["mesh"]
			mi.transform = base * (part["xform"] as Transform3D)
			if is_floor:
				mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
			add_child(mi)
			pieces += 1
			triangles += int(part["tris"])
		if s.has("light") and lights < MAX_LIGHTS:
			var l: Dictionary = s["light"]
			var la: Array = l["at"]
			var lc: Array = l.get("color", [255, 200, 140])
			var omni := OmniLight3D.new()
			omni.position = Vector3(-la[0], la[1], la[2])
			omni.light_color = Color8(int(lc[0]), int(lc[1]), int(lc[2]))
			omni.light_energy = float(l.get("energy", 2.0))
			omni.omni_range = float(l.get("range", 10.0))
			omni.omni_attenuation = 1.4
			omni.shadow_enabled = false
			add_child(omni)
			lights += 1
	# darkness under and around everything, so gaps never show the sky colour
	var ground := MeshInstance3D.new()
	var plane := PlaneMesh.new()
	plane.size = Vector2(bounds.size.x + 80.0, bounds.size.y + 80.0)
	ground.mesh = plane
	ground.position = Vector3(-bounds.get_center().x, -0.12, bounds.get_center().y)
	var gm := StandardMaterial3D.new()
	gm.albedo_color = Color(0.06, 0.06, 0.075)
	gm.roughness = 1.0
	ground.material_override = gm
	add_child(ground)


## The drawable parts of one model file, loaded once and shared by every copy.
func _model_parts(path: String) -> Array:
	if _meshes.has(path):
		return _meshes[path]
	var out := []
	if FileAccess.file_exists(path):
		var doc := GLTFDocument.new()
		var state := GLTFState.new()
		if doc.append_from_file(path, state) == OK:
			var root := doc.generate_scene(state) as Node3D
			for mi: MeshInstance3D in root.find_children("*", "MeshInstance3D", true, false):
				if String(mi.name).ends_with("_door"):
					continue                           # doorways are drawn open
				var xform := Transform3D.IDENTITY
				var n: Node = mi
				while n != root and n is Node3D:
					xform = (n as Node3D).transform * xform
					n = n.get_parent()
				var tris := 0
				for surf in mi.mesh.get_surface_count():
					var arrays := mi.mesh.surface_get_arrays(surf)
					var idx = arrays[Mesh.ARRAY_INDEX]
					tris += (idx.size() if idx != null else (arrays[Mesh.ARRAY_VERTEX] as PackedVector3Array).size()) / 3
					var mat := mi.mesh.surface_get_material(surf) as BaseMaterial3D
					if mat != null:
						mat.roughness = 0.95
						mat.metallic = 0.0
				out.append({"mesh": mi.mesh, "xform": xform, "tris": tris})
			root.free()
	else:
		push_warning("map piece not found: " + path)
	_meshes[path] = out
	return out


# ---------------------------------------------------------------- box maps
func _build_boxes(list: Array) -> void:
	var floor_mi := MeshInstance3D.new()
	var plane := PlaneMesh.new()
	plane.size = Vector2(bounds.size.x + 4.0, bounds.size.y + 4.0)
	floor_mi.mesh = plane
	floor_mi.position = Vector3(-bounds.get_center().x, 0, bounds.get_center().y)
	var fm := StandardMaterial3D.new()
	fm.albedo_color = Color8(86, 96, 92)
	fm.roughness = 1.0
	floor_mi.material_override = fm
	add_child(floor_mi)
	var mats := {}
	for s in list:
		var at: Array = s["at"]
		var size: Array = s["size"]
		var c: Array = s.get("color", [128, 132, 142])
		var ckey := "%s,%s,%s" % [c[0], c[1], c[2]]
		if not mats.has(ckey):
			var mat := StandardMaterial3D.new()
			mat.albedo_color = Color8(int(c[0]), int(c[1]), int(c[2]))
			mat.roughness = 1.0
			mats[ckey] = mat
		var bm := BoxMesh.new()
		bm.size = Vector3(size[0], size[1], size[2])
		var mi := MeshInstance3D.new()
		mi.mesh = bm
		mi.material_override = mats[ckey]
		mi.position = Vector3(-at[0], at[1] + size[1] / 2.0, at[2])
		mi.rotation.y = -deg_to_rad(float(s.get("yaw", 0.0)))
		add_child(mi)
		pieces += 1
		triangles += 12


# ------------------------------------------------------- keeping cameras out
## How far a ray travels before it meets a solid, or `max_dist` if it meets none.
func ray_hit(origin: Vector3, dir: Vector3, max_dist: float) -> float:
	var best := max_dist
	for s in solids:
		var c: Vector3 = s["centre"]
		var h: Vector3 = s["half"]
		var rot := Basis(Vector3.UP, -float(s["yaw"]))       # into the box's own axes
		var o := rot * (origin - c)
		var d := rot * dir
		var tmin := 0.0
		var tmax := best
		var hit := true
		for axis in 3:
			if absf(d[axis]) < 1e-6:
				if absf(o[axis]) > h[axis]:
					hit = false
					break
			else:
				var t1 := (-h[axis] - o[axis]) / d[axis]
				var t2 := (h[axis] - o[axis]) / d[axis]
				if t1 > t2:
					var tmp := t1
					t1 = t2
					t2 = tmp
				tmin = maxf(tmin, t1)
				tmax = minf(tmax, t2)
				if tmin > tmax:
					hit = false
					break
		if hit and tmin < best:
			best = tmin
	return best
