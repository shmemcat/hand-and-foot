import pytest
from handandfoot_server.application import LOBBY_RECONNECT_SECONDS, ROOT, NAMESPACE
from handandfoot_server.models import Room, db
from test_accounts import app
from test_service import client, create, move
from test_saved_multiplayer import socket_for


def test_last_lobby_connection_closes_waiting_room_and_reconnect_cancels_cleanup(app, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("handandfoot_server.application.time.monotonic", lambda: now[0])
    http, headers = client(app)
    room = create(http, headers)
    socketio = app.extensions["socketio"]
    tasks = []
    monkeypatch.setattr(socketio, "start_background_task", lambda fn: tasks.append(fn))
    first = socket_for(app, (http, headers), room["code"])
    first.disconnect(namespace=NAMESPACE)
    assert tasks == []
    returning = socket_for(app, (http, headers), room["code"])
    now[0] += LOBBY_RECONNECT_SECONDS + 1
    app.extensions["tick"]()
    assert http.get(f'{ROOT}/rooms/{room["code"]}').json["status"] == "lobby"
    returning.disconnect(namespace=NAMESPACE)
    assert tasks == []
    now[0] += LOBBY_RECONNECT_SECONDS - 1
    app.extensions["tick"]()
    assert http.get(f'{ROOT}/rooms/{room["code"]}').json["status"] == "lobby"
    now[0] += 2
    app.extensions["tick"]()
    with app.app_context():
        assert db.session.get(Room, room["code"]).payload["status"] == "closed"
    assert http.get(ROOT + "/active").json == {"rooms": []}
    assert app.extensions["empty_lobbies"] == {}
    assert app.extensions["lobby_departures"] == {}


def test_started_game_remains_resumable_when_last_connection_leaves(app, monkeypatch):
    http, headers = client(app)
    room = create(http, headers)
    started = move(http, headers, room, "start").json
    tasks = []
    monkeypatch.setattr(app.extensions["socketio"], "start_background_task", lambda fn: tasks.append(fn))
    socket = socket_for(app, (http, headers), room["code"])
    socket.disconnect(namespace=NAMESPACE)
    assert tasks == []
    assert app.extensions["lobby_departures"] == {}
    assert http.get(ROOT + "/active").json["rooms"][0]["code"] == started["code"]


@pytest.mark.parametrize("guest_also_leaves", [False, True])
def test_waiting_member_expires_and_host_migrates_only_after_the_last_tab_disconnects(app, monkeypatch, guest_also_leaves):
    now = [1000.0]
    monkeypatch.setattr("handandfoot_server.application.time.monotonic", lambda: now[0])
    host, auth = client(app)
    guest, guest_auth = client(app)
    room = create(host, auth)
    joined = guest.post(f'{ROOT}/rooms/{room["code"]}/join', headers=guest_auth, json={"name": "Guest", "seat": 1})
    assert joined.status_code == 200
    socketio = app.extensions["socketio"]
    tasks = []
    monkeypatch.setattr(socketio, "start_background_task", lambda fn: tasks.append(fn))
    first = socket_for(app, (host, auth), room["code"])
    other_tab = socket_for(app, (host, auth), room["code"])
    friend = socket_for(app, (guest, guest_auth), room["code"])
    first.disconnect(namespace=NAMESPACE)
    assert tasks == []
    assert app.extensions["lobby_departures"] == {}
    other_tab.disconnect(namespace=NAMESPACE)
    assert tasks == []
    assert len(guest.get(f'{ROOT}/rooms/{room["code"]}').json["players"]) == 2
    if guest_also_leaves:
        now[0] += 10
        friend.disconnect(namespace=NAMESPACE)
    now[0] += LOBBY_RECONNECT_SECONDS - (10 if guest_also_leaves else 0)
    app.extensions["tick"]()
    current = guest.get(f'{ROOT}/rooms/{room["code"]}').json
    assert current["status"] == "lobby" and current["hostId"] == current["viewerId"]
    assert len(current["players"]) == 1
    assert host.get(f'{ROOT}/rooms/{room["code"]}').status_code == 403
    if not guest_also_leaves:
        friend.disconnect(namespace=NAMESPACE)
    assert guest.get(f'{ROOT}/rooms/{room["code"]}').json["status"] == "lobby"
    now[0] += LOBBY_RECONNECT_SECONDS
    app.extensions["tick"]()
    assert guest.get(f'{ROOT}/rooms/{room["code"]}').json["status"] == "closed"
    assert tasks == []
    assert app.extensions["empty_lobbies"] == {}
    assert app.extensions["lobby_departures"] == {}
