import copy
import uuid
import pytest
from flask import request

from handandfoot_server.account_contracts import AccountIdentity, AccountsUnavailable
from handandfoot_server.application import ROOT, NAMESPACE, create_app
from handandfoot_server.models import Room, db
from test_service import app, client, create, move


class SpectatorAccounts:
    def __init__(self):
        self.app = None
        self.profiles = {
            "1": ("Alice", "cat"),
            "2": ("zoe", "crown"),
            "3": ("Ben", "dragon"),
        }
        self.card_backs = {}

    def refresh(self):
        pass

    def cookie_user(self):
        assert not self.app.extensions["room_lock"]._is_owned()
        value = request.cookies.get("cards_session")
        if not value or value not in self.profiles:
            return None
        name, icon = self.profiles[value]
        return AccountIdentity(
            int(value),
            name,
            icon,
            True,
            self.card_backs.get(value, "single-leaves"),
        )


@pytest.fixture
def accounts_app(tmp_path):
    provider = SpectatorAccounts()
    instance = create_app(
        {
            "TESTING": True,
            "START_WORKER": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'spectators-accounts.sqlite'}",
            "SECRET_KEY": "test-secret-" * 4,
            "ACCOUNTS_PROVIDER": provider,
            "GAME_ACCOUNT_TOKENS": {"handandfoot": "callback-key-" * 4},
        }
    )
    provider.app = instance
    return instance


def _connect_socket(app, http, headers):
    socketio = app.extensions["socketio"]
    socket = socketio.test_client(
        app,
        namespace=NAMESPACE,
        flask_test_client=http,
        auth={"csrf": headers["X-Handandfoot-CSRF"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    assert socket.is_connected(NAMESPACE)
    return socket


def _spectator_events(socket):
    return [e["args"][0] for e in socket.get_received(NAMESPACE) if e["name"] == "handandfoot:spectators"]


def test_started_invite_is_live_read_only_without_a_player_seat(app):
    host, auth = client(app)
    spectator, spec_auth = client(app)
    room = create(host, auth)
    started = move(host, auth, room, "start").json
    code = room["code"]
    with app.app_context():
        before = copy.deepcopy(db.session.get(Room, code).payload)
    view = spectator.get(f"{ROOT}/rooms/{code}").json
    assert view["spectating"] and view["viewerId"] == "" and view["token"] == ""
    assert view["hand"] == [] and view["footPreview"] is None and view["footTop"] is None
    assert view["scoring"] is None and view["scoringHand"] is None and view["scoringFoot"] is None
    assert all(p["footTop"] is None for p in view["players"])
    assert spectator.get(ROOT + "/active").json == {"rooms": []}
    joined = spectator.post(f"{ROOT}/rooms/{code}/join", headers=spec_auth, json={"name": "Watcher"})
    assert joined.json["spectating"]
    socketio = app.extensions["socketio"]
    socket = socketio.test_client(app, namespace=NAMESPACE, flask_test_client=spectator,
        auth={"csrf": spec_auth["X-Handandfoot-CSRF"]}, headers={"Origin": "http://127.0.0.1:3004"})
    assert socket.is_connected(NAMESPACE)
    assert socket.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True)["ok"]
    for verb in ("choose", "opening_ready", "turn_ready", "draw", "next_round", "rematch", "leave", "concede"):
        assert move(spectator, spec_auth, view, verb, pile=0).status_code == 403
    with app.app_context():
        assert db.session.get(Room, code).payload == before
    assert move(host, auth, started, "choose", pile=0).status_code == 200
    assert any(e["name"] == "handandfoot:updated" for e in socket.get_received(NAMESPACE))
    assert spectator.get(f"{ROOT}/rooms/{code}").json["revision"] > view["revision"]
    assert host.get(f"{ROOT}/rooms/{code}").json["viewerId"] == started["viewerId"]
    socket.disconnect(namespace=NAMESPACE)


def test_practice_tables_stay_private(app):
    host, auth = client(app)
    spectator, _ = client(app)
    room = create(host, auth, playMode="practice")
    assert spectator.get(f'{ROOT}/rooms/{room["code"]}').status_code == 403


def test_switching_from_playing_room_to_spectating_leaves_previous_socket_room(app):
    host_a, auth_a = client(app)
    guest_a, guest_auth = client(app)
    host_b, auth_b = client(app)

    room_a = create(host_a, auth_a)
    code_a = room_a["code"]
    joined_a = guest_a.post(f"{ROOT}/rooms/{code_a}/join", headers=guest_auth, json={"name": "Guest"})
    assert joined_a.status_code == 200
    started_a = move(host_a, auth_a, host_a.get(f"{ROOT}/rooms/{code_a}").json, "start").json

    room_b = create(host_b, auth_b)
    code_b = room_b["code"]
    started_b = move(host_b, auth_b, room_b, "start").json

    socketio = app.extensions["socketio"]
    socket = socketio.test_client(
        app,
        namespace=NAMESPACE,
        flask_test_client=guest_a,
        auth={"csrf": guest_auth["X-Handandfoot-CSRF"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    assert socket.is_connected(NAMESPACE)
    assert socket.emit("handandfoot:subscribe", {"code": code_a}, namespace=NAMESPACE, callback=True) == {"ok": True}
    socket.get_received(NAMESPACE)

    # Switch the same socket from playing room A to spectating room B.
    assert socket.emit("handandfoot:subscribe", {"code": code_b}, namespace=NAMESPACE, callback=True) == {"ok": True}
    # The socket must not receive room A's away update or subsequent room A broadcasts.
    assert [e for e in socket.get_received(NAMESPACE) if e["name"] == "handandfoot:updated"] == []

    assert move(host_a, auth_a, host_a.get(f"{ROOT}/rooms/{code_a}").json, "choose", pile=0).status_code == 200
    assert [e for e in socket.get_received(NAMESPACE) if e["name"] == "handandfoot:updated"] == []

    # Room B updates still arrive for the spectating socket.
    assert move(host_b, auth_b, started_b, "choose", pile=0).status_code == 200
    events = [e for e in socket.get_received(NAMESPACE) if e["name"] == "handandfoot:updated"]
    assert len(events) == 1
    assert events[0]["args"][0]["code"] == code_b

    # Verify the player's seat in room A was marked away when switching away.
    guest_seat = next(p for p in host_a.get(f"{ROOT}/rooms/{code_a}").json["players"] if p["id"] == joined_a.json["viewerId"])
    assert guest_seat["away"] is True
    socket.disconnect(namespace=NAMESPACE)


def test_spectator_presence_broadcasts_profiles_guests_dedupe_and_leaves_room_untouched(accounts_app):
    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")

    spec_zoe, zoe_auth = client(accounts_app)
    spec_zoe.set_cookie("cards_session", "2")
    spec_zoe.get(ROOT + "/session")

    spec_ben, ben_auth = client(accounts_app)
    spec_ben.set_cookie("cards_session", "3")
    spec_ben.get(ROOT + "/session")

    guest_one, guest_one_auth = client(accounts_app)
    guest_two, guest_two_auth = client(accounts_app)

    lobby = create(host, host_auth)
    assert lobby["spectators"] == {"users": [], "guestCount": 0}
    practice = create(host, host_auth, playMode="practice")
    assert practice["spectators"] == {"users": [], "guestCount": 0}

    started = move(host, host_auth, lobby, "start").json
    code = started["code"]
    with accounts_app.app_context():
        before = copy.deepcopy(db.session.get(Room, code).payload)

    host_sock = _connect_socket(accounts_app, host, host_auth)
    assert host_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_sock.get_received(NAMESPACE)

    # Signed-in spectator Zoe joins; host sees you=False, Zoe sees you=True.
    zoe_sock_1 = _connect_socket(accounts_app, spec_zoe, zoe_auth)
    assert zoe_sock_1.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_received = host_sock.get_received(NAMESPACE)
    assert [e for e in host_received if e["name"] == "handandfoot:updated"] == []
    host_spec_events = [e["args"][0] for e in host_received if e["name"] == "handandfoot:spectators"]
    assert host_spec_events == [{
        "code": code,
        "spectators": {"users": [{"name": "zoe", "icon": "crown", "you": False}], "guestCount": 0},
    }]
    assert _spectator_events(zoe_sock_1) == [{
        "code": code,
        "spectators": {"users": [{"name": "zoe", "icon": "crown", "you": True}], "guestCount": 0},
    }]

    # Second tab for Zoe deduplicates.
    zoe_sock_2 = _connect_socket(accounts_app, spec_zoe, zoe_auth)
    assert zoe_sock_2.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert _spectator_events(host_sock)[-1]["spectators"] == {
        "users": [{"name": "zoe", "icon": "crown", "you": False}],
        "guestCount": 0,
    }
    zoe_sock_1.get_received(NAMESPACE)
    zoe_sock_2.get_received(NAMESPACE)

    # Signed-in spectator Ben joins; Zoe sees herself first (you=True), host sees alphabetical (Ben, zoe).
    ben_sock = _connect_socket(accounts_app, spec_ben, ben_auth)
    assert ben_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert _spectator_events(host_sock)[-1]["spectators"] == {
        "users": [
            {"name": "Ben", "icon": "dragon", "you": False},
            {"name": "zoe", "icon": "crown", "you": False},
        ],
        "guestCount": 0,
    }
    assert _spectator_events(zoe_sock_1)[-1]["spectators"] == {
        "users": [
            {"name": "zoe", "icon": "crown", "you": True},
            {"name": "Ben", "icon": "dragon", "you": False},
        ],
        "guestCount": 0,
    }

    # Guest multi-tab dedupe + second distinct guest.
    guest_one_sock_1 = _connect_socket(accounts_app, guest_one, guest_one_auth)
    guest_one_sock_2 = _connect_socket(accounts_app, guest_one, guest_one_auth)
    guest_two_sock = _connect_socket(accounts_app, guest_two, guest_two_auth)
    assert guest_one_sock_1.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert guest_one_sock_2.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert _spectator_events(host_sock)[-1]["spectators"]["guestCount"] == 1
    assert guest_two_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert _spectator_events(host_sock)[-1]["spectators"]["guestCount"] == 2

    # HTTP room projection mirrors live spectator state per viewer.
    assert host.get(f"{ROOT}/rooms/{code}").json["spectators"] == {
        "users": [
            {"name": "Ben", "icon": "dragon", "you": False},
            {"name": "zoe", "icon": "crown", "you": False},
        ],
        "guestCount": 2,
    }
    assert spec_zoe.get(f"{ROOT}/rooms/{code}").json["spectators"] == {
        "users": [
            {"name": "zoe", "icon": "crown", "you": True},
            {"name": "Ben", "icon": "dragon", "you": False},
        ],
        "guestCount": 2,
    }

    # Disconnecting one of Zoe's two tabs keeps Zoe listed; disconnecting both removes her.
    zoe_sock_1.disconnect(namespace=NAMESPACE)
    assert [u["name"] for u in _spectator_events(host_sock)[-1]["spectators"]["users"]] == ["Ben", "zoe"]
    zoe_sock_2.disconnect(namespace=NAMESPACE)
    assert [u["name"] for u in _spectator_events(host_sock)[-1]["spectators"]["users"]] == ["Ben"]

    # Room payload and revision are untouched by spectator activity.
    with accounts_app.app_context():
        assert db.session.get(Room, code).payload == before

    # Deleting Ben's account disconnects his spectator socket and broadcasts removal.
    host_sock.get_received(NAMESPACE)
    delete_res = host.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers={"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4},
        json={"user_id": 3, "request_id": uuid.uuid4().hex},
    )
    assert delete_res.status_code == 200
    assert _spectator_events(host_sock)[-1] == {
        "code": code,
        "spectators": {"users": [], "guestCount": 2},
    }

    guest_one_sock_1.disconnect(namespace=NAMESPACE)
    guest_one_sock_2.disconnect(namespace=NAMESPACE)
    guest_two_sock.disconnect(namespace=NAMESPACE)
    assert _spectator_events(host_sock)[-1] == {
        "code": code,
        "spectators": {"users": [], "guestCount": 0},
    }
    host_sock.disconnect(namespace=NAMESPACE)


def test_spectator_switching_rooms_notifies_both_tables(accounts_app):
    host_a, auth_a = client(accounts_app)
    host_b, auth_b = client(accounts_app)
    watcher, watcher_auth = client(accounts_app)
    watcher.set_cookie("cards_session", "2")
    watcher.get(ROOT + "/session")

    code_a = move(host_a, auth_a, create(host_a, auth_a), "start").json["code"]
    code_b = move(host_b, auth_b, create(host_b, auth_b), "start").json["code"]

    sock_a = _connect_socket(accounts_app, host_a, auth_a)
    sock_b = _connect_socket(accounts_app, host_b, auth_b)
    watcher_sock = _connect_socket(accounts_app, watcher, watcher_auth)
    assert sock_a.emit("handandfoot:subscribe", {"code": code_a}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert sock_b.emit("handandfoot:subscribe", {"code": code_b}, namespace=NAMESPACE, callback=True) == {"ok": True}
    sock_a.get_received(NAMESPACE)
    sock_b.get_received(NAMESPACE)

    assert watcher_sock.emit("handandfoot:subscribe", {"code": code_a}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert _spectator_events(sock_a)[-1]["spectators"] == {
        "users": [{"name": "zoe", "icon": "crown", "you": False}],
        "guestCount": 0,
    }

    assert watcher_sock.emit("handandfoot:subscribe", {"code": code_b}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert _spectator_events(sock_a)[-1]["spectators"] == {"users": [], "guestCount": 0}
    assert _spectator_events(sock_b)[-1]["spectators"] == {
        "users": [{"name": "zoe", "icon": "crown", "you": False}],
        "guestCount": 0,
    }
    watcher_sock.disconnect(namespace=NAMESPACE)
    sock_a.disconnect(namespace=NAMESPACE)
    sock_b.disconnect(namespace=NAMESPACE)


def test_removed_player_leaves_subscriptions_and_receives_no_future_updates_or_spectators(accounts_app):
    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")

    bob, bob_auth = client(accounts_app)
    bob.set_cookie("cards_session", "3")
    bob.get(ROOT + "/session")

    eve, eve_auth = client(accounts_app)
    eve.set_cookie("cards_session", "2")
    eve.get(ROOT + "/session")

    lobby = create(host, host_auth)
    code = lobby["code"]
    joined = bob.post(f"{ROOT}/rooms/{code}/join", headers=bob_auth, json={"name": "Ben"})
    assert joined.status_code == 200
    bob_id = joined.json["viewerId"]

    host_sock = _connect_socket(accounts_app, host, host_auth)
    bob_sock = _connect_socket(accounts_app, bob, bob_auth)
    assert host_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert bob_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_sock.get_received(NAMESPACE)
    bob_sock.get_received(NAMESPACE)

    # Host removes Bob from the lobby while Bob's socket stays open.
    latest_lobby = host.get(f"{ROOT}/rooms/{code}").json
    kicked = move(host, host_auth, latest_lobby, "remove_player", playerId=bob_id)
    assert kicked.status_code == 200

    # Bob gets the single removal wake-up so his UI immediately transitions to SEAT_REMOVED.
    kick_events = bob_sock.get_received(NAMESPACE)
    assert [e["name"] for e in kick_events] == ["handandfoot:updated"]

    # Host starts the game and Eve spectates: Bob must receive neither game updates nor spectator leaks.
    started = move(host, host_auth, kicked.json, "start")
    assert started.status_code == 200
    eve_sock = _connect_socket(accounts_app, eve, eve_auth)
    assert eve_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert bob_sock.get_received(NAMESPACE) == []

    # Host makes a move: Bob still receives nothing.
    assert move(host, host_auth, started.json, "choose", pile=0).status_code == 200
    assert bob_sock.get_received(NAMESPACE) == []

    eve_sock.disconnect(namespace=NAMESPACE)
    host_sock.disconnect(namespace=NAMESPACE)
    bob_sock.disconnect(namespace=NAMESPACE)


def test_left_and_conceded_players_leave_subscriptions_and_allow_storage_cleanup(accounts_app):
    import time

    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")

    bob, bob_auth = client(accounts_app)
    bob.set_cookie("cards_session", "3")
    bob.get(ROOT + "/session")

    eve, eve_auth = client(accounts_app)
    eve.set_cookie("cards_session", "2")
    eve.get(ROOT + "/session")

    # Case 1: leaving a lobby drops Bob from subscriptions and the Socket.IO room.
    lobby = create(host, host_auth)
    code_lobby = lobby["code"]
    bob_view = bob.post(f"{ROOT}/rooms/{code_lobby}/join", headers=bob_auth, json={"name": "Ben"}).json
    bob_sock = _connect_socket(accounts_app, bob, bob_auth)
    assert bob_sock.emit("handandfoot:subscribe", {"code": code_lobby}, namespace=NAMESPACE, callback=True) == {"ok": True}
    bob_sock.get_received(NAMESPACE)

    assert move(bob, bob_auth, bob_view, "leave").status_code == 200
    assert bob_sock.get_received(NAMESPACE) == []

    started_lobby = move(host, host_auth, host.get(f"{ROOT}/rooms/{code_lobby}").json, "start").json
    eve_sock = _connect_socket(accounts_app, eve, eve_auth)
    assert eve_sock.emit("handandfoot:subscribe", {"code": code_lobby}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert bob_sock.get_received(NAMESPACE) == []
    assert move(host, host_auth, started_lobby, "choose", pile=0).status_code == 200
    assert bob_sock.get_received(NAMESPACE) == []
    eve_sock.disconnect(namespace=NAMESPACE)

    # Case 2: conceding a 3-player game drops Bob from subscriptions and the Socket.IO room.
    carol, carol_auth = client(accounts_app)
    room3 = create(host, host_auth, capacity=3, scoringMode="individual")
    code3 = room3["code"]
    assert bob.post(f"{ROOT}/rooms/{code3}/join", headers=bob_auth, json={"name": "Ben"}).status_code == 200
    assert carol.post(f"{ROOT}/rooms/{code3}/join", headers=carol_auth, json={"name": "Carol"}).status_code == 200
    started3 = move(host, host_auth, host.get(f"{ROOT}/rooms/{code3}").json, "start").json
    assert bob_sock.emit("handandfoot:subscribe", {"code": code3}, namespace=NAMESPACE, callback=True) == {"ok": True}
    bob_sock.get_received(NAMESPACE)

    bob_game = bob.get(f"{ROOT}/rooms/{code3}").json
    assert move(bob, bob_auth, bob_game, "concede").status_code == 200
    assert [e["name"] for e in bob_sock.get_received(NAMESPACE)] == ["handandfoot:updated"]
    after_concede = bob.get(f"{ROOT}/rooms/{code3}")
    assert after_concede.status_code == 403
    assert after_concede.json["code"] == "SEAT_REMOVED"

    eve_sock2 = _connect_socket(accounts_app, eve, eve_auth)
    assert eve_sock2.emit("handandfoot:subscribe", {"code": code3}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert move(host, host_auth, host.get(f"{ROOT}/rooms/{code3}").json, "choose", pile=0).status_code == 200
    assert bob_sock.get_received(NAMESPACE) == []
    eve_sock2.disconnect(namespace=NAMESPACE)

    # Case 3: conceding closes a 2-player game, sends a one-shot wake-up, and Bob's open socket must not block storage cleanup.
    room2 = create(host, host_auth, capacity=2, scoringMode="individual")
    code2 = room2["code"]
    assert bob.post(f"{ROOT}/rooms/{code2}/join", headers=bob_auth, json={"name": "Ben"}).status_code == 200
    move(host, host_auth, host.get(f"{ROOT}/rooms/{code2}").json, "start")
    assert bob_sock.emit("handandfoot:subscribe", {"code": code2}, namespace=NAMESPACE, callback=True) == {"ok": True}
    bob_sock.get_received(NAMESPACE)
    assert move(bob, bob_auth, bob.get(f"{ROOT}/rooms/{code2}").json, "concede").status_code == 200
    assert [e["name"] for e in bob_sock.get_received(NAMESPACE)] == ["handandfoot:updated"]

    with accounts_app.app_context():
        result = accounts_app.extensions["cleanup_storage"](now=time.time() + 10_000_000)
        assert result["rooms_compacted"] >= 1
        assert db.session.get(Room, code2).payload.get("_storage_pruned") is True

    bob_sock.disconnect(namespace=NAMESPACE)


def test_announce_spectators_emits_outside_lock_and_survives_closed_socket_error(accounts_app, monkeypatch):
    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")

    carol, carol_auth = client(accounts_app)

    spec_ben, ben_auth = client(accounts_app)
    spec_ben.set_cookie("cards_session", "3")
    spec_ben.get(ROOT + "/session")

    spec_zoe, zoe_auth = client(accounts_app)
    spec_zoe.set_cookie("cards_session", "2")
    spec_zoe.get(ROOT + "/session")

    lobby = create(host, host_auth)
    code = lobby["code"]
    assert carol.post(f"{ROOT}/rooms/{code}/join", headers=carol_auth, json={"name": "Carol"}).status_code == 200
    move(host, host_auth, host.get(f"{ROOT}/rooms/{code}").json, "start")

    host_sock = _connect_socket(accounts_app, host, host_auth)
    carol_sock = _connect_socket(accounts_app, carol, carol_auth)
    ben_sock = _connect_socket(accounts_app, spec_ben, ben_auth)
    zoe_sock = _connect_socket(accounts_app, spec_zoe, zoe_auth)

    assert host_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert carol_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert ben_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_sock.get_received(NAMESPACE)
    carol_sock.get_received(NAMESPACE)

    # Identify host_sock's namespace sid so we can simulate SocketIsClosedError on it alone.
    socketio = accounts_app.extensions["socketio"]
    host_sid = socketio.server.manager.sid_from_eio_sid(host_sock.eio_sid, NAMESPACE)
    ben_sid = socketio.server.manager.sid_from_eio_sid(ben_sock.eio_sid, NAMESPACE)
    assert host_sid is not None and ben_sid is not None

    orig_emit = socketio.emit
    lock_states = []

    def flaky_emit(event, *args, **kwargs):
        if event == "handandfoot:spectators":
            lock_states.append(accounts_app.extensions["room_lock"]._is_owned())
            if kwargs.get("to") == host_sid:
                raise RuntimeError("Socket is closed")
        return orig_emit(event, *args, **kwargs)

    monkeypatch.setattr(socketio, "emit", flaky_emit)

    # Subscribe: Zoe joins; host_sid fails, carol_sock still receives Zoe, and subscribe succeeds.
    assert zoe_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert [u["name"] for u in _spectator_events(carol_sock)[-1]["spectators"]["users"]] == ["Ben", "zoe"]

    # Disconnect/unsubscribe: Zoe leaves; host_sid fails, carol_sock still receives removal.
    zoe_sock.disconnect(namespace=NAMESPACE)
    assert [u["name"] for u in _spectator_events(carol_sock)[-1]["spectators"]["users"]] == ["Ben"]

    # Account deletion: Ben is deleted; host_sid fails during spectator broadcast, yet delete-user
    # still returns 200, carol_sock receives Ben's removal, and Ben's socket is disconnected.
    disconnected_sids = []
    orig_disconnect = socketio.server.disconnect

    def track_disconnect(sid, namespace=None):
        assert not accounts_app.extensions["room_lock"]._is_owned()
        disconnected_sids.append(sid)
        return orig_disconnect(sid, namespace=namespace)

    monkeypatch.setattr(socketio.server, "disconnect", track_disconnect)
    delete_res = host.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers={"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4},
        json={"user_id": 3, "request_id": uuid.uuid4().hex},
    )
    assert delete_res.status_code == 200
    assert ben_sid in disconnected_sids
    assert _spectator_events(carol_sock)[-1] == {
        "code": code,
        "spectators": {"users": [], "guestCount": 0},
    }
    assert lock_states and all(owned is False for owned in lock_states)

    carol_sock.disconnect(namespace=NAMESPACE)
    host_sock.disconnect(namespace=NAMESPACE)


def test_signed_out_socket_without_guest_cookie_is_rejected_until_session_refetched(accounts_app):
    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")
    code = move(host, host_auth, create(host, host_auth), "start").json["code"]

    # Sign in as Ben and fetch /session while signed in (sets csrf, no guest key in session).
    browser = accounts_app.test_client()
    browser.set_cookie("cards_session", "3")
    signed_in_session = browser.get(ROOT + "/session")
    assert signed_in_session.status_code == 200
    stale_csrf = signed_in_session.json["csrf"]

    # Sign out (clear cards_session) without refetching /session.
    browser.delete_cookie("cards_session")

    socketio = accounts_app.extensions["socketio"]
    rejected = socketio.test_client(
        accounts_app,
        namespace=NAMESPACE,
        flask_test_client=browser,
        auth={"csrf": stale_csrf},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    assert not rejected.is_connected(NAMESPACE)
    assert len(accounts_app.extensions["active_sockets"]) == 0

    # Refetching /session while signed out mints a persistent guest cookie; connect + subscribe now work.
    guest_session = browser.get(ROOT + "/session")
    assert guest_session.status_code == 200
    guest_sock = socketio.test_client(
        accounts_app,
        namespace=NAMESPACE,
        flask_test_client=browser,
        auth={"csrf": guest_session.json["csrf"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    assert guest_sock.is_connected(NAMESPACE)
    assert guest_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    guest_sock.disconnect(namespace=NAMESPACE)


def test_resolve_identity_guest_transfer_emits_and_disconnects_outside_lock(accounts_app, monkeypatch):
    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")

    # Started room that the guest watches, plus a waiting lobby owned by the guest.
    watched_code = move(host, host_auth, create(host, host_auth), "start").json["code"]
    host_sock = _connect_socket(accounts_app, host, host_auth)
    assert host_sock.emit("handandfoot:subscribe", {"code": watched_code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_sock.get_received(NAMESPACE)

    guest, guest_auth = client(accounts_app)
    guest_lobby = create(guest, guest_auth)
    guest_sock = _connect_socket(accounts_app, guest, guest_auth)
    assert guest_sock.emit("handandfoot:subscribe", {"code": watched_code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert _spectator_events(host_sock)[-1]["spectators"]["guestCount"] == 1
    host_sock.get_received(NAMESPACE)

    socketio = accounts_app.extensions["socketio"]
    orig_emit = socketio.emit
    orig_disconnect = socketio.server.disconnect
    lock_states = []

    def check_emit(event, *args, **kwargs):
        if event == "handandfoot:spectators":
            lock_states.append(("emit", accounts_app.extensions["room_lock"]._is_owned()))
        return orig_emit(event, *args, **kwargs)

    def flaky_disconnect(sid, namespace=None):
        lock_states.append(("disconnect", accounts_app.extensions["room_lock"]._is_owned()))
        raise RuntimeError("Socket already closed")

    monkeypatch.setattr(socketio, "emit", check_emit)
    monkeypatch.setattr(socketio.server, "disconnect", flaky_disconnect)

    # Guest signs in as Ben -> transfers waiting lobby, clears guest spectator, disconnects outside lock.
    guest.set_cookie("cards_session", "3")
    res = guest.get(f"{ROOT}/rooms/{guest_lobby['code']}")
    assert res.status_code == 200
    assert _spectator_events(host_sock)[-1]["spectators"]["guestCount"] == 0
    assert ("emit", False) in lock_states
    assert ("disconnect", False) in lock_states

    monkeypatch.setattr(socketio.server, "disconnect", orig_disconnect)
    host_sock.disconnect(namespace=NAMESPACE)
    guest_sock.disconnect(namespace=NAMESPACE)


def test_announce_emits_outside_lock_and_survives_closed_socket_across_paths(accounts_app, monkeypatch):
    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")

    bob, bob_auth = client(accounts_app)
    bob.set_cookie("cards_session", "3")
    bob.get(ROOT + "/session")

    carol, carol_auth = client(accounts_app)

    # Create a 4-player online table (Alice, Ben, Carol, + 1 bot) so tick() has bot work too.
    lobby = create(host, host_auth, capacity=4, scoringMode="partnership")
    code = lobby["code"]
    assert bob.post(f"{ROOT}/rooms/{code}/join", headers=bob_auth, json={"name": "Ben"}).status_code == 200
    assert carol.post(f"{ROOT}/rooms/{code}/join", headers=carol_auth, json={"name": "Carol"}).status_code == 200

    # Also create a separate waiting lobby to exercise close_empty().
    lobby2 = create(host, host_auth, capacity=2, scoringMode="individual")
    code2 = lobby2["code"]
    assert bob.post(f"{ROOT}/rooms/{code2}/join", headers=bob_auth, json={"name": "Ben"}).status_code == 200

    host_sock = _connect_socket(accounts_app, host, host_auth)
    bob_sock = _connect_socket(accounts_app, bob, bob_auth)
    carol_sock = _connect_socket(accounts_app, carol, carol_auth)

    assert host_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert bob_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert carol_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}

    started = move(host, host_auth, host.get(f"{ROOT}/rooms/{code}").json, "start")
    assert started.status_code == 200
    host_sock.get_received(NAMESPACE)
    bob_sock.get_received(NAMESPACE)
    carol_sock.get_received(NAMESPACE)

    socketio = accounts_app.extensions["socketio"]
    host_sid = socketio.server.manager.sid_from_eio_sid(host_sock.eio_sid, NAMESPACE)
    assert host_sid is not None

    orig_emit = socketio.emit
    lock_states = []

    def flaky_emit(event, *args, **kwargs):
        if event == "handandfoot:updated":
            lock_states.append(accounts_app.extensions["room_lock"]._is_owned())
            if kwargs.get("to") == host_sid:
                raise RuntimeError("Socket is closed")
        return orig_emit(event, *args, **kwargs)

    monkeypatch.setattr(socketio, "emit", flaky_emit)

    def updated_events(sock):
        return [e["args"][0] for e in sock.get_received(NAMESPACE) if e["name"] == "handandfoot:updated"]

    # 1. HTTP command: host_sid fails, carol_sock still receives update, request returns 200.
    assert move(host, host_auth, host.get(f"{ROOT}/rooms/{code}").json, "choose", pile=0).status_code == 200
    assert any(ev["code"] == code for ev in updated_events(carol_sock))

    # 2. socket_disconnect -> unsubscribe -> presence(away=True): runs outside lock, carol_sock still receives update.
    bob_sock.disconnect(namespace=NAMESPACE)
    assert any(ev["code"] == code for ev in updated_events(carol_sock))

    # 3. subscribe -> presence(away=False): runs outside lock, carol_sock still receives update.
    bob_sock = _connect_socket(accounts_app, bob, bob_auth)
    assert bob_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert any(ev["code"] == code for ev in updated_events(carol_sock))
    bob_sock.get_received(NAMESPACE)

    # 4. get_room (appearance change): runs outside lock, carol_sock still receives update.
    accounts_app.extensions["accounts"].card_backs["1"] = "sunburst"
    assert host.get(f"{ROOT}/rooms/{code}").status_code == 200
    assert any(ev["code"] == code for ev in updated_events(carol_sock))

    # 5. tick() (bot move): runs outside lock, carol_sock still receives update.
    accounts_app.extensions["handandfoot_work"].add(code)
    accounts_app.extensions["tick"]()
    assert any(ev["code"] == code for ev in updated_events(carol_sock))

    # 6. close_empty() (lobby disconnect timer): runs outside lock and survives closed host_sid.
    host_sock2 = _connect_socket(accounts_app, host, host_auth)
    bob_sock2 = _connect_socket(accounts_app, bob, bob_auth)
    carol_sock2 = _connect_socket(accounts_app, carol, carol_auth)
    host_sid2 = socketio.server.manager.sid_from_eio_sid(host_sock2.eio_sid, NAMESPACE)
    assert host_sock2.emit("handandfoot:subscribe", {"code": code2}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert bob_sock2.emit("handandfoot:subscribe", {"code": code2}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_sock2.get_received(NAMESPACE)

    scheduled_tasks = []
    monkeypatch.setattr(socketio, "sleep", lambda _seconds: None)
    monkeypatch.setattr(socketio, "start_background_task", lambda fn, *a, **kw: scheduled_tasks.append((fn, a, kw)))

    def flaky_emit_both(event, *args, **kwargs):
        if event == "handandfoot:updated":
            lock_states.append(accounts_app.extensions["room_lock"]._is_owned())
            if kwargs.get("to") in (host_sid, host_sid2):
                raise RuntimeError("Socket is closed")
        return orig_emit(event, *args, **kwargs)

    monkeypatch.setattr(socketio, "emit", flaky_emit_both)
    # Subscribe a second healthy socket for host in code2 so we observe delivery while host_sid2 fails.
    host_sock2_healthy = _connect_socket(accounts_app, host, host_auth)
    assert host_sock2_healthy.emit("handandfoot:subscribe", {"code": code2}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_sock2_healthy.get_received(NAMESPACE)

    bob_sock2.disconnect(namespace=NAMESPACE)
    assert scheduled_tasks
    host_sock2_healthy.get_received(NAMESPACE)
    task_fn, task_args, task_kwargs = scheduled_tasks[-1]
    task_fn(*task_args, **task_kwargs)
    assert any(ev["code"] == code2 for ev in updated_events(host_sock2_healthy))

    # 7. delete-user: host_sid fails, carol_sock still receives update, delete-user returns 200.
    delete_res = host.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers={"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4},
        json={"user_id": 3, "request_id": uuid.uuid4().hex},
    )
    assert delete_res.status_code == 200
    assert any(ev["code"] == code for ev in updated_events(carol_sock))

    assert lock_states and all(owned is False for owned in lock_states)

    host_sock.disconnect(namespace=NAMESPACE)
    carol_sock.disconnect(namespace=NAMESPACE)
    host_sock2.disconnect(namespace=NAMESPACE)
    host_sock2_healthy.disconnect(namespace=NAMESPACE)
    carol_sock2.disconnect(namespace=NAMESPACE)


def test_resolve_identity_clears_subscriptions_lobby_departures_and_leaves_room(accounts_app, monkeypatch):
    import time

    # Case A: Guest creates lobby, subscribes, then signs in while disconnect() fails ->
    # leave_room runs outside lock, subscriptions don't leak, and storage cleanup succeeds after close.
    guest, guest_auth = client(accounts_app)
    guest_lobby = create(guest, guest_auth)
    code = guest_lobby["code"]

    guest_sock = _connect_socket(accounts_app, guest, guest_auth)
    assert guest_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    guest_sock.get_received(NAMESPACE)

    socketio = accounts_app.extensions["socketio"]
    orig_leave = socketio.server.leave_room
    orig_disconnect = socketio.server.disconnect
    leave_calls = []

    def track_leave(sid, room, namespace=None):
        leave_calls.append((room, accounts_app.extensions["room_lock"]._is_owned()))
        return orig_leave(sid, room, namespace=namespace)

    def fail_disconnect(sid, namespace=None):
        raise RuntimeError("Socket already closed")

    monkeypatch.setattr(socketio.server, "leave_room", track_leave)
    monkeypatch.setattr(socketio.server, "disconnect", fail_disconnect)

    guest.set_cookie("cards_session", "3")
    res = guest.get(ROOT + "/session")
    assert res.status_code == 200
    assert (code, False) in leave_calls
    assert guest_sock.get_received(NAMESPACE) == []

    # Ben leaves the transferred lobby so it closes, then storage cleanup must compact it
    # even though the old guest socket never completed server.disconnect().
    lobby_view = guest.get(f"{ROOT}/rooms/{code}").json
    assert move(guest, guest_auth, lobby_view, "leave").status_code == 200
    assert guest_sock.get_received(NAMESPACE) == []
    with accounts_app.app_context():
        result = accounts_app.extensions["cleanup_storage"](now=time.time() + 10_000_000)
        assert result["rooms_compacted"] >= 1
        assert db.session.get(Room, code).payload.get("_storage_pruned") is True

    monkeypatch.setattr(socketio.server, "disconnect", orig_disconnect)
    guest_sock.disconnect(namespace=NAMESPACE)

    # Case B: Account Ben creates lobby, guest joins and subscribes, guest signs into Ben's account ->
    # guest seat merges into existing account seat without scheduling a stale lobby_departures timer.
    ben, ben_auth = client(accounts_app)
    ben.set_cookie("cards_session", "3")
    ben.get(ROOT + "/session")
    merge_lobby = create(ben, ben_auth, capacity=2, scoringMode="individual")
    merge_code = merge_lobby["code"]

    guest2, guest2_auth = client(accounts_app)
    assert guest2.post(f"{ROOT}/rooms/{merge_code}/join", headers=guest2_auth, json={"name": "Guest2"}).status_code == 200
    guest2_sock = _connect_socket(accounts_app, guest2, guest2_auth)
    assert guest2_sock.emit("handandfoot:subscribe", {"code": merge_code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    guest2_sock.get_received(NAMESPACE)

    scheduled = []
    monkeypatch.setattr(socketio, "start_background_task", lambda fn, *a, **kw: scheduled.append(fn))
    leave_calls.clear()

    guest2.set_cookie("cards_session", "3")
    assert guest2.get(ROOT + "/session").status_code == 200
    assert (merge_code, False) in leave_calls
    assert not guest2_sock.is_connected(NAMESPACE)
    assert scheduled == []


def test_subscribe_disconnect_race_and_socket_guard_no_leak(accounts_app, monkeypatch):
    import time
    from handandfoot_server import application as app_module

    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")
    room = create(host, host_auth)
    code = room["code"]
    assert move(host, host_auth, room, "start").status_code == 200

    zoe, zoe_auth = client(accounts_app)
    zoe.set_cookie("cards_session", "2")
    zoe.get(ROOT + "/session")

    socketio = accounts_app.extensions["socketio"]
    provider = accounts_app.extensions["accounts"]
    active_sockets = accounts_app.extensions["active_sockets"]

    # Case 1: Spectator disconnects during subscribe (mid-resolve_identity) ->
    # subscribe returns error without raising ValueError or leaking ghost spectators.
    zoe_sock = _connect_socket(accounts_app, zoe, zoe_auth)
    zoe_sid = socketio.server.manager.sid_from_eio_sid(zoe_sock.eio_sid, NAMESPACE)
    assert zoe_sid in active_sockets

    orig_cookie_user = provider.cookie_user
    disconnect_once = {"done": False}

    def disconnect_mid_subscribe():
        result = orig_cookie_user()
        if not disconnect_once["done"] and result is not None and result.id == 2:
            disconnect_once["done"] = True
            zoe_sock.disconnect(namespace=NAMESPACE)
        return result

    monkeypatch.setattr(provider, "cookie_user", disconnect_mid_subscribe)
    reply = zoe_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True)
    monkeypatch.setattr(provider, "cookie_user", orig_cookie_user)
    assert reply == {"error": "Join this table first."}
    assert zoe_sid not in active_sockets
    assert host.get(f"{ROOT}/rooms/{code}").json["spectators"] == {"guestCount": 0, "users": []}

    # Case 2: Late socket_guard(sid) call for a disconnected sid returns False and does not
    # resurrect a leaked deque in socket_limits.
    wrapped_handler = socketio.server.handlers[NAMESPACE]["handandfoot:subscribe"]
    subscribe_handler = dict(
        zip(
            wrapped_handler.__code__.co_freevars,
            (cell.cell_contents for cell in wrapped_handler.__closure__),
        )
    )["handler"]
    closure_vars = dict(
        zip(
            subscribe_handler.__code__.co_freevars,
            (cell.cell_contents for cell in subscribe_handler.__closure__),
        )
    )
    socket_guard = closure_vars["socket_guard"]
    guard_vars = dict(
        zip(
            socket_guard.__code__.co_freevars,
            (cell.cell_contents for cell in socket_guard.__closure__),
        )
    )
    socket_limits = guard_vars["socket_limits"]
    assert zoe_sid not in socket_limits
    assert socket_guard(zoe_sid) is False
    assert zoe_sid not in socket_limits

    # Case 3: manager.pre_disconnect() runs mid-subscribe before socket_disconnect acquires lock ->
    # outer socket_actors check still passes, then is_connected() returns False inside lock and
    # rejects without mutating spectator state.
    zoe_sock_pre = _connect_socket(accounts_app, zoe, zoe_auth)
    zoe_sid_pre = socketio.server.manager.sid_from_eio_sid(zoe_sock_pre.eio_sid, NAMESPACE)
    pre_disconnect_once = {"done": False}

    def pre_disconnect_mid_subscribe():
        result = orig_cookie_user()
        if not pre_disconnect_once["done"] and result is not None and result.id == 2:
            pre_disconnect_once["done"] = True
            socketio.server.manager.pre_disconnect(zoe_sid_pre, NAMESPACE)
        return result

    monkeypatch.setattr(provider, "cookie_user", pre_disconnect_mid_subscribe)
    assert zoe_sock_pre.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {
        "error": "Join this table first.",
    }
    monkeypatch.setattr(provider, "cookie_user", orig_cookie_user)
    assert host.get(f"{ROOT}/rooms/{code}").json["spectators"] == {"guestCount": 0, "users": []}
    zoe_sock_pre.disconnect(namespace=NAMESPACE)

    # Case 3: join_room() raises ValueError (e.g. concurrent pre_disconnect) in both
    # spectator and player branches -> caught as PermissionError without mutating state.
    zoe_sock2 = _connect_socket(accounts_app, zoe, zoe_auth)
    orig_join_room = app_module.join_room

    def failing_join_room(*_args, **_kwargs):
        raise ValueError("sid is not connected to requested namespace")

    monkeypatch.setattr(app_module, "join_room", failing_join_room)
    assert zoe_sock2.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {
        "error": "Join this table first.",
    }
    assert host.get(f"{ROOT}/rooms/{code}").json["spectators"] == {"guestCount": 0, "users": []}

    # Player branch: failed join_room must not leak into subscriptions or block storage compaction.
    lobby_room = create(host, host_auth)
    lobby_code = lobby_room["code"]
    host_sock = _connect_socket(accounts_app, host, host_auth)
    assert host_sock.emit("handandfoot:subscribe", {"code": lobby_code}, namespace=NAMESPACE, callback=True) == {
        "error": "Join this table first.",
    }
    monkeypatch.setattr(app_module, "join_room", orig_join_room)

    assert move(host, host_auth, lobby_room, "leave").status_code == 200
    with accounts_app.app_context():
        compacted = accounts_app.extensions["cleanup_storage"](now=time.time() + 10_000_000)
        assert compacted["rooms_compacted"] >= 1
        assert db.session.get(Room, lobby_code).payload.get("_storage_pruned") is True

    zoe_sock2.disconnect(namespace=NAMESPACE)
    host_sock.disconnect(namespace=NAMESPACE)


def test_disconnect_principal_leaves_rooms_before_disconnect_on_dead_socket(accounts_app, monkeypatch):
    host, host_auth = client(accounts_app)
    host.set_cookie("cards_session", "1")
    host.get(ROOT + "/session")

    ben, ben_auth = client(accounts_app)
    ben.set_cookie("cards_session", "3")
    ben.get(ROOT + "/session")

    zoe, zoe_auth = client(accounts_app)
    zoe.set_cookie("cards_session", "2")
    zoe.get(ROOT + "/session")

    room = create(host, host_auth, capacity=2, scoringMode="individual")
    code = room["code"]
    assert ben.post(f"{ROOT}/rooms/{code}/join", headers=ben_auth, json={"name": "Ben"}).status_code == 200
    assert move(host, host_auth, host.get(f"{ROOT}/rooms/{code}").json, "start").status_code == 200

    host_sock = _connect_socket(accounts_app, host, host_auth)
    ben_sock = _connect_socket(accounts_app, ben, ben_auth)
    zoe_sock = _connect_socket(accounts_app, zoe, zoe_auth)
    assert host_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert ben_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    assert zoe_sock.emit("handandfoot:subscribe", {"code": code}, namespace=NAMESPACE, callback=True) == {"ok": True}
    host_sock.get_received(NAMESPACE)

    socketio = accounts_app.extensions["socketio"]
    zoe_sid = socketio.server.manager.sid_from_eio_sid(zoe_sock.eio_sid, NAMESPACE)
    ben_sid = socketio.server.manager.sid_from_eio_sid(ben_sock.eio_sid, NAMESPACE)
    assert zoe_sid is not None and ben_sid is not None

    leave_calls = []
    orig_leave = socketio.server.leave_room
    orig_send_packet = socketio.server._send_packet

    def track_leave(sid, room_name, namespace=None):
        leave_calls.append((sid, room_name, accounts_app.extensions["room_lock"]._is_owned()))
        return orig_leave(sid, room_name, namespace=namespace)

    def fail_send_packet(eio_sid, pkt):
        if eio_sid in (zoe_sock.eio_sid, ben_sock.eio_sid):
            raise RuntimeError("Socket is closed")
        return orig_send_packet(eio_sid, pkt)

    monkeypatch.setattr(socketio.server, "leave_room", track_leave)
    monkeypatch.setattr(socketio.server, "_send_packet", fail_send_packet)

    # Delete spectator Zoe while _send_packet fails: leave_room runs outside lock and removes zoe_sid.
    res_zoe = host.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers={"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4},
        json={"user_id": 2, "request_id": uuid.uuid4().hex},
    )
    assert res_zoe.status_code == 200
    assert (zoe_sid, code, False) in leave_calls
    participants_after_zoe = [sid for sid, _ in socketio.server.manager.get_participants(NAMESPACE, code)]
    assert zoe_sid not in participants_after_zoe
    assert any(ev["spectators"] == {"guestCount": 0, "users": []} for ev in _spectator_events(host_sock))

    # Delete seated player Ben while _send_packet fails: leave_room runs outside lock and removes ben_sid.
    res_ben = host.post(
        "/_internal/games/v1/handandfoot/delete-user",
        headers={"X-Cards-Service": "accounts", "Authorization": "Bearer " + "callback-key-" * 4},
        json={"user_id": 3, "request_id": uuid.uuid4().hex},
    )
    assert res_ben.status_code == 200
    assert (ben_sid, code, False) in leave_calls
    participants_after_ben = [sid for sid, _ in socketio.server.manager.get_participants(NAMESPACE, code)]
    assert ben_sid not in participants_after_ben

    monkeypatch.setattr(socketio.server, "_send_packet", orig_send_packet)
    host_sock.disconnect(namespace=NAMESPACE)
    ben_sock.disconnect(namespace=NAMESPACE)
    zoe_sock.disconnect(namespace=NAMESPACE)


def test_socket_connect_concurrent_disconnect_does_not_leak_socket_actors(accounts_app, monkeypatch):
    import http.client
    import json
    import threading
    from werkzeug.serving import make_server

    socketio = accounts_app.extensions["socketio"]
    provider = accounts_app.extensions["accounts"]
    active_sockets = accounts_app.extensions["active_sockets"]

    wrapped_connect = socketio.server.handlers[NAMESPACE]["connect"]
    connect_handler = dict(
        zip(
            wrapped_connect.__code__.co_freevars,
            (cell.cell_contents for cell in wrapped_connect.__closure__),
        )
    )["handler"]
    socket_actors = dict(
        zip(
            connect_handler.__code__.co_freevars,
            (cell.cell_contents for cell in connect_handler.__closure__),
        )
    )["socket_actors"]

    connect_results = []

    def recording_connect(*args, **kwargs):
        result = wrapped_connect(*args, **kwargs)
        connect_results.append(result)
        return result

    monkeypatch.setitem(socketio.server.handlers[NAMESPACE], "connect", recording_connect)

    zoe, zoe_auth = client(accounts_app)
    zoe.set_cookie("cards_session", "2")
    zoe.get(ROOT + "/session")

    orig_cookie_user = provider.cookie_user

    # Case 1: Full socket_disconnect runs while resolve_identity() is in flight.
    def disconnect_during_connect():
        result = orig_cookie_user()
        sid = request.sid
        eio_sid = socketio.server.manager.eio_sid_from_sid(sid, NAMESPACE)
        socketio.server._handle_eio_disconnect(eio_sid, "client disconnect")
        return result

    monkeypatch.setattr(provider, "cookie_user", disconnect_during_connect)
    sock1 = socketio.test_client(
        accounts_app,
        namespace=NAMESPACE,
        flask_test_client=zoe,
        auth={"csrf": zoe_auth["X-Handandfoot-CSRF"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    monkeypatch.setattr(provider, "cookie_user", orig_cookie_user)
    assert not sock1.is_connected(NAMESPACE)
    assert connect_results == [False]
    assert socket_actors == {}
    assert active_sockets == set()

    # Case 2: manager.pre_disconnect() runs while resolve_identity() is in flight
    # (sid still in active_sockets, manager.is_connected() is False).
    connect_results.clear()

    def pre_disconnect_during_connect():
        result = orig_cookie_user()
        socketio.server.manager.pre_disconnect(request.sid, NAMESPACE)
        return result

    monkeypatch.setattr(provider, "cookie_user", pre_disconnect_during_connect)
    sock2 = socketio.test_client(
        accounts_app,
        namespace=NAMESPACE,
        flask_test_client=zoe,
        auth={"csrf": zoe_auth["X-Handandfoot-CSRF"]},
        headers={"Origin": "http://127.0.0.1:3004"},
    )
    monkeypatch.setattr(provider, "cookie_user", orig_cookie_user)
    assert not sock2.is_connected(NAMESPACE)
    assert connect_results == [False]
    assert socket_actors == {}
    assert active_sockets == set()

    # Case 3: Threaded polling race — concurrent Engine.IO close POST disconnects
    # while resolve_identity() is blocked on another thread.
    connect_results.clear()
    entered_cookie_user = threading.Event()
    release_cookie_user = threading.Event()

    def blocking_cookie_user():
        result = orig_cookie_user()
        if request.headers.get("X-Test-Block-Connect") == "1":
            entered_cookie_user.set()
            assert release_cookie_user.wait(timeout=5)
        return result

    monkeypatch.setattr(provider, "cookie_user", blocking_cookie_user)
    eio = socketio.server.eio
    server = make_server("127.0.0.1", 0, accounts_app, threaded=True)
    port = server.server_port
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", ROOT + "/session", headers={"Cookie": "cards_session=2"})
            resp = conn.getresponse()
            assert resp.status == 200
            csrf = json.loads(resp.read().decode("utf-8"))["csrf"]
            session_cookie = resp.getheader("Set-Cookie", "").split(";", 1)[0]
            assert session_cookie
        finally:
            conn.close()

        cookie_header = f"{session_cookie}; cards_session=2"
        poll_headers = {
            "Origin": "http://127.0.0.1:3004",
            "Cookie": cookie_header,
            "X-Test-Block-Connect": "1",
        }
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/hand-and-foot/socket.io/?EIO=4&transport=polling", headers=poll_headers)
            resp = conn.getresponse()
            assert resp.status == 200
            open_packet = resp.read().decode("utf-8").split("\x1e", 1)[0]
            poll_sid = json.loads(open_packet[1:])["sid"]
        finally:
            conn.close()

        poll_sid_path = f"/hand-and-foot/socket.io/?EIO=4&transport=polling&sid={poll_sid}"
        connect_post_status = []

        def send_namespace_connect():
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                payload = f'40{NAMESPACE},{json.dumps({"csrf": csrf})}'
                c.request("POST", poll_sid_path, body=payload.encode("utf-8"), headers=poll_headers)
                r = c.getresponse()
                r.read()
                connect_post_status.append(r.status)
            finally:
                c.close()

        connect_thread = threading.Thread(target=send_namespace_connect)
        connect_thread.start()
        assert entered_cookie_user.wait(timeout=5)
        assert len(active_sockets) == 1

        # Concurrent Engine.IO close packet runs socket_disconnect() on another thread.
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("POST", poll_sid_path, body=b"1", headers={"Origin": "http://127.0.0.1:3004", "Cookie": cookie_header})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 200
        finally:
            conn.close()

        assert active_sockets == set()
        release_cookie_user.set()
        connect_thread.join(timeout=5)
        assert not connect_thread.is_alive()
        assert connect_post_status == [200]
        assert connect_results == [False]
        assert socket_actors == {}
        assert active_sockets == set()
        assert eio.sockets == {}
    finally:
        release_cookie_user.set()
        monkeypatch.setattr(provider, "cookie_user", orig_cookie_user)
        for sid, sock in list(eio.sockets.items()):
            eio.sockets.pop(sid, None)
            sock.close(wait=False, abort=True)
        socketio.server.shutdown()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
