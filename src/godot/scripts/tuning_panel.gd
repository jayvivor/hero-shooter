extends PanelContainer
## The tuning panel: a slider for every number in the pack's files.
##
## Only shown in tuning mode (`python -m heroshooter godot --tune`, or the
## "Tuning mode" box on the front menu). F1 opens and closes it. Like the rest
## of the view it decides nothing: the server says which numbers there are
## (`tunables`), each slider only asks for a change, and the server loads the
## pack again and tells every view what happened.
##
## Sliders never change the pack's own files. "Export" asks the server to
## write the changed files to a folder, laid out like the packs folder.

signal tune(id: String, value: float)
signal reset(id: String)               ## "" asks for every number to go back
signal export_asked
signal pause_asked(on: bool)
signal restart_asked
signal close_asked

const GOLD := Color8(250, 204, 96)
const DIM := Color8(170, 175, 185)
const BAD := Color8(240, 96, 84)
const PLAIN := Color(0.94, 0.94, 0.94)
const MOST_ROWS := 150                 # more than this match a search: the rest are counted, not drawn

var groups: Array = []                 # as the server sent them: [{name, rows: [{id, label, value, was, min, max, step}]}]
var paused := false

var group_pick: OptionButton
var filter_edit: LineEdit
var scroll: ScrollContainer
var rows_box: VBoxContainer
var status: Label
var changed_label: Label
var pause_button: Button
var _filling := false                  # true while the rows are being made: a value set then is not a request


func _ready() -> void:
	anchor_left = 1.0
	anchor_right = 1.0
	anchor_top = 0.0
	anchor_bottom = 1.0
	offset_left = -660.0
	offset_right = -12.0
	offset_top = 12.0
	offset_bottom = -12.0
	var style := StyleBoxFlat.new()
	style.bg_color = Color(0.06, 0.07, 0.09, 0.96)
	style.set_corner_radius_all(8)
	style.set_content_margin_all(14)
	add_theme_stylebox_override("panel", style)

	var column := VBoxContainer.new()
	column.add_theme_constant_override("separation", 8)
	add_child(column)

	var head := HBoxContainer.new()
	var title := _label("Tuning", 22, PLAIN)
	title.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(title)
	changed_label = _label("", 15, GOLD)
	head.add_child(changed_label)
	var close := _button("Close  (F1)")
	close.pressed.connect(func(): close_asked.emit())
	head.add_child(close)
	column.add_child(head)

	var pick_row := HBoxContainer.new()
	pick_row.add_theme_constant_override("separation", 8)
	group_pick = OptionButton.new()
	group_pick.custom_minimum_size = Vector2(270, 34)
	group_pick.add_theme_font_size_override("font_size", 16)
	group_pick.item_selected.connect(func(_i): _fill())
	pick_row.add_child(group_pick)
	filter_edit = LineEdit.new()
	filter_edit.placeholder_text = "search every file, e.g. cooldown"
	filter_edit.clear_button_enabled = true
	filter_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	filter_edit.add_theme_font_size_override("font_size", 16)
	filter_edit.text_changed.connect(func(_t): _fill())
	pick_row.add_child(filter_edit)
	column.add_child(pick_row)

	scroll = ScrollContainer.new()
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	rows_box = VBoxContainer.new()
	rows_box.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	rows_box.add_theme_constant_override("separation", 4)
	scroll.add_child(rows_box)
	column.add_child(scroll)

	status = _label("Move a slider, or save a pack file: the match takes the change as it runs.", 15, DIM)
	status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	status.custom_minimum_size = Vector2(0, 44)
	column.add_child(status)

	var foot := HBoxContainer.new()
	foot.add_theme_constant_override("separation", 8)
	pause_button = _button("Pause")
	pause_button.pressed.connect(func(): pause_asked.emit(not paused))
	foot.add_child(pause_button)
	var again := _button("Restart round")
	again.pressed.connect(func(): restart_asked.emit())
	foot.add_child(again)
	var gap := Control.new()
	gap.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	foot.add_child(gap)
	var back := _button("Reset all")
	back.pressed.connect(func(): reset.emit(""))
	foot.add_child(back)
	var out := _button("Export")
	out.tooltip_text = "Write the changed files to a folder beside the builds folder"
	out.pressed.connect(func(): export_asked.emit())
	foot.add_child(out)
	column.add_child(foot)


# --------------------------------------------------------- from the server
func set_groups(new_groups: Array, changed: int, is_paused: bool) -> void:
	## The server's list of numbers: sent when the round begins, and again
	## whenever a file was saved or a number was reset.
	var at := group_pick.selected if group_pick.item_count > 0 else 0
	var where := scroll.scroll_vertical
	groups = new_groups
	group_pick.clear()
	for g in groups:
		group_pick.add_item("%s  (%d)" % [str(g["name"]), (g["rows"] as Array).size()])
	if group_pick.item_count > 0:
		group_pick.select(clampi(at, 0, group_pick.item_count - 1))
	set_changed(changed)
	set_paused(is_paused)
	_fill()
	scroll.set_deferred("scroll_vertical", where)


func poke(id: String, value: float) -> void:
	## Change a number as if its slider had been moved (a testing aid).
	for g: Dictionary in groups:
		for row: Dictionary in g["rows"]:
			if str(row["id"]) == id:
				row["value"] = value
				_fill()
				tune.emit(id, value)
				return


func set_status(text: String, bad: bool) -> void:
	status.text = text
	status.add_theme_color_override("font_color", BAD if bad else GOLD)


func set_changed(count: int) -> void:
	changed_label.text = ("%d changed   " % count) if count > 0 else ""


func set_paused(on: bool) -> void:
	paused = on
	pause_button.text = "Resume" if on else "Pause"


# ----------------------------------------------------------------- rows
func _fill() -> void:
	_filling = true
	for child in rows_box.get_children():
		rows_box.remove_child(child)
		child.queue_free()
	var wanted := filter_edit.text.strip_edges().to_lower()
	var shown := 0
	var left_out := 0
	for gi in groups.size():
		var g: Dictionary = groups[gi]
		if wanted == "" and gi != group_pick.selected:
			continue
		var named := false
		for row: Dictionary in g["rows"]:
			if wanted != "" and not str(row["label"]).to_lower().contains(wanted):
				continue
			if shown >= MOST_ROWS:
				left_out += 1
				continue
			if wanted != "" and not named:             # a search looks in every file: say which this is
				rows_box.add_child(_label(str(g["name"]), 15, DIM))
				named = true
			rows_box.add_child(_row(row))
			shown += 1
	if shown == 0:
		rows_box.add_child(_label("Nothing here matches." if wanted != "" else "No numbers in this file.", 15, DIM))
	if left_out > 0:
		rows_box.add_child(_label("...and %d more: narrow the search." % left_out, 15, DIM))
	_filling = false


func _row(row: Dictionary) -> Control:
	var line := HBoxContainer.new()
	line.add_theme_constant_override("separation", 8)
	var name_label := _label(str(row["label"]), 15, PLAIN)
	name_label.custom_minimum_size = Vector2(240, 0)
	name_label.clip_text = true
	name_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	name_label.tooltip_text = "%s\nin the file: %s" % [str(row["label"]), _shown(float(row["was"]))]
	name_label.mouse_filter = Control.MOUSE_FILTER_STOP
	line.add_child(name_label)

	var slider := HSlider.new()
	slider.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	slider.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	slider.custom_minimum_size = Vector2(160, 20)
	slider.add_theme_stylebox_override("slider", _track(Color(0.3, 0.32, 0.37)))       # the whole track, so its ends can be seen
	slider.add_theme_stylebox_override("grabber_area", _track(Color(0.55, 0.6, 0.7)))
	slider.add_theme_stylebox_override("grabber_area_highlight", _track(Color(0.7, 0.76, 0.86)))
	line.add_child(slider)
	var box := SpinBox.new()
	box.custom_minimum_size = Vector2(100, 0)
	box.size_flags_horizontal = Control.SIZE_SHRINK_END
	box.min_value = float(row["min"])
	box.max_value = float(row["max"])
	box.step = float(row["step"])
	box.allow_greater = true                           # a typed value may go past the slider's ends
	box.allow_lesser = true
	box.value = float(row["value"])
	box.share(slider)
	line.add_child(box)
	var back := Button.new()
	back.text = "reset"
	back.add_theme_font_size_override("font_size", 13)
	back.tooltip_text = "Back to what the file says: %s" % _shown(float(row["was"]))
	line.add_child(back)

	var mark := func():
		var moved := not is_equal_approx(float(row["value"]), float(row["was"]))
		name_label.add_theme_color_override("font_color", GOLD if moved else PLAIN)
		back.disabled = not moved
	mark.call()
	box.value_changed.connect(func(v: float):
		if _filling:
			return
		row["value"] = v
		mark.call()
		tune.emit(str(row["id"]), v))
	back.pressed.connect(func():
		box.value = float(row["was"]))
	return line


static func _track(color: Color) -> StyleBoxFlat:
	var box := StyleBoxFlat.new()
	box.bg_color = color
	box.set_corner_radius_all(2)
	box.content_margin_top = 2.0
	box.content_margin_bottom = 2.0
	return box


static func _shown(v: float) -> String:
	return str(int(v)) if is_equal_approx(v, roundf(v)) else str(snappedf(v, 0.0001))


func _label(text: String, size: int, color: Color) -> Label:
	var l := Label.new()
	l.text = text
	l.add_theme_font_size_override("font_size", size)
	l.add_theme_color_override("font_color", color)
	return l


func _button(text: String) -> Button:
	var b := Button.new()
	b.text = text
	b.add_theme_font_size_override("font_size", 15)
	b.custom_minimum_size = Vector2(0, 32)
	return b
