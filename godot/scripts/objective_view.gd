extends Node3D
## Draws what a game mode plays around: the zones (a goal, a hill) as rings on
## the ground, and the flag. Everything comes from the `objective` block the
## server sends each tick; this script knows no rules.

const HeroView := preload("res://scripts/hero_view.gd")

const NEUTRAL := Color8(235, 235, 225)
const GOLD := Color8(250, 204, 96)

var zones := []                 # [{ring, disc, fill, label}]
var flag: Node3D
var flag_cloth: MeshInstance3D
var flag_beam: MeshInstance3D
var flag_label: Label3D
var carried_by: Node3D           # the hero view carrying the flag, if any
var clock := 0.0


func _mat(color: Color, alpha: float) -> StandardMaterial3D:
	var m := StandardMaterial3D.new()
	m.albedo_color = Color(color.r, color.g, color.b, alpha)
	m.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	m.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	m.cull_mode = BaseMaterial3D.CULL_DISABLED
	return m


func _mesh(mesh: Mesh, color: Color, alpha: float, parent: Node3D) -> MeshInstance3D:
	var node := MeshInstance3D.new()
	node.mesh = mesh
	node.material_override = _mat(color, alpha)
	node.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	parent.add_child(node)
	return node


func _tint(node: MeshInstance3D, color: Color) -> void:
	var m: StandardMaterial3D = node.material_override
	m.albedo_color = Color(color.r, color.g, color.b, m.albedo_color.a)


func _build_zone(z: Dictionary) -> Dictionary:
	var radius := float(z["radius"])
	var root := Node3D.new()
	root.position = Vector3(-float(z["at"][0]), 0.0, float(z["at"][1]))
	add_child(root)
	var torus := TorusMesh.new()
	torus.inner_radius = radius - 0.16
	torus.outer_radius = radius
	torus.rings = 72
	torus.ring_segments = 6
	var ring := _mesh(torus, NEUTRAL, 0.9, root)
	ring.position.y = 0.08
	ring.scale.y = 0.35
	var plate := CylinderMesh.new()
	plate.top_radius = radius
	plate.bottom_radius = radius
	plate.height = 0.02
	plate.radial_segments = 48
	var disc := _mesh(plate, NEUTRAL, 0.10, root)
	disc.position.y = 0.04
	var inner := CylinderMesh.new()               # grows from the middle while the zone is being taken
	inner.top_radius = radius
	inner.bottom_radius = radius
	inner.height = 0.02
	inner.radial_segments = 48
	var fill := _mesh(inner, NEUTRAL, 0.35, root)
	fill.position.y = 0.06
	fill.visible = false
	var label := Label3D.new()
	label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	label.fixed_size = true
	label.pixel_size = 0.0011
	label.font_size = 30
	label.outline_size = 8
	label.no_depth_test = true
	label.position.y = 4.6
	root.add_child(label)
	return {"ring": ring, "disc": disc, "fill": fill, "label": label}


func _build_flag() -> void:
	flag = Node3D.new()
	add_child(flag)
	var pole_mesh := CylinderMesh.new()
	pole_mesh.top_radius = 0.045
	pole_mesh.bottom_radius = 0.045
	pole_mesh.height = 3.0
	var pole := _mesh(pole_mesh, Color8(225, 225, 230), 1.0, flag)
	pole.position.y = 1.5
	var cloth_mesh := BoxMesh.new()
	cloth_mesh.size = Vector3(1.0, 0.62, 0.04)
	flag_cloth = _mesh(cloth_mesh, GOLD, 1.0, flag)
	flag_cloth.position = Vector3(0.52, 2.65, 0.0)
	var beam_mesh := CylinderMesh.new()            # a tall thin light, so the flag can be found from anywhere
	beam_mesh.top_radius = 0.12
	beam_mesh.bottom_radius = 0.12
	beam_mesh.height = 16.0
	flag_beam = _mesh(beam_mesh, GOLD, 0.28, flag)
	flag_beam.position.y = 11.0
	flag_label = Label3D.new()                     # seen through walls, like the zone names
	flag_label.text = "FLAG"
	flag_label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	flag_label.fixed_size = true
	flag_label.pixel_size = 0.0011
	flag_label.font_size = 30
	flag_label.outline_size = 8
	flag_label.no_depth_test = true
	flag_label.position.y = 3.5
	flag.add_child(flag_label)


func apply(objective, hero_views: Dictionary) -> void:
	if objective == null:
		visible = false
		return
	visible = true
	var list: Array = objective.get("zones", [])
	while zones.size() < list.size():
		zones.append(_build_zone(list[zones.size()]))
	for i in list.size():
		var z: Dictionary = list[i]
		var parts: Dictionary = zones[i]
		var team = z.get("team")
		var color := HeroView.team_color(str(team)) if team != null else NEUTRAL
		_tint(parts["ring"], color)
		_tint(parts["disc"], color)
		var amount := clampf(float(z.get("fill", 0.0)), 0.0, 1.0)
		var fill: MeshInstance3D = parts["fill"]
		fill.visible = amount > 0.0
		if amount > 0.0:
			var who = z.get("fill_team", team)
			_tint(fill, HeroView.team_color(str(who)) if who != null else NEUTRAL)
			fill.scale = Vector3(amount, 1.0, amount)
		var label: Label3D = parts["label"]
		if str(z["name"]) == "goal":
			label.text = "%s GOAL" % str(team).to_upper()
		elif team != null:
			label.text = "%s HILL" % str(team).to_upper()
		else:
			label.text = str(z["name"]).to_upper()
		label.modulate = color
	var f = objective.get("flag")
	if f == null:
		if flag != null:
			flag.visible = false
		return
	if flag == null:
		_build_flag()
	flag.visible = str(f["state"]) != "away"
	var color := GOLD
	if f.get("team") != null:
		color = HeroView.team_color(str(f["team"]))
	_tint(flag_cloth, color)
	_tint(flag_beam, color)
	flag_label.modulate = color
	var at := Vector3(-float(f["pos"][0]), float(f["pos"][1]), float(f["pos"][2]))
	var carrier = f.get("carrier")
	carried_by = hero_views.get(int(carrier)) if carrier != null else null
	if carried_by == null:
		flag.position = at


func _process(delta: float) -> void:
	clock += delta
	if flag != null and flag.visible:
		if carried_by != null and is_instance_valid(carried_by):
			# follow the hero's drawn (smoothed) place every frame; raised so the cloth is above the head
			flag.position = carried_by.global_position + Vector3(0.0, 0.9, 0.0)
		flag_cloth.rotation.y = sin(clock * 2.2) * 0.25                     # a little life in the cloth
		flag_beam.scale.x = 1.0 + sin(clock * 3.0) * 0.15
		flag_beam.scale.z = flag_beam.scale.x
