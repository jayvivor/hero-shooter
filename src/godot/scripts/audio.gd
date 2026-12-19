extends Node3D
## Plays the sounds the server asks for.
##
## The server sends "cues": a sound name, where it happened and who made it.
## Names map to files through the pack's sound list (sent in `hello`). Your
## own hero's sounds play flat; everyone else's come from their place in the
## world, so they fade with distance and sit left or right of you.

const FLAT_VOICES := 12
const WORLD_VOICES := 28
const REF_DISTANCE := 9.0        # metres at which a sound has dropped to about half
const MAX_DISTANCE := 48.0

var sounds := {}                 # name -> {streams: [AudioStream], volume, pitch, vary, gap, sustain}
var master := 0.8
var muted := false
var enabled := false
var played := {}                 # name -> count, for the curious and for tests

var _flat: Array[AudioStreamPlayer] = []
var _world: Array[AudioStreamPlayer3D] = []
var _last := {}                  # "source/name" -> time it last started
var _streams := {}               # "source/name" -> a sustained sound still playing
var _clock := 0.0
var _listener: AudioListener3D


var _files := {}                 # name -> the files its streams were loaded from


func _load(sound_name: String, entry: Dictionary, pack_root: String) -> void:
	## Read one sound's files, unless they are the ones already loaded, and take its settings.
	var files: Array = entry.get("files", [])
	if not sounds.has(sound_name) or _files.get(sound_name) != files:
		var streams: Array = []
		for f in files:
			var path := pack_root.path_join(str(f))
			# prefer this machine's prepared copy (trimmed and levelled), whatever the server has
			var baked := pack_root.path_join("sounds/baked").path_join(str(f).get_file().get_basename() + ".wav")
			if FileAccess.file_exists(baked):
				path = baked
			if not FileAccess.file_exists(path):
				continue
			var stream: AudioStream = null
			if path.ends_with(".wav"):
				stream = AudioStreamWAV.load_from_file(path)
			elif path.ends_with(".ogg"):
				stream = AudioStreamOggVorbis.load_from_file(path)
			if stream != null:
				streams.append(stream)
		_files[sound_name] = files
		if streams.is_empty():
			sounds.erase(sound_name)
			return
		sounds[sound_name] = {"streams": streams}
	var s: Dictionary = sounds[sound_name]
	s["volume"] = float(entry.get("volume", 0.7))
	s["pitch"] = float(entry.get("pitch", 1.0))
	s["vary"] = float(entry.get("vary", 0.0))
	s["gap"] = float(entry.get("gap", 0.04))
	s["sustain"] = bool(entry.get("sustain", false))


## Tuning: the sound list changed while playing. Volumes, pitches and gaps take
## effect from the next time each sound starts; new files are read.
func retune(list: Dictionary, pack_root: String) -> void:
	for sound_name in list:
		_load(str(sound_name), list[sound_name], pack_root)
	for sound_name in sounds.keys():
		if not list.has(sound_name):
			sounds.erase(sound_name)
	enabled = not sounds.is_empty()


func setup(list: Dictionary, pack_root: String) -> void:
	for sound_name in list:
		_load(str(sound_name), list[sound_name], pack_root)
	for i in FLAT_VOICES:
		var p := AudioStreamPlayer.new()
		add_child(p)
		_flat.append(p)
	for i in WORLD_VOICES:
		var p := AudioStreamPlayer3D.new()
		p.unit_size = REF_DISTANCE
		p.max_distance = MAX_DISTANCE
		p.attenuation_model = AudioStreamPlayer3D.ATTENUATION_INVERSE_DISTANCE
		p.panning_strength = 0.8
		add_child(p)
		_world.append(p)
	_listener = AudioListener3D.new()
	add_child(_listener)
	_listener.make_current()
	enabled = not sounds.is_empty()


## Where sound is heard from: the hero the camera belongs to, not the camera
## itself (in top-down view the camera is far overhead).
func set_listener(pos: Vector3, yaw: float) -> void:
	if _listener != null:
		_listener.global_position = pos
		_listener.rotation = Vector3(0, yaw, 0)


func toggle() -> bool:
	muted = not muted
	if muted:
		for p in _flat:
			p.stop()
		for p in _world:
			p.stop()
		_streams.clear()
	return not muted


func play_cue(cue: Dictionary) -> void:
	var sound_name := str(cue["n"])
	if not enabled or muted or not sounds.has(sound_name):
		return
	var s: Dictionary = sounds[sound_name]
	var key := "%s/%s" % [str(cue.get("s")), sound_name]
	var flat := bool(cue.get("o", false)) or cue.get("p") == null or bool(cue.get("e", false))
	var pos := Vector3.ZERO
	if not flat:
		var p: Array = cue["p"]
		pos = Vector3(-p[0], p[1], p[2])
		if pos.distance_to(_listener.global_position) > MAX_DISTANCE:
			return
	if s["sustain"]:
		if _streams.has(key):
			var st: Dictionary = _streams[key]
			st["last"] = _clock
			if st["player"] is AudioStreamPlayer3D and not flat:
				(st["player"] as AudioStreamPlayer3D).global_position = pos
			if _clock - float(st["start"]) < float(st["length"]) * 0.85:
				return                                   # still going: just keep it alive
	elif _clock - float(_last.get(key, -9.0)) < float(s["gap"]):
		return
	var streams: Array = s["streams"]
	var stream: AudioStream = streams[randi() % streams.size()]
	var pitch := float(s["pitch"]) * (1.0 + randf_range(-1.0, 1.0) * float(s["vary"]))
	var volume := master * float(s["volume"]) * float(cue.get("k", 1.0))
	var db := linear_to_db(maxf(volume, 0.0001))
	var player: Node = null
	if flat:
		player = _free_voice(_flat, bool(cue.get("o", false)))
		if player == null:
			return
		var fp := player as AudioStreamPlayer
		fp.stream = stream
		fp.pitch_scale = pitch
		fp.volume_db = db
		fp.play()
	else:
		player = _free_voice(_world, false)
		if player == null:
			return
		var wp := player as AudioStreamPlayer3D
		wp.stream = stream
		wp.pitch_scale = pitch
		wp.volume_db = db
		wp.global_position = pos
		wp.play()
	_last[key] = _clock
	played[sound_name] = int(played.get(sound_name, 0)) + 1
	if s["sustain"]:
		_streams[key] = {"player": player, "stream": stream, "start": _clock, "last": _clock,
				"length": stream.get_length() / maxf(pitch, 0.01), "db": db}


func _free_voice(pool: Array, take_over: bool) -> Node:
	for p in pool:
		if not p.playing:
			return p
	return pool[randi() % pool.size()] if take_over else null    # your own sounds may cut another off


func _process(delta: float) -> void:
	_clock += delta
	# beams and flames fade out a moment after the ability stops firing
	for key in _streams.keys():
		var st: Dictionary = _streams[key]
		var player = st["player"]
		if not player.playing or player.stream != st["stream"]:
			_streams.erase(key)
		elif _clock - float(st["last"]) > 0.22:
			var over := _clock - float(st["last"]) - 0.22
			player.volume_db = float(st["db"]) - over * 240.0
			if over > 0.14:
				player.stop()
				_streams.erase(key)
