extends Node3D
## Draws the areas any map can mark, whatever the game mode: health packs and
## safe areas. Everything comes from the `areas` list the server sends each
## tick; this script knows no rules.
##
## A health pack is a green cross turning above a ring on the floor. While it
## is taken the cross is gone, the ring is dim, and a number counts down the
## seconds until it is back. A safe area is a faint disc in its team's colour.

const HeroView := preload("res://scripts/hero_view.gd")

const HEALTH := Color8(96, 224, 128)
const NEUTRAL := Color8(235, 235, 225)

var areas := []                 # one per area, in the server's order: {kind, ring, disc, cross, label}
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


func _fade(node: MeshInstance3D, color: Color, alpha: float) -> void:
	var m: StandardMaterial3D = node.material_override
	m.albedo_color = Color(color.r, color.g, color.b, alpha)


func _build(a: Dictionary) -> Dictionary:
	var radius := float(a["radius"])
	var root := Node3D.new()
	# `floor` is how high the ground is there: a pack can sit on top of a raised block
	root.position = Vector3(-float(a["at"][0]), float(a.get("floor", 0.0)), float(a["at"][1]))
	add_child(root)
	var torus := TorusMesh.new()
	torus.inner_radius = radius - 0.12
	torus.outer_radius = radius
	torus.rings = 48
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
	var label := Label3D.new()
	label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	label.fixed_size = true
	label.pixel_size = 0.0011
	label.font_size = 28
	label.outline_size = 8
	label.position.y = 1.9
	root.add_child(label)
	var cross: Node3D = null
	if str(a["kind"]) == "health":
		cross = Node3D.new()
		cross.position.y = 1.1
		root.add_child(cross)
		var upright := BoxMesh.new()
		upright.size = Vector3(0.26, 0.9, 0.26)
		_mesh(upright, HEALTH, 1.0, cross)
		var across := BoxMesh.new()
		across.size = Vector3(0.9, 0.26, 0.26)
		_mesh(across, HEALTH, 1.0, cross)
	return {"kind": str(a["kind"]), "ring": ring, "disc": disc, "cross": cross, "label": label}


func apply(list) -> void:
	if list == null:
		list = []
	visible = list.size() > 0
	while areas.size() < list.size():
		areas.append(_build(list[areas.size()]))
	for i in list.size():
		var a: Dictionary = list[i]
		var parts: Dictionary = areas[i]
		var label: Label3D = parts["label"]
		if parts["kind"] == "health":
			var wait := float(a.get("ready_in", 0.0))
			var there := wait <= 0.0
			(parts["cross"] as Node3D).visible = there
			_fade(parts["ring"], HEALTH, 0.9 if there else 0.3)
			_fade(parts["disc"], HEALTH, 0.14 if there else 0.04)
			label.text = "" if there else str(int(ceil(wait)))
			label.modulate = HEALTH
		else:
			var team = a.get("team")
			var color := HeroView.team_color(str(team)) if team != null else NEUTRAL
			_fade(parts["ring"], color, 0.7)
			_fade(parts["disc"], color, 0.12)
			label.text = "SAFE"
			label.modulate = color


func _process(delta: float) -> void:
	clock += delta
	for parts in areas:
		var cross = parts["cross"]
		if cross != null and (cross as Node3D).visible:
			(cross as Node3D).rotation.y = clock * 1.6
			(cross as Node3D).position.y = 1.1 + sin(clock * 2.0) * 0.12
