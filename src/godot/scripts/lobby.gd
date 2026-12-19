extends Control
## The screens before a round: the front menu (play alone, host, join by
## address) and the lobby (pick a hero, ready up).
##
## Like the rest of the view, this decides nothing. The lobby shows what the
## server says the lobby is, and each button only sends a request; the server
## answers with the new state of the lobby for everyone.

signal play_alone
signal host_game
signal join_game(address: String)
signal claim(hero: String)
signal unclaim
signal ready_changed(value: bool)
signal watch
signal leave

const HeroView := preload("res://scripts/hero_view.gd")

var menu_page: Control
var lobby_page: Control
var name_edit: LineEdit
var address_edit: LineEdit
var menu_status: Label
var lobby_title: Label
var lobby_status: Label
var lobby_hint: Label
var team_boxes := {}             # team -> VBoxContainer of hero buttons
var teams_row: HBoxContainer
var build_pick: OptionButton
var tune_box: CheckBox
var ready_button: Button
var watch_button: Button
var last_lobby: Dictionary = {}


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	var shade := ColorRect.new()
	shade.color = Color(0.05, 0.055, 0.075, 0.93)
	shade.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(shade)
	menu_page = _build_menu()
	lobby_page = _build_lobby()
	add_child(menu_page)
	add_child(lobby_page)
	show_menu("")


func tuning() -> bool:
	## Is the "Tuning mode" box ticked? A game started from the menu is then a tuning game.
	return tune_box != null and tune_box.button_pressed


func player_name() -> String:
	var n := name_edit.text.strip_edges()
	return n if n != "" else "Player"


# ------------------------------------------------------------- small tools
func _label(text: String, size: int, color := Color(0.94, 0.94, 0.94)) -> Label:
	var l := Label.new()
	l.text = text
	l.add_theme_font_size_override("font_size", size)
	l.add_theme_color_override("font_color", color)
	l.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	return l


func _button(text: String, width := 360.0) -> Button:
	var b := Button.new()
	b.text = text
	b.custom_minimum_size = Vector2(width, 44)
	b.add_theme_font_size_override("font_size", 20)
	return b


func _centred_column(gap: int) -> Array:
	var centre := CenterContainer.new()
	centre.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	var column := VBoxContainer.new()
	column.add_theme_constant_override("separation", gap)
	centre.add_child(column)
	return [centre, column]


# ------------------------------------------------------------------- menu
func _build_menu() -> Control:
	var made := _centred_column(12)
	var column: VBoxContainer = made[1]
	column.add_child(_label("HERO SHOOTER", 54))
	column.add_child(_label("prototype", 18, Color(0.67, 0.69, 0.73)))
	column.add_child(_label("", 8))
	var name_row := HBoxContainer.new()
	name_row.alignment = BoxContainer.ALIGNMENT_CENTER
	name_row.add_child(_label("Your name  ", 20))
	name_edit = LineEdit.new()
	name_edit.text = "Player"
	name_edit.max_length = 16
	name_edit.custom_minimum_size = Vector2(220, 40)
	name_edit.add_theme_font_size_override("font_size", 20)
	name_row.add_child(name_edit)
	column.add_child(name_row)
	column.add_child(_label("", 8))
	var build_row := HBoxContainer.new()
	build_row.alignment = BoxContainer.ALIGNMENT_CENTER
	build_row.add_child(_label("Game  ", 20))
	build_pick = OptionButton.new()
	build_pick.custom_minimum_size = Vector2(300, 40)
	build_pick.add_theme_font_size_override("font_size", 20)
	for entry in _find_builds():
		build_pick.add_item(entry[1])
		build_pick.set_item_metadata(build_pick.item_count - 1, entry[0])
	build_row.add_child(build_pick)
	column.add_child(build_row)
	tune_box = CheckBox.new()
	tune_box.text = "Tuning mode: change the game's numbers while you play (not recorded)"
	tune_box.add_theme_font_size_override("font_size", 16)
	tune_box.size_flags_horizontal = Control.SIZE_SHRINK_CENTER
	column.add_child(tune_box)
	column.add_child(_label("", 4))
	var alone := _button("Play alone")
	alone.pressed.connect(func(): play_alone.emit())
	column.add_child(alone)
	var host := _button("Host a game others can join")
	host.pressed.connect(func(): host_game.emit())
	column.add_child(host)
	column.add_child(_label("", 4))
	column.add_child(_label("or join someone else's game", 16, Color(0.67, 0.69, 0.73)))
	var join_row := HBoxContainer.new()
	join_row.alignment = BoxContainer.ALIGNMENT_CENTER
	address_edit = LineEdit.new()
	address_edit.text = "127.0.0.1:47600"
	address_edit.placeholder_text = "address:port"
	address_edit.custom_minimum_size = Vector2(250, 44)
	address_edit.add_theme_font_size_override("font_size", 20)
	address_edit.text_submitted.connect(func(_t): join_game.emit(address_edit.text.strip_edges()))
	join_row.add_child(address_edit)
	var join := _button("Join", 100.0)
	join.pressed.connect(func(): join_game.emit(address_edit.text.strip_edges()))
	join_row.add_child(join)
	column.add_child(join_row)
	column.add_child(_label("", 6))
	menu_status = _label("", 18, Color(0.98, 0.8, 0.38))
	menu_status.custom_minimum_size = Vector2(900, 56)
	menu_status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	column.add_child(menu_status)
	return made[0]


func _find_builds() -> Array:
	## Every build file in the project's config/builds folder, as [file, name].
	## The default build comes first. Drop a new build file in and it shows up here.
	var folder := ProjectSettings.globalize_path("res://").trim_suffix("/").get_base_dir().get_base_dir().path_join("config").path_join("builds")
	var found := []
	var dir := DirAccess.open(folder)
	if dir == null:
		return found
	var files := Array(dir.get_files())
	files.sort()
	for file in files:
		if not str(file).ends_with(".yaml"):
			continue
		var title := str(file).get_basename()
		var text := FileAccess.get_file_as_string(folder.path_join(file))
		for line in text.split("\n"):
			if line.begins_with("name:"):
				title = line.substr(5).split("#")[0].strip_edges()
				break
		if str(file) == "default.yaml":
			found.push_front([file, title])
		else:
			found.append([file, title])
	return found


func build_file() -> String:
	## The build chosen on the menu ("" when there are none to choose from).
	if build_pick == null or build_pick.item_count == 0 or build_pick.selected < 0:
		return ""
	return str(build_pick.get_item_metadata(build_pick.selected))


func show_menu(message: String) -> void:
	visible = true
	menu_page.visible = true
	lobby_page.visible = false
	menu_status.text = message


func show_status(message: String) -> void:
	menu_status.text = message


# ------------------------------------------------------------------ lobby
func _build_lobby() -> Control:
	var made := _centred_column(14)
	var column: VBoxContainer = made[1]
	lobby_title = _label("Lobby", 34)
	column.add_child(lobby_title)
	lobby_hint = _label("Pick a hero. Heroes nobody picks are played by bots.", 17, Color(0.67, 0.69, 0.73))
	column.add_child(lobby_hint)
	teams_row = HBoxContainer.new()
	teams_row.alignment = BoxContainer.ALIGNMENT_CENTER
	teams_row.add_theme_constant_override("separation", 40)
	column.add_child(teams_row)
	lobby_status = _label("", 20, Color(0.98, 0.8, 0.38))
	lobby_status.custom_minimum_size = Vector2(900, 30)
	column.add_child(lobby_status)
	var row := HBoxContainer.new()
	row.alignment = BoxContainer.ALIGNMENT_CENTER
	row.add_theme_constant_override("separation", 16)
	ready_button = _button("Ready", 220.0)
	ready_button.pressed.connect(func():
		var mine: Dictionary = last_lobby.get("you", {})
		ready_changed.emit(not bool(mine.get("ready", false))))
	row.add_child(ready_button)
	watch_button = _button("Just watch", 200.0)
	watch_button.pressed.connect(func():
		if str(last_lobby.get("phase", "lobby")) == "match":
			watch.emit()
		else:
			unclaim.emit())
	row.add_child(watch_button)
	var out := _button("Leave", 140.0)
	out.pressed.connect(func(): leave.emit())
	row.add_child(out)
	column.add_child(row)
	return made[0]


## Show the lobby as the server describes it.
func show_lobby(lobby: Dictionary, title: String, address_note := "") -> void:
	last_lobby = lobby
	visible = true
	menu_page.visible = false
	lobby_page.visible = true
	lobby_title.text = title
	var you: Dictionary = lobby.get("you", {})
	var in_match := str(lobby.get("phase", "lobby")) == "match"
	# one column of hero buttons per team, rebuilt from what the server sent
	for child in teams_row.get_children():
		teams_row.remove_child(child)
		child.queue_free()
	team_boxes.clear()
	for slot in lobby.get("slots", []):
		var team := str(slot["team"])
		if not team_boxes.has(team):
			var box := VBoxContainer.new()
			box.add_theme_constant_override("separation", 6)
			box.add_child(_label(team.to_upper(), 24, HeroView.team_color(team)))
			teams_row.add_child(box)
			team_boxes[team] = box
		var who := "bot"
		var mine: bool = slot.get("by") != null and int(slot["by"]) == int(you.get("id", -1))
		if mine:
			who = "YOU" + ("  (ready)" if bool(slot["ready"]) else "")
		elif slot.get("player") != null:
			who = str(slot["player"]) + ("  (ready)" if bool(slot["ready"]) else "")
		var b := _button("%s   ·   %s   ·   %s" % [str(slot["name"]), str(slot["role"]), who], 430.0)
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.add_theme_font_size_override("font_size", 18)
		if mine:
			b.add_theme_color_override("font_color", Color(0.98, 0.8, 0.38))
			b.pressed.connect(func(): unclaim.emit())
		elif slot.get("player") != null:
			b.disabled = true
		else:
			var hero_id := str(slot["hero"])
			b.pressed.connect(func(): claim.emit(hero_id))
		(team_boxes[team] as VBoxContainer).add_child(b)
	var watching: Array = lobby.get("watching", [])
	var extra := ""
	if not watching.is_empty():
		extra = "     Watching: " + ", ".join(PackedStringArray(watching))
	lobby_status.text = str(lobby.get("waiting", "")) + extra
	var has_hero: bool = you.get("claim") != null
	ready_button.visible = not in_match
	ready_button.disabled = not has_hero
	ready_button.text = "Not ready" if bool(you.get("ready", false)) else "Ready"
	watch_button.text = "Watch this round" if in_match else "Just watch"
	lobby_hint.text = ("A round is under way. Pick a hero to take over from its bot." if in_match
			else "Pick a hero. Heroes nobody picks are played by bots.")
	if address_note != "":
		lobby_hint.text += "\n" + address_note
