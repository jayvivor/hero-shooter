"""A view with no screen: connects to a game server like the Godot view does,
picks a hero, readies up and plays with a very simple autopilot.

It exists to test multiplayer without needing several people: each one is a
separate program on a separate connection, sending input the same way a
person's view does. (The server's own bots are different: they run inside
the kernel and need no connection.)

    python -m heroshooter client --join 192.168.1.20:47600 --hero cinder --name Ada
"""
import json
import math
import socket
import time


class ScriptedPlayer:
    def __init__(self, host, port, name="Robot", hero=None, log=print, timeout=30.0):
        self.name, self.want, self.log = name, hero, log
        self.sock = None
        deadline = time.time() + timeout
        while True:                                  # the server may still be starting
            try:
                self.sock = socket.create_connection((host, port), timeout=5)
                break
            except OSError as exc:
                if time.time() > deadline:
                    raise ConnectionError(f"could not reach {host}:{port}: {exc}")
                time.sleep(0.5)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.settimeout(None)                   # a lobby can sit quiet for as long as people take
        self.file = self.sock.makefile("rb")
        self.welcome = None
        self.lobby = None
        self.hello = None
        self.state = None
        self.claim = None
        self.states = 0
        self.rounds = 0
        self.notes = []
        self.send({"type": "name", "name": name})

    def send(self, msg):
        self.sock.sendall((json.dumps(msg, separators=(",", ":")) + "\n").encode())

    def close(self):
        try:
            self.file.close()
            self.sock.close()
        except OSError:
            pass

    def read(self):
        """Wait for the next message and act on it. Returns its type, or None if the server has gone."""
        line = self.file.readline()
        if not line:
            return None
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "welcome":
            self.welcome = msg
        elif kind == "lobby":
            self.lobby = msg
            self.hello = None
            self.on_lobby(msg)
        elif kind == "hello":
            self.hello = msg
            self.rounds += 1
        elif kind == "roster":
            self.notes.append(msg.get("note", ""))
        elif kind == "state":
            self.state = msg
            self.states += 1
            self.on_state(msg)
        return kind

    # ------------------------------------------------------------- lobby
    def on_lobby(self, lobby):
        """Pick the hero asked for (or any free one), then say ready."""
        you = lobby["you"]
        self.claim = you["claim"]
        if you["claim"] is None:
            free = [s["hero"] for s in lobby["slots"] if s["player"] is None]
            pick = self.want if self.want in free else (free[0] if free and self.want is None else None)
            if pick is None and free and self.want is not None:
                pick = free[0]                       # the hero asked for is taken: take another
            if pick is not None:
                self.send({"type": "claim", "hero": pick})
        elif not you["ready"] and lobby["phase"] == "lobby":
            self.send({"type": "ready", "value": True})

    # --------------------------------------------------------- autopilot
    def on_state(self, state):
        you = state.get("you")
        if you is None:
            return
        if state["match"]["phase"] == "over":
            if state["tick"] % 120 == 0:
                self.send({"type": "restart"})       # back to the lobby for another round
            return
        me = next((h for h in state["heroes"] if h["id"] == you["id"]), None)
        if me is None or not me["alive"]:
            return
        # walk at the nearest living enemy and hold the trigger
        foes = [h for h in state["heroes"] if h["team"] != me["team"] and h["alive"]]
        if not foes:
            return
        x, y, z = me["pos"]
        foe = min(foes, key=lambda h: (h["pos"][0] - x) ** 2 + (h["pos"][2] - z) ** 2)
        dx, dz = foe["pos"][0] - x, foe["pos"][2] - z
        dist = math.hypot(dx, dz)
        tick = state["tick"]
        buttons = ["primary"] if dist < 30 else []
        if dist < 12 and tick % 180 < 6:
            buttons.append("ability_1")
        if dist < 15 and tick % 300 < 6:
            buttons.append("ultimate")
        if tick % 240 < 3:
            buttons.append("jump")
        self.send({"type": "input", "mx": 0.4 * math.sin(tick / 37.0), "mz": 1.0 if dist > 5 else 0.0,
                   "yaw": math.atan2(dx, dz), "pitch": math.atan2(foe["pos"][1] - y, max(dist, 0.1)),
                   "buttons": buttons})

    def play(self, seconds=None):
        """Keep going until the server stops, or for a number of seconds."""
        end = time.time() + seconds if seconds else None
        last_report = 0
        while end is None or time.time() < end:
            if self.read() is None:
                self.log(f"{self.name}: the server closed the connection")
                return
            if self.state is not None and self.states - last_report >= 600:
                last_report = self.states
                m = self.state["match"]
                self.log(f"{self.name}: playing {self.claim or 'nobody'}, {m['phase']}, scores {m['scores']}")
