extends Node3D
## The Godot view of the hero shooter prototype.
##
## This program holds no game rules. A separate Python program (the kernel)
## runs the game as a local server. This view connects to it, draws what it
## reports 60 times a second, plays the sounds it asks for, and sends back
## your keys and mouse.
##
## Started on its own it shows a menu: play alone or host (both start a
## kernel on this machine by running `serve.py` from the project folder, two levels above this
## project), or join a kernel running somewhere else by address.
##
## Coordinates: the kernel uses x east, y up, z north, left-handed. Godot is
## right-handed, so everything from the kernel is shown at (-x, y, z) and a
## kernel yaw becomes a rotation of -yaw around the up axis.

const ObjectiveView := preload("res://scripts/objective_view.gd")
const AreasView := preload("res://scripts/areas_view.gd")
const HeroView := preload("res://scripts/hero_view.gd")
const MapView := preload("res://scripts/map_view.gd")
const ThingsView := preload("res://scripts/things_view.gd")
const GameAudio := preload("res://scripts/audio.gd")
const Hud := preload("res://scripts/hud.gd")
const Lobby := preload("res://scripts/lobby.gd")
const TuningPanel := preload("res://scripts/tuning_panel.gd")

@export var port := 47600              ## the port to host on, and the default when joining
@export var python := ""               ## the Python program to start the server with ("" = try the usual names)
@export var mouse_sensitivity := 0.0022
@export var volume := 0.8

const CAMERAS := ["first_person", "third_person", "top_down"]
# The keys of the buttons beyond the first seven. (V changes the camera, so melee is F.)
const MORE_KEYS := {KEY_F: "melee", KEY_C: "ability_3", KEY_X: "ability_4", KEY_Z: "ability_5", KEY_G: "ability_6",
		KEY_T: "ability_7", KEY_B: "ability_8", KEY_Y: "interact"}
const FOV := 60.0                      # vertical; about 90 degrees across on a wide screen

enum Net { IDLE, CONNECTING, WAITING_FOR_SERVER, CONNECTED, FAILED }

var peer: StreamPeerTCP
var net := Net.IDLE
var buffer := PackedByteArray()
var host_address := "127.0.0.1"        # where the kernel is
var explicit_port := false             # true when a launcher told us which port to use
var join_address := ""                 # `--join host:port`: go straight to someone else's game
var may_start_server := false          # true after "Play alone" or "Host": we run the kernel ourselves
var open_to_others := false            # true after "Host": the kernel accepts other machines
var player_name := ""
var welcome: Dictionary = {}
var players: Dictionary = {}           # hero entity id (as text) -> the name of the person playing it
var menu: Lobby
var auto_claim := ""                   # testing aids: pick this hero and ready up without a click
var auto_ready := false
var auto_start := ""                   # "alone" or "host": press that menu button at start-up
var server_pid := -1
var python_candidates: Array = []
var candidate := 0
var wait_clock := 0.0
var retry_clock := 0.0

var hello: Dictionary = {}
var state: Dictionary = {}
var tick_time := 1.0 / 60.0
var pack_root := ""
var my_id := -1                        # the hero this view controls, or -1 when watching

var map_view: MapView
var things: ThingsView
var objectives: Node3D                 # zones and the flag, when the game mode has them
var areas: Node3D                      # health packs and safe areas, when the map has them
var audio: GameAudio
var hud: Hud
var camera: Camera3D
var heroes_root: Node3D
var hero_views := {}                   # id -> HeroView
var hero_states := {}                  # id -> latest state entry

var mode := "first_person"
var yaw := 0.0                         # the player's aim, in kernel terms (0 = north, turning east)
var pitch := 0.0
var follow := 0
var mouse_captured := false
var replay = null                      # set when the server is playing back a saved match
var replay_speed := 1.0
var replay_paused := false
var got_first_state := false
var build_file := ""                   # which build to start (a file in config/builds/); "" means the menu's choice
var tuning: TuningPanel                # the sliders, in tuning mode (F1)
var tune_mode := false                 # `--tune`: a game this view starts is a tuning game
var open_tuning := false               # a testing aid: show the panel as soon as there are sliders
var tune_set := ""                     # a testing aid: "id=value", a slider to move once the panel opens

# testing aids, set from the command line after `--`
var shot_path := ""
var shot_at := -1.0
var run_clock := 0.0
var start_muted := false
var lineup := false                    # `--lineup`: stand every hero in rows in front of the camera (a model check)
var frames := 0
var slow_frames := 0


func _ready() -> void:
	_read_args()
	camera = Camera3D.new()
	camera.fov = FOV
	camera.near = 0.08
	camera.far = 220.0
	add_child(camera)
	camera.make_current()
	var layer := CanvasLayer.new()
	add_child(layer)
	hud = Hud.new()
	layer.add_child(hud)
	tuning = TuningPanel.new()
	tuning.visible = false
	layer.add_child(tuning)
	tuning.tune.connect(func(id, value): _send({"type": "tune", "id": id, "value": value}))
	tuning.reset.connect(func(id): _send({"type": "tune_reset"} if id == "" else {"type": "tune_reset", "id": id}))
	tuning.export_asked.connect(func(): _send({"type": "tune_export"}))
	tuning.pause_asked.connect(func(on): _send({"type": "tune_pause", "value": on}))
	tuning.restart_asked.connect(func(): _send({"type": "tune_restart"}))
	tuning.close_asked.connect(func(): _show_tuning(false))
	menu = Lobby.new()
	layer.add_child(menu)
	menu.play_alone.connect(func(): _start_own_game(false))
	menu.host_game.connect(func(): _start_own_game(true))
	menu.join_game.connect(_join)
	menu.claim.connect(func(h): _send({"type": "claim", "hero": h}))
	menu.unclaim.connect(func(): _send({"type": "unclaim"}))
	menu.ready_changed.connect(func(v): _send({"type": "ready", "value": v}))
	menu.watch.connect(func(): _send({"type": "watch"}))
	menu.leave.connect(_leave)
	python_candidates = [python] if python != "" else ["python3", "python", "py",
			"/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
	if explicit_port:                              # a launcher started the kernel and told us where
		menu.visible = false
		hud.banner = "Connecting to the game server..."
		_connect()
	elif join_address != "":
		_join(join_address)
	elif auto_start != "":
		_start_own_game(auto_start == "host")


# ---------------------------------------------------------------- the menu
func _start_own_game(open: bool) -> void:
	## "Play alone" or "Host": run the kernel on this machine, then connect to it.
	may_start_server = true
	open_to_others = open
	host_address = "127.0.0.1"
	candidate = 0
	server_pid = -1
	menu.show_status("Starting the game...")
	if not _start_server():
		_fail("Could not start the game. In the project folder run:  python serve.py --lobby  and then Join 127.0.0.1:%d" % port)


func _join(address: String) -> void:
	var parts := address.split(":")
	host_address = parts[0] if parts[0] != "" else "127.0.0.1"
	if parts.size() > 1 and parts[1].is_valid_int():
		port = int(parts[1])
	may_start_server = false
	server_pid = -1
	menu.show_status("Connecting to %s:%d ..." % [host_address, port])
	_connect()


func _leave() -> void:
	if peer != null:
		peer.disconnect_from_host()
	if explicit_port or join_address != "":
		get_tree().quit()                          # started for one game: leaving it ends the program
	else:
		get_tree().reload_current_scene()          # back to a clean menu


func _local_addresses() -> String:
	## The addresses other machines on the same network might reach this one at.
	## A computer can have several (wifi, cable, virtual ones); home networks come first.
	var found: Array = []
	for a in IP.get_local_addresses():
		if a.count(".") == 3 and not a.begins_with("127.") and not a.begins_with("169.254."):
			if a.begins_with("192.168.") or a.begins_with("10."):
				found.push_front(a)
			else:
				found.append(a)
	if found.is_empty():
		return "this computer's address, port %d" % port
	var shown: PackedStringArray = []
	for a in found.slice(0, 3):
		shown.append("%s:%d" % [a, port])
	return "  or  ".join(shown)


func _read_args() -> void:
	var args := OS.get_cmdline_user_args()
	var i := 0
	while i < args.size():
		var a := args[i]
		var next := args[i + 1] if i + 1 < args.size() else ""
		match a:
			"--port":
				port = int(next)
				explicit_port = true
				i += 1
			"--join":
				join_address = next
				i += 1
			"--name":
				player_name = next
				i += 1
			"--claim":
				auto_claim = next
				i += 1
			"--ready":
				auto_ready = true
			"--play-alone":
				auto_start = "alone"
			"--host-game":
				auto_start = "host"
			"--use-port":
				port = int(next)
				i += 1
			"--build":
				build_file = next
				i += 1
			"--camera":
				mode = next
				i += 1
			"--follow":
				follow = int(next)
				i += 1
			"--shot":
				shot_path = next
				i += 1
			"--shot-at":
				shot_at = float(next)
				i += 1
			"--mute":
				start_muted = true
			"--lineup":
				lineup = true
			"--tune":
				tune_mode = true
			"--tune-panel":
				open_tuning = true
			"--tune-set":
				tune_set = next
				i += 1
		i += 1


# ------------------------------------------------------------ the connection
func _connect() -> void:
	peer = StreamPeerTCP.new()
	buffer = PackedByteArray()
	if peer.connect_to_host(host_address, port) != OK:
		_fail("%s is not an address this computer can find." % host_address)
		return
	wait_clock = 0.0 if net != Net.WAITING_FOR_SERVER else wait_clock
	net = Net.CONNECTING


func _start_server() -> bool:
	## Start the Python kernel ourselves. Returns false when there is nothing left to try.
	var project := ProjectSettings.globalize_path("res://").trim_suffix("/")
	var root := project.get_base_dir().get_base_dir()    # the project folder: src/godot is two levels in
	var script := root.path_join("serve.py")
	if not FileAccess.file_exists(script):
		return false
	while candidate < python_candidates.size():
		var exe: String = python_candidates[candidate]
		candidate += 1
		var args := [script, "--port", str(port), "--exit-when-view-leaves", "--lobby"]
		var build := build_file if build_file != "" else menu.build_file()
		if build != "":
			args.append_array(["--build", root.path_join("config").path_join("builds").path_join(build)])
		if open_to_others:
			args.append("--open")                  # accept views from other machines
		if tune_mode or menu.tuning():
			args.append("--tune")                  # a match that follows the pack files and the sliders
		var pid := OS.create_process(exe, args)
		if pid > 0:
			server_pid = pid
			wait_clock = 0.0
			retry_clock = 0.0
			net = Net.WAITING_FOR_SERVER
			menu.show_status("Starting the game (using %s)..." % exe)
			return true
	return false


func _fail(message: String) -> void:
	net = Net.FAILED
	if explicit_port:
		hud.banner = "Could not reach the game server"
		hud.banner_sub = message
	else:
		hud.visible = false
		_capture_mouse(false)
		menu.show_menu(message)


func _pump_network(delta: float) -> void:
	match net:
		Net.CONNECTING:
			peer.poll()
			var st := peer.get_status()
			if st == StreamPeerTCP.STATUS_CONNECTED:
				peer.set_no_delay(true)
				net = Net.CONNECTED
				if explicit_port:
					hud.banner = "Loading..."
					hud.banner_sub = ""
				if player_name == "":
					player_name = menu.player_name()
				_send({"type": "name", "name": player_name})
			elif st == StreamPeerTCP.STATUS_ERROR or st == StreamPeerTCP.STATUS_NONE:
				if server_pid > 0:
					net = Net.WAITING_FOR_SERVER      # our kernel is still starting up: keep knocking
				else:
					_fail("Nothing answered at %s:%d. Check the address, and that the host's game is running and open to others." % [host_address, port])
			else:
				wait_clock += delta
				if wait_clock > 8.0 and server_pid <= 0:  # a far-off address can take a long time to refuse
					_fail("No answer from %s:%d." % [host_address, port])
		Net.WAITING_FOR_SERVER:
			wait_clock += delta
			retry_clock += delta
			if retry_clock >= 0.3:
				retry_clock = 0.0
				_connect()
			elif wait_clock > 6.0 or not OS.is_process_running(server_pid):
				# that Python did not work (not installed, or missing a package): try the next one
				if OS.is_process_running(server_pid):
					OS.kill(server_pid)
				server_pid = -1
				if not _start_server():
					_fail("Could not start the game. In the project folder run:  python serve.py --lobby  and then Join 127.0.0.1:%d" % port)
		Net.CONNECTED:
			peer.poll()
			if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
				_fail("The connection to the game was lost.")
				return
			var n := peer.get_available_bytes()
			while n > 0:
				var res := peer.get_data(n)
				if res[0] != OK:
					break
				buffer.append_array(res[1])
				n = peer.get_available_bytes()
			var start := 0
			while true:
				var end := buffer.find(10, start)
				if end < 0:
					break
				var msg = JSON.parse_string(buffer.slice(start, end).get_string_from_utf8())
				start = end + 1
				if msg is Dictionary:
					_on_message(msg)
			if start > 0:
				buffer = buffer.slice(start)


func _send(msg: Dictionary) -> void:
	if net == Net.CONNECTED:
		peer.put_data((JSON.stringify(msg) + "\n").to_utf8_buffer())


func _on_message(msg: Dictionary) -> void:
	match str(msg.get("type")):
		"welcome":
			welcome = msg
		"lobby":
			_on_lobby(msg)
		"hello":
			_on_hello(msg)
		"state":
			_on_state(msg)
		"roster":
			players = msg.get("players", {})
			_name_players()
			if str(msg.get("note", "")) != "":
				hud.add_feed(str(msg["note"]), Hud.GOLD)
		"tunables":                                # tuning: the numbers there are sliders for
			tuning.set_groups(msg.get("groups", []), int(msg.get("changed", 0)), bool(msg.get("paused", false)))
			if open_tuning:
				open_tuning = false
				_show_tuning(true)
				if tune_set.contains("="):
					tuning.poke(tune_set.get_slice("=", 0), float(tune_set.get_slice("=", 1)))
		"tune_note":                               # tuning: what the server did with a change
			tuning.set_status(str(msg.get("text", "")), bool(msg.get("bad", false)))
			tuning.set_changed(int(msg.get("changed", 0)))
			if msg.has("paused"):
				tuning.set_paused(bool(msg["paused"]))
			if not tuning.visible or bool(msg.get("bad", false)):
				hud.add_feed(str(msg.get("text", "")), Hud.BAD if bool(msg.get("bad", false)) else Hud.GOLD)
		"sounds":                                  # tuning: the sound list changed
			if audio != null:
				audio.retune(msg.get("sounds", {}), pack_root)
		"retuned":                                 # tuning: the pack's numbers changed under the round
			_on_retuned(msg)


# ------------------------------------------------------------------ lobby
func _on_lobby(msg: Dictionary) -> void:
	## The server says we are in the lobby (before a round, or between rounds).
	state = {}
	hud.state = {}
	hud.visible = false
	hud.banner = ""
	_capture_mouse(false)
	var title := "Lobby  ·  %s  ·  %s" % [str(welcome.get("build", "")), str(welcome.get("map", ""))]
	menu.show_lobby(msg, title, ("Others on your network can join at  " + _local_addresses()) if open_to_others else "")
	var you: Dictionary = msg.get("you", {})
	if auto_claim != "" and you.get("claim") == null:
		_send({"type": "claim", "hero": auto_claim})
	elif auto_ready and you.get("claim") != null and not bool(you.get("ready", false)) and str(msg.get("phase")) == "lobby":
		_send({"type": "ready", "value": true})


func _name_players() -> void:
	## Heroes played by a person carry that person's name over their head.
	for id in hero_views:
		var view: HeroView = hero_views[id]
		var who = players.get(str(id))
		var base := str(hero_states[id]["name"]) if hero_states.has(id) else view.name_label.text
		view.name_label.text = ("%s  (%s)" % [base, str(who)]) if who != null else base


# ----------------------------------------------------------------- tuning
func _show_tuning(on: bool) -> void:
	## Open or close the sliders. While they are open the mouse is free and the hero stands still.
	if on and not bool(hello.get("tuning", false)):
		return
	tuning.visible = on
	if on:
		_capture_mouse(false)
	elif my_id >= 0:
		_capture_mouse(mode != "top_down")


func _on_retuned(msg: Dictionary) -> void:
	## New numbers for the heroes already on screen. Each hero's description is
	## changed in place, so whatever reads it as it goes (how fast a clip
	## plays, where the eyes are) follows at once. A hero's size and model are
	## set when it is made, and follow from the next round.
	var fresh: Dictionary = msg.get("heroes", {})
	for key in fresh:
		if hello.get("heroes", {}).has(key):
			(hello["heroes"][key] as Dictionary).merge(fresh[key], true)
		elif hello.has("heroes"):
			hello["heroes"][key] = fresh[key]


# --------------------------------------------------------- a round begins
func _on_hello(msg: Dictionary) -> void:
	var same_map: bool = not hello.is_empty() and hello["map"].get("id") == msg["map"].get("id") and map_view != null
	hello = msg
	state = {}
	got_first_state = false
	tick_time = 1.0 / float(msg.get("tick_rate", 60))
	# The packs are read from this machine. The server names its own folder, which is only
	# right when the server is on this machine; otherwise use the packs beside this project.
	pack_root = str(msg["pack_root"])
	if not DirAccess.dir_exists_absolute(pack_root):
		pack_root = ProjectSettings.globalize_path("res://").trim_suffix("/").get_base_dir().get_base_dir().path_join("config").path_join("packs")
	players = msg.get("players", {})
	menu.visible = false
	hud.visible = true
	my_id = int(msg["you"]) if msg.get("you") != null else -1
	replay = msg.get("replay")
	hud.replay = replay
	if replay != null and mode == "overview":
		mode = "third_person"              # a replay opens on the player who was recorded
	if not same_map:
		if map_view != null:
			map_view.queue_free()
		map_view = MapView.new()
		add_child(map_view)
		map_view.build(msg["map"], pack_root)
	if heroes_root != null:
		heroes_root.queue_free()
	heroes_root = Node3D.new()
	add_child(heroes_root)
	hero_views.clear()
	hero_states.clear()
	if things != null:
		things.queue_free()
	things = ThingsView.new()
	things.pack_root = pack_root
	add_child(things)
	if objectives != null:
		objectives.queue_free()
	objectives = ObjectiveView.new()
	add_child(objectives)
	if areas != null:
		areas.queue_free()
	areas = AreasView.new()
	add_child(areas)
	if audio == null:
		audio = GameAudio.new()
		add_child(audio)
		audio.master = volume
		audio.setup(msg.get("sounds", {}), pack_root)
		audio.muted = start_muted
	else:
		audio.retune(msg.get("sounds", {}), pack_root)     # a new round may come with a changed sound list
	if not bool(msg.get("tuning", false)):
		tuning.visible = false
	hud.hello = msg
	hud.feed.clear()
	hud.board = []
	if my_id >= 0:
		if not CAMERAS.has(mode):
			mode = str(msg.get("camera", "first_person"))
		_capture_mouse(mode != "top_down")
	else:
		if mode not in ["overview", "first_person", "third_person"]:
			mode = "third_person" if replay != null else "overview"
		_capture_mouse(false)
	hud.banner = ""
	hud.banner_sub = ""
	if bool(msg.get("tuning", false)):
		hud.add_feed("Tuning mode: F1 opens the sliders. Saved pack files are picked up as you play.", Hud.GOLD)
		if tuning.visible:
			_capture_mouse(false)


func _on_state(msg: Dictionary) -> void:
	if lineup and got_first_state:
		return
	state = msg
	var seen := {}
	var revealed: Array = msg.get("revealed", [])      # enemies this view's team can see through walls
	for h in msg["heroes"]:
		var id := int(h["id"])
		seen[id] = true
		hero_states[id] = h
		var view: HeroView = hero_views.get(id)
		var fresh := view == null
		if fresh:
			view = HeroView.new()
			heroes_root.add_child(view)
			var who = players.get(str(id))
			view.setup(id, hello["heroes"].get(str(h["def"]), {}), str(h["team"]),
					("%s  (%s)" % [str(h["name"]), str(who)]) if who != null else str(h["name"]), pack_root)
			view.all_heroes = hello["heroes"]      # a form can be another hero's (a polymorph)
			hero_views[id] = view
		h["revealed"] = revealed.has(h["id"])
		view.apply_state(h, fresh)
	for id in hero_views.keys():
		if not seen.has(id):
			(hero_views[id] as Node3D).queue_free()
			hero_views.erase(id)
			hero_states.erase(id)
	var me = msg.get("you")
	things.my_team = str(me["team"]) if me != null else ""
	things.hero_states = hero_states               # for anything drawn as the hero that made it
	things.hero_infos = hello["heroes"]
	things.apply_state(msg["things"])
	things.apply_swings(msg["heroes"])
	if me == null or me.get("loadout") == null:
		hud.loadout_shown = false
	objectives.apply(msg.get("objective"), hero_views)
	areas.apply(msg.get("areas"))
	if not got_first_state:
		got_first_state = true
		if my_id >= 0 and hero_states.has(my_id):
			yaw = float(hero_states[my_id]["yaw"])
			pitch = 0.0
		if lineup:
			_stand_in_rows()
			return
		if replay != null and replay.get("player") != null:
			var ids := hero_views.keys()
			ids.sort()
			follow = maxi(0, ids.find(int(replay["player"])))
	for ev in msg["events"]:
		_on_event(ev)
	for cue in msg["cues"]:
		audio.play_cue(cue)
	if msg.has("board"):
		hud.board = msg["board"]
	hud.state = msg


func _on_event(ev: Dictionary) -> void:
	match str(ev["e"]):
		"ray":
			var a := _g(ev["a"])
			var b := _g(ev["b"])
			var color := Hud.GOOD if bool(ev["good"]) else HeroView.team_color(str(ev["team"])).lightened(0.45)
			if mode == "first_person" and int(ev["hero"]) == _target_id():
				# shots from the camera's own hero start at the "gun", not between the eyes
				var basis := camera.global_transform.basis
				a = camera.global_position + basis.x * 0.22 - basis.y * 0.2 - basis.z * 0.5
			if bool(ev.get("stream", false)) and ev.has("fx"):
				things.add_stream(int(ev["hero"]), a, b, str(ev["fx"]))
			else:
				things.add_ray(a, b, color, bool(ev["wide"]), str(ev.get("fx", "")))
		"burst":
			things.add_burst(_g(ev["at"]), float(ev["radius"]), Hud.GOOD if bool(ev["good"]) else Color8(255, 170, 60),
					str(ev.get("fx", "")))
		"defeated":
			hud.add_feed("%s  >  %s" % [str(ev["killer"]), str(ev["victim"])],
					HeroView.team_color(str(ev["team"])) if ev.get("team") != null else Hud.DIM)
		"objective":
			var who = ev.get("team")
			hud.add_feed(str(ev["text"]), HeroView.team_color(str(who)) if who != null else Hud.GOLD)
			if bool(ev.get("big", false)):
				hud.announce(str(ev["text"]), HeroView.team_color(str(who)) if who != null else Hud.GOLD)
		"hit":
			hud.hit_flash = 0.18
			hud.hit_crit = bool(ev["crit"])
		"parried":
			if hero_views.has(int(ev["id"])):
				things.add_burst((hero_views[int(ev["id"])] as HeroView).position + Vector3(0, 1.1, 0), 0.9, Color8(255, 240, 190), "gold")
		"respawned":
			if int(ev["id"]) == my_id:
				yaw = float(ev["yaw"])
				pitch = 0.0


func _stand_in_rows() -> void:
	## A model check: every hero side by side on a stage above the map, facing the camera.
	var ids := hero_views.keys()
	ids.sort()
	var per_row := 6
	var stage := MeshInstance3D.new()
	var plane := PlaneMesh.new()
	plane.size = Vector2(26, 14)
	stage.mesh = plane
	stage.position = Vector3(0, 30, 0)
	var mat := StandardMaterial3D.new()
	mat.albedo_color = Color(0.2, 0.21, 0.25)
	stage.material_override = mat
	add_child(stage)
	for i in ids.size():
		var view: HeroView = hero_views[ids[i]]
		var spot := Vector3((i % per_row - (per_row - 1) / 2.0) * 3.4, 30, -2.0 + (i / per_row) * 4.5)
		view.from_pos = spot
		view.to_pos = spot
		view.from_yaw = PI
		view.to_yaw = PI
		view.position = spot
		view.rotation.y = PI
	camera.global_position = Vector3(0, 35.5, -11.5)
	camera.look_at(Vector3(0, 31.2, 0.5), Vector3.UP)
	hud.visible = false


static func _g(v: Array) -> Vector3:
	return Vector3(-v[0], v[1], v[2])


# ------------------------------------------------------------- every frame
func _process(delta: float) -> void:
	run_clock += delta
	_pump_network(delta)
	if lineup and got_first_state:
		pass
	elif net == Net.CONNECTED and not state.is_empty():
		for view: HeroView in hero_views.values():
			view.advance(delta, tick_time)
		things.advance(delta, tick_time)
		_update_camera()
		if my_id >= 0:
			_send_input()
		hud.mode = mode
		hud.show_scores = Input.is_physical_key_pressed(KEY_TAB)
		frames += 1
		if delta > 1.0 / 45.0:
			slow_frames += 1
	if not state.is_empty():
		hud.fps_text = "%d fps   %d draw calls   %dk triangles" % [Engine.get_frames_per_second(),
				RenderingServer.get_rendering_info(RenderingServer.RENDERING_INFO_TOTAL_DRAW_CALLS_IN_FRAME),
				RenderingServer.get_rendering_info(RenderingServer.RENDERING_INFO_TOTAL_PRIMITIVES_IN_FRAME) / 1000]
	if shot_at >= 0.0 and run_clock >= shot_at and shot_path != "":
		shot_at = -1.0
		_take_shot()


func _take_shot() -> void:
	await RenderingServer.frame_post_draw
	var img := get_viewport().get_texture().get_image()
	img.save_png(shot_path)
	print("saved %s  (%d map pieces, %d triangles in the map, %d heroes, sounds played: %d, %s)" % [
			shot_path, map_view.pieces if map_view else 0, map_view.triangles if map_view else 0,
			hero_views.size(), _sum(audio.played.values()) if audio else 0, hud.fps_text])
	get_tree().quit()


static func _sum(values: Array) -> int:
	var total := 0
	for v in values:
		total += int(v)
	return total


# ------------------------------------------------------------------ camera
func _target_id() -> int:
	if my_id >= 0:
		var you = state.get("you")
		if you != null and you.get("view") != null and hero_views.has(int(you["view"])):
			return int(you["view"])                # moving another hero (a polymorph): the camera goes with it
		return my_id
	var ids := hero_views.keys()
	if ids.is_empty():
		return -1
	ids.sort()
	return ids[posmod(follow, ids.size())]


func _update_camera() -> void:
	var b: Rect2 = map_view.bounds
	if mode == "overview":
		var half_w := b.size.x / 2.0
		var half_d := b.size.y / 2.0
		var aspect := get_viewport().get_visible_rect().size.aspect()
		var t := tan(deg_to_rad(FOV) / 2.0)
		var height := maxf(half_d / t, half_w / (t * aspect)) * 1.04
		camera.global_position = Vector3(-b.get_center().x, height, b.get_center().y)
		camera.look_at(Vector3(-b.get_center().x, 0, b.get_center().y), Vector3(0, 0, 1))
		hud.following = ""
		audio.set_listener(Vector3(-b.get_center().x, 12.0, b.get_center().y), 0.0)
		for view: HeroView in hero_views.values():
			view.set_model_visible(true)
		return
	var id := _target_id()
	if id < 0 or not hero_views.has(id):
		return
	var view: HeroView = hero_views[id]
	var hs: Dictionary = hero_states[id]
	var you = state.get("you")
	# the camera turns with the mouse, unless somebody else is moving this hero (it has been polymorphed)
	var own := my_id >= 0 and not (you != null and bool(you.get("driven", false)))
	var cam_yaw := yaw if own else -view.rotation.y
	var cam_pitch := pitch if own else float(hs["pitch"])
	var alive := bool(hs["alive"])
	var eye := view.position + Vector3(0, float(view.info.get("eye_height", 1.6)) * view.form_scale, 0)
	var fwd := Vector3(-sin(cam_yaw) * cos(cam_pitch), sin(cam_pitch), cos(cam_yaw) * cos(cam_pitch))
	hud.following = "" if own else str(hs["name"])
	audio.set_listener(eye, PI - cam_yaw)
	for other: HeroView in hero_views.values():
		other.set_model_visible(true)
	if mode == "top_down":
		camera.global_position = view.position + Vector3(0, 27.0, 0)
		camera.look_at(view.position, Vector3(0, 0, 1))
		return
	view.set_model_visible(true, true)
	if mode == "first_person" and alive:
		view.set_model_visible(false, true)        # you do not see your own body
		camera.global_position = eye
	else:                                          # third person, also used while defeated
		var back := (-fwd + Vector3(0, 0.22, 0)).normalized()
		var dist := 2.9 * view.height * maxf(view.form_scale, 0.6)   # far enough back to see the whole hero
		var hit := map_view.ray_hit(eye, back, dist + 0.3)
		if hit < dist + 0.3:
			dist = maxf(0.6, hit - 0.3)
		var pos := eye + back * dist
		pos.y = maxf(pos.y, view.position.y + 1.0)   # never sink below the hero's knees
		camera.global_position = pos
		if dist < 0.55 * view.height and alive:
			view.set_model_visible(false, true)      # backed against a wall: the hero would fill the screen
	camera.look_at(camera.global_position + fwd, Vector3.UP)


# ------------------------------------------------------------------- input
func _capture_mouse(on: bool) -> void:
	mouse_captured = on
	Input.mouse_mode = Input.MOUSE_MODE_CAPTURED if on else Input.MOUSE_MODE_VISIBLE


func _input(event: InputEvent) -> void:
	## The tuning panel's own keys, read before its sliders and boxes can swallow them.
	if event is InputEventKey and event.pressed and not event.echo:
		if event.physical_keycode == KEY_F1 and bool(hello.get("tuning", false)):
			_show_tuning(not tuning.visible)
			get_viewport().set_input_as_handled()
		elif event.physical_keycode == KEY_ESCAPE and tuning != null and tuning.visible:
			_show_tuning(false)                        # Escape closes the panel before it would leave the game
			get_viewport().set_input_as_handled()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventMouseMotion and mouse_captured and my_id >= 0 and mode != "top_down":
		yaw += event.relative.x * mouse_sensitivity
		pitch = clampf(pitch - event.relative.y * mouse_sensitivity, -1.5, 1.5)
	elif event is InputEventKey and event.pressed and not event.echo:
		match event.physical_keycode:
			KEY_ESCAPE:
				get_tree().quit()
			KEY_V:
				_cycle_camera()
			KEY_N:
				if audio != null:
					audio.toggle()
			KEY_M:
				_capture_mouse(not mouse_captured)
			KEY_P:                                 # the Prepare menu: which option each slot uses
				var you = state.get("you")
				hud.loadout_shown = not hud.loadout_shown and my_id >= 0 and you != null and you.get("loadout") != null
			KEY_UP:
				if hud.loadout_shown:
					hud.loadout_row -= 1
			KEY_DOWN:
				if hud.loadout_shown:
					hud.loadout_row += 1
			KEY_RIGHT:
				if hud.loadout_shown:
					_change_option(1)
				else:
					follow += 1
			KEY_LEFT:
				if hud.loadout_shown:
					_change_option(-1)
				else:
					follow -= 1
			KEY_ENTER, KEY_KP_ENTER:
				var ended: bool = replay != null and state.has("replay") and bool(state["replay"]["ended"])
				if not state.is_empty() and (str(state["match"]["phase"]) == "over" or ended):
					_send({"type": "restart"})
			KEY_SPACE:
				if replay != null:
					replay_paused = not replay_paused
					_send_speed()
			KEY_BRACKETRIGHT:
				if replay != null:
					replay_speed = minf(8.0, replay_speed * 2.0)
					_send_speed()
			KEY_BRACKETLEFT:
				if replay != null:
					replay_speed = maxf(0.25, replay_speed / 2.0)
					_send_speed()
			KEY_PERIOD:
				if replay != null:
					_send({"type": "seek", "by": 10.0})
			KEY_COMMA:
				if replay != null:
					_send({"type": "seek", "by": -10.0})


func _change_option(step: int) -> void:
	## In the Prepare menu: give the chosen slot its next (or previous) option.
	## The server decides whether it may change right now.
	var you = state.get("you")
	if you == null or you.get("loadout") == null:
		return
	var rows: Array = you["loadout"]["slots"]
	if rows.is_empty():
		return
	var row: Dictionary = rows[posmod(hud.loadout_row, rows.size())]
	var options: Array = row["options"]
	var at := 0
	for i in options.size():
		if str(options[i][0]) == str(row.get("picked")):
			at = i
	var pick: Array = options[posmod(at + step, options.size())]
	_send({"type": "choose", "slot": str(row["slot"]), "ability": str(pick[0])})


func _send_speed() -> void:
	_send({"type": "speed", "value": 0.0 if replay_paused else replay_speed})
	hud.replay_speed = replay_speed
	hud.replay_paused = replay_paused


func _cycle_camera() -> void:
	if my_id >= 0:
		mode = CAMERAS[(CAMERAS.find(mode) + 1) % CAMERAS.size()]
		_capture_mouse(mode != "top_down")
	elif replay != null:                           # a replay can also be seen through the hero's eyes
		var order := ["third_person", "first_person", "overview"]
		mode = order[(order.find(mode) + 1) % order.size()]
	else:
		mode = "third_person" if mode == "overview" else "overview"


func _send_input() -> void:
	if not hero_views.has(my_id):
		return
	var fwd := (1.0 if Input.is_physical_key_pressed(KEY_W) else 0.0) - (1.0 if Input.is_physical_key_pressed(KEY_S) else 0.0)
	var side := (1.0 if Input.is_physical_key_pressed(KEY_D) else 0.0) - (1.0 if Input.is_physical_key_pressed(KEY_A) else 0.0)
	var mx := side
	var mz := fwd
	if mode == "top_down":
		# the cursor aims; W is up the screen, which is north
		var view: HeroView = hero_views.get(_target_id(), hero_views[my_id])
		var mouse := get_viewport().get_mouse_position()
		var origin := camera.project_ray_origin(mouse)
		var dir := camera.project_ray_normal(mouse)
		if dir.y < -1e-6:
			var t := (1.0 - origin.y) / dir.y
			var px := -(origin.x + dir.x * t)            # back to kernel terms: east is -x here
			var pz := origin.z + dir.z * t
			var dx := px - (-view.position.x)
			var dz := pz - view.position.z
			if dx * dx + dz * dz > 0.04:
				yaw = atan2(dx, dz)
				pitch = atan2(1.0 - float(view.info.get("eye_height", 1.6)), sqrt(dx * dx + dz * dz))
		var s := sin(yaw)
		var c := cos(yaw)
		mx = side * c - fwd * s
		mz = side * s + fwd * c
	var buttons: Array = []
	if tuning.visible:                             # the keys and the mouse belong to the sliders for now
		_send({"type": "input", "mx": 0.0, "mz": 0.0, "yaw": yaw, "pitch": pitch, "buttons": buttons})
		return
	if Input.is_mouse_button_pressed(MOUSE_BUTTON_LEFT):
		buttons.append("primary")
	if Input.is_mouse_button_pressed(MOUSE_BUTTON_RIGHT):
		buttons.append("secondary")
	if Input.is_physical_key_pressed(KEY_SHIFT):
		buttons.append("ability_1")
	if Input.is_physical_key_pressed(KEY_E):
		buttons.append("ability_2")
	if Input.is_physical_key_pressed(KEY_Q):
		buttons.append("ultimate")
	if Input.is_physical_key_pressed(KEY_R):
		buttons.append("reload")
	if Input.is_physical_key_pressed(KEY_SPACE):
		buttons.append("jump")
	if Input.is_physical_key_pressed(KEY_CTRL):
		buttons.append("crouch")
	for key in MORE_KEYS:                          # the buttons beyond the first seven
		if Input.is_physical_key_pressed(key):
			buttons.append(MORE_KEYS[key])
	_send({"type": "input", "mx": mx, "mz": mz, "yaw": yaw, "pitch": pitch, "buttons": buttons})


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST or what == NOTIFICATION_PREDELETE:
		if peer != null:
			peer.disconnect_from_host()
