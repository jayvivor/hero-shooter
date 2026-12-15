extends Control
## The heads-up display: score, health, abilities, crosshair, kill feed and
## scoreboard. It draws what the server reports and nothing else.

const HeroView := preload("res://scripts/hero_view.gd")

const WHITE := Color8(240, 240, 240)
const DIM := Color8(170, 175, 185)
const DARK := Color8(18, 20, 26)
const GOOD := Color8(96, 214, 124)
const BAD := Color8(240, 96, 84)
const GOLD := Color8(250, 204, 96)
const HELP_PLAY := "WASD move   mouse aim   LMB RMB F SHIFT E C Q abilities   R reload   SPACE jump   CTRL down   V camera   N sound   M mouse   TAB scores   ESC quit"
const HELP_WATCH := "V camera   LEFT RIGHT switch hero   N sound   TAB scores   ESC quit"

var hello: Dictionary = {}
var state: Dictionary = {}
var board: Array = []
var feed: Array = []            # [{t, text, color}]
var clock := 0.0
var mode := "first_person"
var following := ""             # name of the hero being followed when watching
var hit_flash := 0.0
var hit_crit := false
var show_scores := false
var banner := ""                # a message over everything: "Connecting...", errors
var banner_sub := ""
var fps_text := ""
var replay = null               # the `replay` block from hello, when a saved match is playing
var replay_speed := 1.0
var replay_paused := false
var note := ""                  # a big line about the objective, shown for a few seconds
var note_color := WHITE
var note_until := 0.0
var loadout_shown := false      # the Prepare menu (P): which option each slot uses
var loadout_row := 0
var font: Font


func _ready() -> void:
	font = ThemeDB.fallback_font
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_IGNORE


func _process(delta: float) -> void:
	clock += delta
	hit_flash = maxf(0.0, hit_flash - delta)
	queue_redraw()


# ------------------------------------------------------------- small tools
func _text(s: String, px: int, color: Color, x: float, y: float, anchor := "topleft") -> Rect2:
	var size := font.get_string_size(s, HORIZONTAL_ALIGNMENT_LEFT, -1, px)
	var pos := Vector2(x, y)
	match anchor:
		"center":
			pos -= size / 2.0
		"topright":
			pos.x -= size.x
		"midright":
			pos -= Vector2(size.x, size.y / 2.0)
		"midleft":
			pos.y -= size.y / 2.0
		"midtop":
			pos.x -= size.x / 2.0
	var base := pos + Vector2(0, font.get_ascent(px))
	draw_string_outline(font, base, s, HORIZONTAL_ALIGNMENT_LEFT, -1, px, 4, Color(0, 0, 0, 0.75))
	draw_string(font, base, s, HORIZONTAL_ALIGNMENT_LEFT, -1, px, color)
	return Rect2(pos, size)


func _panel(r: Rect2, alpha := 0.6) -> void:
	draw_rect(r, Color(0.07, 0.08, 0.1, alpha))


func _bar(x: float, y: float, w: float, h: float, frac: float, color: Color) -> void:
	draw_rect(Rect2(x, y, w, h), Color(0.07, 0.08, 0.1, 0.8))
	draw_rect(Rect2(x, y, w * clampf(frac, 0.0, 1.0), h), color)


func _team_color(t) -> Color:
	return HeroView.team_color(str(t)) if t != null else DIM


func add_feed(text: String, color: Color) -> void:
	feed.append({"t": clock, "text": text, "color": color})
	if feed.size() > 8:
		feed = feed.slice(feed.size() - 8)


func announce(text: String, color: Color) -> void:
	note = text
	note_color = color
	note_until = clock + 3.5


# ------------------------------------------------------------------ drawing
func _draw() -> void:
	var w := get_viewport_rect().size.x
	var h := get_viewport_rect().size.y
	if not state.is_empty():
		_draw_score(w)
		_draw_feed(w)
		if state.get("objective") != null and str(state["match"]["phase"]) == "playing":
			_draw_objective(state["objective"], w)
			if note != "" and clock < note_until:
				_text(note, 30, note_color, w / 2.0, 150, "midtop")
		var you = state.get("you")
		var phase := str(state["match"]["phase"])
		if you != null:
			if bool(you.get("blind", false)) and bool(you["alive"]):
				draw_rect(Rect2(0, 0, w, h), Color(0.02, 0.02, 0.03, 0.97))      # blinded: the hero sees only itself
				_text("BLINDED", 30, DIM, w / 2.0, h * 0.3, "midtop")
			if bool(you["alive"]):
				_draw_form(you, w, h)
				_draw_vitals(you, w, h)
				_draw_abilities(you, w, h)
				if mode != "top_down":
					_draw_crosshair(w, h)
			elif phase == "playing":
				var by := str(you.get("killer", "someone")) if you.get("killer") != null else "someone"
				var wait := float(you.get("respawn", 0.0))
				_big("DEFEATED", ("by %s   respawn in %d" % [by, int(ceil(wait))]) if wait >= 0.0
						else ("by %s   no more respawns" % by), BAD, w, h)
			_text(HELP_PLAY, 15, DIM, w / 2.0, h - 92, "midtop")
			if you.get("loadout") != null:
				if loadout_shown:
					_draw_loadout(you["loadout"], w, h)
				else:
					_text("P  prepare", 15, GOLD if bool(you["loadout"]["open"]) else DIM, w - 16, h - 112, "topright")
		else:
			_text(HELP_WATCH, 15, DIM, w / 2.0, h - 30, "midtop")
			if replay != null:
				_draw_replay_bar(w, h)
			if following != "":
				_text("following " + following, 22, WHITE, w / 2.0, h - 64 if state.get("objective") != null else 72.0, "midtop")
		if phase == "warmup":
			_big(str(maxi(1, int(ceil(float(state["match"]["countdown"]))))), "get ready", WHITE, w, h)
		elif phase == "over":
			var winner = state["match"].get("winner")
			_draw_board(("%s WINS" % str(winner).to_upper()) if winner != null else "DRAW", "ENTER play again     ESC quit", w, h)
		elif show_scores:
			_draw_board("Scores", "", w, h)
	if fps_text != "":
		_text(fps_text, 14, DIM, 12, 10)
	if banner != "":
		_panel(Rect2(0, h * 0.36, w, 120), 0.8)
		_text(banner, 34, WHITE, w / 2.0, h * 0.36 + 28, "midtop")
		if banner_sub != "":
			_text(banner_sub, 18, DIM, w / 2.0, h * 0.36 + 78, "midtop")


func _draw_replay_bar(w: float, h: float) -> void:
	var total := float(replay.get("seconds", 0.0))
	var now := minf(float(state.get("time", 0.0)), total)
	var info: Dictionary = state.get("replay", {})
	var bw := 520.0
	var x := (w - bw) / 2.0
	var y := h - 84.0
	_panel(Rect2(x - 12, y - 30, bw + 24, 52), 0.7)
	var label := "REPLAY   %d:%02d / %d:%02d   " % [int(now) / 60, int(now) % 60, int(total) / 60, int(total) % 60]
	if bool(info.get("ended", false)):
		label += "ended  (ENTER to watch again)"
	elif replay_paused:
		label += "paused"
	else:
		label += ("%dx" % int(replay_speed)) if replay_speed >= 1.0 else ("%.2fx" % replay_speed)
	_text(label, 18, GOLD, w / 2.0, y - 24, "midtop")
	_bar(x, y + 2, bw, 6, now / maxf(total, 0.1), GOLD)
	_text("SPACE pause    [ ] speed    , . back / forward 10 s", 14, DIM, w / 2.0, y + 26, "midtop")
	if bool(info.get("drifted", false)):
		_text("This replay no longer matches the game files: what you see may not be what happened.", 16, BAD,
				w / 2.0, y - 58, "midtop")


func _big(title: String, sub: String, color: Color, w: float, h: float) -> void:
	_text(title, 84, color, w / 2.0, h * 0.22, "midtop")
	if sub != "":
		_text(sub, 28, WHITE, w / 2.0, h * 0.22 + 104, "midtop")


func _draw_score(w: float) -> void:
	var m: Dictionary = state["match"]
	var limit = hello.get("round_time")
	var t := float(m["time"])
	if limit != null:
		t = maxf(0.0, float(limit) - t)
	var mid := w / 2.0
	_panel(Rect2(mid - 170, 6, 340, 44))
	_text("%d:%02d" % [int(t) / 60, int(t) % 60], 28, WHITE, mid, 28, "center")
	var teams: Array = hello.get("teams", [])
	var scores: Dictionary = m["scores"]
	var game := str(hello.get("mode", ""))
	var unit := "%" if game == "king_of_the_hill" else ""
	if teams.size() >= 2:
		_text("%s  %d%s" % [str(teams[0]).to_upper(), int(scores[teams[0]]), unit], 28, _team_color(teams[0]), mid - 55, 28, "midright")
		_text("%d%s  %s" % [int(scores[teams[1]]), unit, str(teams[1]).to_upper()], 28, _team_color(teams[1]), mid + 55, 28, "midleft")
	var goal = hello.get("score_to_win")
	if game == "king_of_the_hill":
		_text("fill your meter, then clear the hill", 14, DIM, mid, 54, "midtop")
	elif game == "capture_the_flag" and goal != null:
		_text("first to %d captures" % int(goal), 14, DIM, mid, 54, "midtop")
	elif goal != null:
		_text("first to %d" % int(goal), 14, DIM, mid, 54, "midtop")


func _draw_objective(o: Dictionary, w: float) -> void:
	## The game mode's own line under the score: where the flag is, or who holds the hill.
	var mid := w / 2.0
	var y := 78.0
	if o.has("flag"):
		var f: Dictionary = o["flag"]
		var text := "The flag is in the middle"
		var color := GOLD
		match str(f["state"]):
			"carried":
				text = "%s has the flag" % str(f.get("who", "someone"))
				color = _team_color(f.get("team"))
			"dropped":
				text = "The flag is on the ground   (back to the middle in %d)" % int(ceil(float(f["timer"])))
			"away":
				text = "The flag returns in %d" % int(ceil(float(f["timer"])))
				color = DIM
		_text(text, 20, color, mid, y, "midtop")
		for z in o.get("zones", []):
			if float(z.get("fill", 0.0)) > 0.0:
				_text("CAPTURING", 16, _team_color(z.get("team")), mid, y + 30, "midtop")
				_bar(mid - 110, y + 54, 220, 8, float(z["fill"]), _team_color(z.get("team")))
	elif o.has("hill"):
		var hill: Dictionary = o["hill"]
		var teams: Array = hello.get("teams", [])
		var meter: Dictionary = hill["meter"]
		if teams.size() >= 2:
			var left := float(meter[teams[0]]) / 100.0          # the left meter fills toward the middle
			draw_rect(Rect2(mid - 232, y, 220, 12), Color(0.07, 0.08, 0.1, 0.8))
			draw_rect(Rect2(mid - 12 - 220 * left, y, 220 * left, 12), _team_color(teams[0]))
			_bar(mid + 12, y, 220, 12, float(meter[teams[1]]) / 100.0, _team_color(teams[1]))
		var owner = hill.get("owner")
		var text := "Nobody holds the hill"
		var color := DIM
		if owner != null:
			text = "%s holds the hill" % str(owner).to_upper()
			color = _team_color(owner)
			if float(meter[owner]) >= 100.0:
				text = "%s wins when the hill is clear of enemies" % str(owner).to_upper()
		_text(text, 20, color, mid, y + 20, "midtop")
		var claimer = hill.get("claimer")
		var line := y + 50
		if claimer != null:
			_text("%s is taking the hill" % str(claimer).to_upper(), 16, _team_color(claimer), mid, line, "midtop")
			for z in o.get("zones", []):
				_bar(mid - 110, line + 22, 220, 8, float(z.get("fill", 0.0)), _team_color(claimer))
			line += 38
		match str(hill.get("stage", "normal")):
			"soft":
				_text("OVERTIME   respawns take %d s longer" % int(float(hill.get("penalty", 0.0))), 16, GOLD, mid, line, "midtop")
			"firm":
				_text("SUDDEN DEATH   no respawns", 16, BAD, mid, line, "midtop")


func _draw_feed(w: float) -> void:
	var y := 12.0
	for line in feed:
		if clock - float(line["t"]) > 7.0:
			continue
		var r := _text(line["text"], 18, line["color"], w - 14, y, "topright")
		y = r.end.y + 4


func _draw_vitals(you: Dictionary, w: float, h: float) -> void:
	var x := 16.0
	var y := h - 44.0
	var ammo = null
	for pool in you["pools"]:
		if pool[0] == "health":
			var frac := float(pool[1]) / maxf(float(pool[2]), 1.0)
			_bar(x, y, 280, 24, frac, GOOD if frac > 0.5 else GOLD if frac > 0.25 else BAD)
			_text("%d / %d" % [int(ceil(float(pool[1]))), int(pool[2])], 20, WHITE, x + 140, y + 12, "center")
		elif pool[0] == "ammo":
			ammo = pool
	y -= 6
	for pool in you["pools"]:                       # pools only this hero has get a small bar each
		if pool[0] in ["health", "ammo", "ult_charge"]:
			continue
		y -= 20
		_bar(x, y, 280, 16, float(pool[1]) / maxf(float(pool[2]), 1.0), Color8(84, 150, 210))
		_text("%s  %d / %d" % [str(pool[0]), int(pool[1]), int(pool[2])], 14, WHITE, x + 140, y + 8, "center")
	var statuses: Array = you.get("status", [])
	if not statuses.is_empty():
		y -= 26
		var parts: PackedStringArray = []
		for st in statuses:
			parts.append("%s %.1f" % [str(st[0]).to_upper(), float(st[1])])
		_text("   ".join(parts), 18, GOLD, x, y)
	if ammo != null:
		_text(str(int(ammo[1])), 44, WHITE, w - 80, h - 52, "midright")
		_text("/ %d" % int(ammo[2]), 22, DIM, w - 72, h - 46, "midleft")
	_text(str(you["name"]), 18, _team_color(you["team"]), x, h - 12, "midleft")


## What form the hero is in and for how long, and whether someone else is moving it.
func _draw_form(you: Dictionary, w: float, h: float) -> void:
	var lines: PackedStringArray = []
	var form = you.get("form")
	if form is Array:
		var label := str(form[0]).replace("_", " ").to_upper()
		lines.append(label if form[1] == null else "%s  %.1f" % [label, float(form[1])])
	if bool(you.get("driven", false)):
		lines.append("SOMEONE ELSE IS MOVING YOU")
	elif you.get("view") != null:
		lines.append("YOU ARE MOVING ANOTHER HERO")
	for i in lines.size():
		_text(lines[i], 20, GOLD, w / 2.0, h - 142 - 26 * (lines.size() - 1 - i), "midtop")


## The Prepare menu: one row per slot that has options. UP and DOWN choose a
## row; LEFT and RIGHT change what it uses. The server says whether it may
## change right now (`open`), by the hero file's `loadout` rule.
func _draw_loadout(loadout: Dictionary, w: float, h: float) -> void:
	var rows: Array = loadout["slots"]
	if rows.is_empty():
		return
	var open := bool(loadout["open"])
	var pw := 520.0
	var ph := 74.0 + rows.size() * 30.0
	var x := (w - pw) / 2.0
	var y := h * 0.5 - ph / 2.0
	_panel(Rect2(x, y, pw, ph), 0.86)
	_text("PREPARE", 22, WHITE, x + 16, y + 10)
	_text("UP DOWN slot   LEFT RIGHT change   P close", 14, DIM, x + pw - 16, y + 16, "topright")
	var chosen := posmod(loadout_row, rows.size())
	for i in rows.size():
		var row: Dictionary = rows[i]
		var name := str(row.get("picked", ""))
		for option in row["options"]:
			if str(option[0]) == str(row.get("picked")):
				name = str(option[1])
		var ry := y + 46.0 + i * 30.0
		if i == chosen:
			draw_rect(Rect2(x + 8, ry - 3, pw - 16, 28), Color(1, 1, 1, 0.1))
		_text(str(row["key"]), 16, GOLD, x + 18, ry)
		_text(("<  %s  >" % name) if i == chosen else name, 18, WHITE if open else DIM, x + pw / 2.0 + 30, ry, "midtop")
		_text("%d of %d" % [_index_of(row) + 1, (row["options"] as Array).size()], 14, DIM, x + pw - 18, ry + 2, "topright")
	if not open:
		_text("cannot be changed right now", 15, BAD, x + pw / 2.0, y + ph - 24, "midtop")


func _index_of(row: Dictionary) -> int:
	var options: Array = row["options"]
	for i in options.size():
		if str(options[i][0]) == str(row.get("picked")):
			return i
	return 0


func _draw_abilities(you: Dictionary, w: float, h: float) -> void:
	var list: Array = you["abilities"]
	var bw := 124.0
	var bh := 56.0
	var gap := 8.0
	if list.size() * (bw + gap) > w - 40.0:            # many abilities: narrower boxes
		bw = maxf(84.0, (w - 40.0) / list.size() - gap)
	var most := 15 if bw >= 124.0 else maxi(6, int(bw / 9.0))
	var total := list.size() * bw + (list.size() - 1) * gap
	var x := (w - total) / 2.0
	var y := h - bh - 14
	for ab in list:
		var cd := float(ab["cd"])
		var ready := bool(ab["ready"])
		_panel(Rect2(x, y, bw, bh), 0.66)
		if ab.has("ult"):
			var frac := float(ab["ult"])
			draw_rect(Rect2(x, y + bh - 6, bw * minf(frac, 1.0), 6), GOLD if frac >= 1.0 else Color8(120, 100, 50))
		elif cd > 0 and float(ab["of"]) > 0.5:
			draw_rect(Rect2(x, y + bh - 6, bw * (1.0 - cd / float(ab["of"])), 6), Color8(70, 76, 92))
		draw_rect(Rect2(x, y, bw, bh), WHITE if ready else Color8(70, 74, 84), false, 2.0 if ready else 1.0)
		_text(str(ab["key"]), 14, GOLD if ready else DIM, x + 6, y + 4)
		if ab.has("drawn") and float(ab["drawn"]) > 0.0:   # a charged ability, as far as it has been drawn
			draw_rect(Rect2(x, y - 7, bw * minf(float(ab["drawn"]), 1.0), 5), GOLD)
		var label := str(ab["name"])
		if label.length() > most:
			label = label.substr(0, most - 1) + "."
		_text(label, 17, WHITE if ready else DIM, x + bw / 2.0, y + 32, "center")
		if cd > 0.5:
			_text(("%d" % int(round(cd))) if cd >= 1.0 else ("%.1f" % cd), 20, WHITE, x + bw - 8, y + 4, "topright")
		elif ab.has("ult") and not ready:
			_text("%d%%" % int(100.0 * float(ab["ult"])), 16, DIM, x + bw - 8, y + 4, "topright")
		x += bw + gap


func _draw_crosshair(w: float, h: float) -> void:
	var c := Vector2(w / 2.0, h / 2.0)
	for d in [Vector2(1, 0), Vector2(-1, 0), Vector2(0, 1), Vector2(0, -1)]:
		draw_line(c + d * 5, c + d * 13, DARK, 4.0)
		draw_line(c + d * 5, c + d * 13, WHITE, 2.0)
	draw_circle(c, 2.0, WHITE)
	if hit_flash > 0:
		var col := BAD if hit_crit else WHITE
		for d in [Vector2(1, 1), Vector2(-1, 1), Vector2(1, -1), Vector2(-1, -1)]:
			draw_line(c + d * 8, c + d * 16, col, 3.0)


func _draw_board(title: String, footer: String, w: float, h: float) -> void:
	var rows := board
	var bw := 620.0
	var bh := 96.0 + 26.0 * rows.size() + (30.0 if footer != "" else 0.0)
	var x := (w - bw) / 2.0
	var y := (h - bh) / 2.0 + 40.0
	_panel(Rect2(x, y, bw, bh), 0.86)
	_text(title, 28, WHITE, x + bw / 2.0, y + 26, "center")
	var cols := [["HERO", 20.0, "topleft"], ["ELIMS", 300.0, "topright"], ["DEATHS", 390.0, "topright"],
			["DAMAGE", 490.0, "topright"], ["HEALING", 600.0, "topright"]]
	var yy := y + 52.0
	for c in cols:
		_text(c[0], 14, DIM, x + c[1], yy, c[2])
	yy += 22.0
	for row in rows:
		var values := [str(row[0]), str(int(row[2])), str(int(row[3])), str(int(row[4])), str(int(row[5]))]
		for i in cols.size():
			_text(values[i], 20, _team_color(row[1]) if i == 0 else WHITE, x + cols[i][1], yy, cols[i][2])
		yy += 26.0
	if footer != "":
		_text(footer, 16, DIM, x + bw / 2.0, y + bh - 18, "center")
