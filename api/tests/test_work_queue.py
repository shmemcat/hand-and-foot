import copy
import time

from sqlalchemy import event
from handandfoot_server.application import create_app
from handandfoot_server.models import Room, db
from handandfoot_server import engine
from test_service import app, client, create


def paused_game():
    return engine.new_game([
        dict(id=str(i), name=f"Player {i}", key="human" if i == 0 else None,
             bot=i != 0, lastSeen=0, away=True)
        for i in range(6)
    ], "individual", seed=42)


def test_idle_tick_does_not_query_120_paused_or_closed_rooms(app):
    with app.app_context():
        game = paused_game()
        for i in range(120):
            db.session.add(Room(code=str(i).zfill(6), updated_at=0, payload={
                "code": str(i).zfill(6), "status": "closed" if i % 2 else "playing",
                "playMode": "practice", "game": game,
            }))
        db.session.commit()
        assert not app.extensions["handandfoot_work"]
        statements = []
        listener = lambda connection, cursor, statement, parameters, context, many: statements.append(statement)
        event.listen(db.engine, "before_cursor_execute", listener)
        try:
            for _ in range(3):
                app.extensions["tick"]()
        finally:
            event.remove(db.engine, "before_cursor_execute", listener)
        assert statements == []


def test_reopening_a_paused_bot_game_queues_only_that_room(app):
    http, headers = client(app)
    room = create(http, headers, playMode="practice")
    code = room["code"]
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        data["game"]["players"][0]["lastSeen"] = time.time() - 121
        row.payload = data
        db.session.commit()
        assert code not in app.extensions["handandfoot_work"]
    http.get(f"/api/hand-and-foot/rooms/{code}")
    assert app.extensions["handandfoot_work"] == {code}
    app.extensions["tick"]()
    with app.app_context():
        game = db.session.get(Room, code).payload["game"]
        assert sum(p["chosen"] for p in game["players"] if p["bot"]) == 1


def test_pending_work_survives_restart_and_rollback_does_not_publish_it(app):
    http, headers = client(app)
    room = create(http, headers, playMode="practice")
    code = room["code"]
    restarted = create_app({**app.config, "START_WORKER": False})
    assert restarted.extensions["handandfoot_work"] == {code}
    restarted.extensions["tick"]()
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        data["status"] = "closed"
        row.payload = data
        db.session.flush()
        assert code in app.extensions["handandfoot_work"]
        db.session.rollback()
        assert code in app.extensions["handandfoot_work"]


def test_work_queue_recovers_all_human_round_over_when_all_humans_are_ready(app):
    game = engine.new_game([
        dict(id="p0", name="One", key="account:1", bot=False, lastSeen=time.time(), away=False),
        dict(id="p1", name="Two", key="account:2", bot=False, lastSeen=time.time(), away=False),
    ], "individual", seed=7)
    game.update(phase="round_over", ready=["p0", "p1"])
    with app.app_context():
        db.session.add(Room(code="READY1", updated_at=time.time(), payload={
            "code": "READY1", "status": "playing", "playMode": "online",
            "scoringMode": "individual", "capacity": 2, "targetScore": 10000,
            "hostId": "p0", "revision": 1, "token": engine.uid(),
            "players": copy.deepcopy(game["players"]), "game": game,
        }))
        db.session.commit()
    assert "READY1" in app.extensions["handandfoot_work"]
    app.extensions["tick"]()
    with app.app_context():
        updated = db.session.get(Room, "READY1").payload["game"]
        assert updated["phase"] == "choose" and updated["round"] == 2
        engine.assert_conservation(updated)


def test_rejected_bot_move_falls_back_cleanly_and_circuit_breaker_stops_loops(app, monkeypatch):
    from handandfoot_server import bots

    http, headers = client(app)
    room = create(http, headers, playMode="practice", capacity=2, scoringMode="individual")
    code = room["code"]
    # Move to bot's draw turn and force bots.decide to return an invalid command.
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        game = data["game"]
        for seat in range(len(game["players"])):
            game = engine.apply(game, seat, {"type": "choose", "pile": 0})
        game.update(actor=1, phase="draw", openingComplete=True, turnPresentation=None)
        data["game"] = game
        row.payload = data
        db.session.commit()
    monkeypatch.setattr(bots, "decide", lambda view, difficulty="medium": {"type": "discard", "cardId": "not-in-hand"})
    app.extensions["tick"]()
    with app.app_context():
        after_draw = db.session.get(Room, code).payload["game"]
        assert after_draw["phase"] == "play" and after_draw["actor"] == 1
    # Next tick in play phase should fall back to a legal discard (or red-three replace) and advance.
    app.extensions["tick"]()
    with app.app_context():
        after_play = db.session.get(Room, code).payload["game"]
        assert after_play["actor"] == 0 or after_play["phase"] == "play"
        engine.assert_conservation(after_play)

    # ValueError raised directly inside bots.decide should also trigger fallback cleanly.
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        data["game"].update(actor=1, phase="draw", openingComplete=True, turnPresentation=None)
        row.payload = data
        db.session.commit()
    def broken_decide(view, difficulty="medium"):
        raise ValueError("planner error")
    monkeypatch.setattr(bots, "decide", broken_decide)
    app.extensions["tick"]()
    with app.app_context():
        recovered = db.session.get(Room, code).payload["game"]
        assert recovered["phase"] == "play" and recovered["actor"] == 1

    # Circuit breaker: if both primary and fallback fail, discard room from pending_work.
    with app.app_context():
        row = db.session.get(Room, code)
        data = copy.deepcopy(row.payload)
        data["game"].update(actor=1, phase="play", openingComplete=True, turnPresentation=None)
        data["game"]["players"][1]["hand"] = []
        row.payload = data
        db.session.commit()
    assert code in app.extensions["handandfoot_work"]
    app.extensions["tick"]()
    assert code not in app.extensions["handandfoot_work"]
