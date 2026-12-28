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

    def refresh(self):
        pass

    def cookie_user(self):
        assert not self.app.extensions["room_lock"]._is_owned()
        value = request.cookies.get("cards_session")
        if not value or value not in self.profiles:
            return None
        name, icon = self.profiles[value]
        return AccountIdentity(int(value), name, icon, True, "single-leaves")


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
