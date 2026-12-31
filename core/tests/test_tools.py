"""Agent tools: requests recognised in what the user says, the app's confirm round trip, timers she announces."""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from hikari_core.config import Config
from hikari_core.engines import Engines
from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
from hikari_core.protocol import PROTOCOL_VERSION
from hikari_core.tools import detect, find_app, label

APPS = {
    n.lower(): n
    for n in ("Visual Studio Code", "Google Chrome", "Safari", "Spotify", "System Settings", "Notes", "Finder")
}


def calls(text, timers=0):
    d = detect(text, APPS, timers=timers)
    return [(c.tool, c.tier, c.args) for c in d.calls], d.notes


def test_open_app_requests_in_english_and_hinglish():
    assert calls("Open VS Code and set a 25-min timer")[0] == [
        ("timer.set", "read", {"seconds": 1500}),
        ("open_app", "act", {"app": "Visual Studio Code"}),
    ]
    assert calls("can you launch spotify please?")[0] == [("open_app", "act", {"app": "Spotify"})]
    assert calls("zara Chrome kholo")[0] == [("open_app", "act", {"app": "Google Chrome"})]
    assert calls("open settings")[0] == [("open_app", "act", {"app": "System Settings"})]
    assert calls("pull up my notes app")[0] == [("open_app", "act", {"app": "Notes"})]


def test_not_requests():
    for text in (
        "I want to start working on my essay",
        "don't open Safari yet",
        "did you open Spotify?",
        "I'm open to anything",
        "let's start over",
        "run, it's raining!",
    ):
        assert calls(text)[0] == [], text
    # a clear request for an app that isn't installed gets a note, not a call
    found, notes = calls("open Photoshop")
    assert found == [] and "no app by that name" in notes[0]


def test_timers():
    assert calls("set a timer for 10 minutes")[0] == [("timer.set", "read", {"seconds": 600})]
    assert calls("remind me in 5 minutes to check the oven")[0] == [
        ("timer.set", "read", {"seconds": 300, "label": "check the oven"})
    ]
    assert calls("25 minute ka timer laga do")[0] == [("timer.set", "read", {"seconds": 1500})]
    assert calls("start a half an hour timer")[0] == [("timer.set", "read", {"seconds": 1800})]
    assert calls("two hour timer")[0] == [("timer.set", "read", {"seconds": 7200})]
    found, notes = calls("set a 30 hour timer")
    assert found == [] and "24 hours" in notes[0]
    found, notes = calls("cancel the timer", timers=1)
    assert found == [("timer.cancel", "read", {})] and "cancelled" in notes[0]
    assert "none is running" in calls("stop my timer")[1][0]
    assert label(1500) == "25-minute" and label(5400) == "1-hour 30-minute" and label(45) == "45-second"


def test_task_first_reminders():
    """Issue #178: 'remind me to <what> in <duration>' sets a labelled countdown timer."""
    for text, expected_s, expected_label in (
        ("remind me in 20 minutes to drink water", 1200, "drink water"),
        ("remind me to drink water in 20 minutes", 1200, "drink water"),
        ("remind me to call mom in 5 minutes", 300, "call mom"),
        ("Can you remind me to drink water in 20 minutes?", 1200, "drink water"),
        ("remind me to put the cake in the oven in 20 minutes", 1200, "put the cake in the oven"),
        ("remind me to call mom, in 5 minutes", 300, "call mom"),
        ("remind me to stretch in ten mins", 600, "stretch"),
        ("remind me to stand up in 1.5 hours", 5400, "stand up"),
        ("remind me to blink in 30sec", 30, "blink"),
        ("remind me to drink water in an hour", 3600, "drink water"),
        ("remind me to open Safari in 2 minutes", 120, "open Safari"),
        ("remind me to check the timer in 5 minutes", 300, "check the timer"),
        ("remind me to set a 10 minute timer in 5 minutes", 300, "set a 10 minute timer"),
        ("remind me to set a 1 hour 30 minute timer in 5 minutes", 300, "set a 1 hour 30 minute timer"),
        ("remind me to check the half an hour timer in 5 minutes", 300, "check the half an hour timer"),
        ("remind me to watch Gone in 60 Seconds in 5 minutes", 300, "watch Gone in 60 Seconds"),
        ("remind me to drink water in 1 hour and 30 minutes", 5400, "drink water"),
        ("remind me to drink water in 1 hour 30 minutes", 5400, "drink water"),
        ("remind me in 1 hour and 30 minutes to call mom", 5400, "call mom"),
        ("remind me in 5 minutes to drink water in 20 minutes", 300, "drink water in 20 minutes"),
    ):
        found, _ = calls(text, timers=1)
        assert found == [("timer.set", "read", {"seconds": expected_s, "label": expected_label})], text

    # Missing units, vague times, day-only reminders, and sentence boundaries still ask for a countdown length.
    for text in (
        "remind me to call mom tomorrow",
        "remind me to drink water in the morning",
        "remind me to drink water in a few minutes",
        "remind me to drink water in 20",
        "Remind me to rest. Meet me in 5 minutes",
    ):
        found, notes = calls(text)
        assert found == [], text
        assert "No reminder was created" in notes[0], text

    # Over-limit countdown and negation behave like other timer requests.
    found, notes = calls("remind me to drink water in 30 hours")
    assert found == [] and "24 hours" in notes[0]
    assert calls("don't remind me to drink water in 20 minutes")[0] == []
    assert calls("remind me to drink water in 2 hoursly")[0] == []


def test_find_app():
    assert find_app("visual studio", APPS) == "Visual Studio Code"
    assert find_app("the Finder", APPS) == "Finder"
    assert find_app("xyz", APPS) is None


def env(type_, payload, **kw):
    return {"v": PROTOCOL_VERSION, "type": type_, "ts": time.time() * 1000, "payload": payload, **kw}


class Recorder(MockLLM):
    def __init__(self):
        super().__init__(reply="Okay!")
        self.requests: list[str] = []

    async def stream(self, messages):
        self.requests.append(messages[-1]["content"])
        async for d in super().stream(messages):
            yield d


def hub_app(monkeypatch, opened):
    import hikari_core.server as server
    from hikari_core.server import create_app

    async def fake_open(name):
        opened.append(name)

    monkeypatch.setattr(server, "installed_apps", lambda: APPS)
    monkeypatch.setattr(server, "open_app", fake_open)
    llm = Recorder()
    app = create_app(
        Config(engines="mock", memory=False), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    return app, llm


def until(ws, pred, frames, limit=400):
    for _ in range(limit):
        f = ws.receive_json()
        frames.append(f)
        if pred(f):
            return f
    raise AssertionError("frame never came")


def test_hub_open_app_waits_for_the_users_yes(monkeypatch, assert_valid):
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        assert req["tier"] == "act" and req["needsConfirmation"] and req["summary"] == "Open Safari"
        assert opened == []  # nothing happens before the user allows it
        ws.send_json(env("tool.confirm", {"callId": req["callId"], "approved": True, "via": "click"}))
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res == {"callId": req["callId"], "ok": True, "result": {"opened": "Safari"}}
        assert opened == ["Safari"]
        # refused, and the panic hotkey refuses everything waiting
        ws.send_json(env("text.in", {"text": "open Spotify"}))
        req2 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        ws.send_json(env("tool.confirm", {"callId": "*", "approved": False, "via": "click"}))
        res2 = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res2 == {"callId": req2["callId"], "ok": False, "error": "not allowed"} and opened == ["Safari"]
    assert "click Allow in the confirm dialog" in llm.requests[0]
    assert_valid(frames)


def test_hub_queued_confirm_gets_its_full_window_after_the_first_answer(monkeypatch, assert_valid):
    """Issue #128: the app's 60 s clock starts when a request reaches the front of its queue
    (activity/queue.ts), so the core's wait for a queued request must restart when the previous
    answer lands — running it from spawn denied the second dialog mid-countdown."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 2.0)  # scaled stand-in for 75 s
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari and open Spotify"}))
        req1 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        req2 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        time.sleep(1.4)  # answer the first dialog late in its window
        ws.send_json(env("tool.confirm", {"callId": req1["callId"], "approved": True, "via": "click"}))
        res1 = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res1 == {"callId": req1["callId"], "ok": True, "result": {"opened": "Safari"}}
        time.sleep(1.2)  # past spawn + CONFIRM_WAIT_S, where the second request used to be denied untouched
        ws.send_json(env("tool.confirm", {"callId": req2["callId"], "approved": True, "via": "click"}))
        res2 = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res2 == {"callId": req2["callId"], "ok": True, "result": {"opened": "Spotify"}}
        assert opened == ["Safari", "Spotify"]
    assert_valid(frames)


def test_hub_answer_after_the_deadline_does_not_approve(monkeypatch, assert_valid):
    """Expiry is terminal: an answer landing after a request's deadline must not settle it,
    even if the waiter has not resumed yet to remove the entry."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 1.0)
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        hub = app.state.hub
        deadline_hit = time.time() + 2
        while req["callId"] not in hub._confirms and time.time() < deadline_hit:
            time.sleep(0.01)
        hub._confirms[req["callId"]].deadline = time.monotonic() - 1  # deadline already passed
        ws.send_json(env("tool.confirm", {"callId": req["callId"], "approved": True, "via": "click"}))
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res == {"callId": req["callId"], "ok": False, "error": "not allowed"} and opened == []
    assert_valid(frames)


def test_hub_answer_does_not_renew_calls_spawned_before_it(monkeypatch, assert_valid):
    """Renewal belongs to queue successors only: answering a later dialog (the earlier one's
    answer was lost, or the app dropped its queue on disconnect) must not extend the earlier
    call, which then expires on its own original wait."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 1.5)
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari and open Spotify"}))
        req1 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        req2 = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        until(ws, lambda f: f["type"] == "tts.end", frames)
        time.sleep(0.9)  # answer the second dialog late, so a renewal would move req1's deadline well past its own
        ws.send_json(env("tool.confirm", {"callId": req2["callId"], "approved": True, "via": "click"}))
        res2 = until(ws, lambda f: f["type"] == "tool.result" and f["payload"]["callId"] == req2["callId"], frames)[
            "payload"
        ]
        assert res2["ok"] and opened == ["Spotify"]
        time.sleep(0.75)  # past req1's own wait (spawn + 1.5 s), well inside where a renewal would put it (~2.4 s)
        ws.send_json(env("tool.confirm", {"callId": req1["callId"], "approved": True, "via": "click"}))
        res1 = until(ws, lambda f: f["type"] == "tool.result" and f["payload"]["callId"] == req1["callId"], frames)[
            "payload"
        ]
        assert res1 == {"callId": req1["callId"], "ok": False, "error": "not allowed"}
        assert opened == ["Spotify"]  # the abandoned first call never ran
    assert_valid(frames)


def test_hub_unanswered_confirm_is_still_denied_after_the_wait(monkeypatch, assert_valid):
    """The lost-answer cover must survive the queue fix: no answer at all still ends in a denial."""
    import hikari_core.server as server

    monkeypatch.setattr(server.Hub, "CONFIRM_WAIT_S", 0.5)
    opened: list[str] = []
    app, llm = hub_app(monkeypatch, opened)
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "open Safari"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert res == {"callId": req["callId"], "ok": False, "error": "not allowed"} and opened == []
    assert_valid(frames)


def test_hub_timer_rings_with_a_turn_of_her_own(monkeypatch, assert_valid):
    app, llm = hub_app(monkeypatch, [])
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "set a 1 second timer"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames)["payload"]
        res = until(ws, lambda f: f["type"] == "tool.result", frames)["payload"]
        assert req["tier"] == "read" and not req["needsConfirmation"]
        assert res["ok"] and res["result"]["seconds"] == 1
        until(ws, lambda f: f["type"] == "tts.end", frames)
        start = until(ws, lambda f: f["type"] == "turn.start", frames)  # her own turn when it rings
        until(ws, lambda f: f["type"] == "tts.end", frames)
    assert start["payload"]["reason"] == "text"
    assert not llm.requests  # timers work even when the selected model is unavailable
    said = " ".join(f["payload"]["text"] for f in frames if f["type"] == "tts.chunk")
    assert "Timer started." in said and "1 second" in said and "Time’s up!" in said
    # her own "timer went off" turn is never read as a new timer request (it would ring forever)
    assert [f["type"] for f in frames].count("tool.request") == 1 and not app.state.hub._timers
    assert_valid(frames)


def test_dropped_tags_and_emoji_leave_no_double_space():
    from hikari_core.server import create_app

    llm = MockLLM(reply="Got it! [joy] Just tap Allow. 😊 Then we start.")
    app = create_app(
        Config(engines="mock", memory=False), engines=Engines(stt=MockSTT(), llm=llm, tts=MockTTS()), warmup=False
    )
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "hi"}))
        until(ws, lambda f: f["type"] == "tts.end", frames)
    said = "".join(f["payload"]["delta"] for f in frames if f["type"] == "llm.token")
    assert said == "Got it! Just tap Allow. Then we start."


class Deltas(MockLLM):
    """Streams exactly these deltas (how a real model splits commas and tags into tokens)."""

    def __init__(self, deltas):
        super().__init__(reply="")
        self.deltas = deltas

    async def stream(self, messages):
        for d in self.deltas:
            yield d


def said_for(deltas):
    from hikari_core.server import create_app

    app = create_app(
        Config(engines="mock", memory=False),
        engines=Engines(stt=MockSTT(), llm=Deltas(deltas), tts=MockTTS()),
        warmup=False,
    )
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "hi"}))
        until(ws, lambda f: f["type"] == "tts.end", frames)
    return "".join(f["payload"]["delta"] for f in frames if f["type"] == "llm.token")


def test_a_dropped_name_placeholder_leaves_no_dangling_comma():
    # "Welcome back, [name]!" with the unknown tag dropped used to read "Welcome back, !"
    assert said_for(["Welcome back", ",", " ", "[name]", "!", " Missed you."]) == "Welcome back! Missed you."
    assert said_for(["Up at 3 a.m., [user]. Fun", "."]) == "Up at 3 a.m.. Fun."
    # ordinary commas are untouched, whether streamed alone or inside a token
    assert said_for(["Oh", ",", " nice", "! Well,", " sure", ",", "maybe."]) == "Oh, nice! Well, sure,maybe."
    assert said_for(["Oh, [joy] nice."]) == "Oh, nice."
    assert said_for(["It ends on a comma", ","]) == "It ends on a comma,"


def test_her_own_turns_follow_the_conversation_language_not_the_instruction():
    """A timer or check-in turn's text is an English instruction: it must not earn a Hinglish character the
    English-only reminder (pipeline.language_hint)."""
    from hikari_core.pipeline import Turn

    async def emit(*_):
        pass

    seen: list[str] = []

    class Recording(MockLLM):
        async def stream(self, messages):
            seen.append(messages[-1]["content"])
            async for d in super().stream(messages):
                yield d

    instruction = "(Your 5 minute timer just went off: the time they asked for is up. Tell them now, in character.)"
    engines = Engines(stt=None, llm=Recording(), tts=MockTTS())
    msgs = [{"role": "system", "content": "You are Mao."}]
    asyncio.run(
        Turn(engines, emit, "t", msgs, default_language="hinglish", conversation_language="unknown").run_text(
            instruction
        )
    )
    asyncio.run(
        Turn(engines, emit, "t", msgs, default_language="hinglish", conversation_language="hi").run_text(instruction)
    )
    asyncio.run(Turn(engines, emit, "t", msgs, default_language="hinglish").run_text("tell me a short joke please"))
    assert "English only" not in seen[0] and "Reply in" not in seen[0]
    assert "Reply in Hindi" in seen[1]
    assert "English only" in seen[2]  # a user's own English still gets it


def test_application_scan_only_when_relevant():
    from hikari_core.tools import needs_app_lookup

    for message in ("Hey, how are you?", "set a timer for 5 minutes", "don't open Safari", "start a 5 minute timer"):
        assert not needs_app_lookup(message)
    for message in ("Open VS Code and set a timer", "zara Chrome kholo", "launch Notes"):
        assert needs_app_lookup(message)


def test_unavailable_live_requests_never_report_success():
    assert "No reminder was created" in detect("Remind me about tomorrow at ten", {}).notes[0]
    assert "No live weather" in detect("आज मौसम कैसा है", {}).notes[0]


def test_standalone_status_is_grounded_and_leaves_conversation_alone():
    from datetime import datetime

    from hikari_core.local_answers import answer

    now = datetime(2026, 12, 13, 17, 3)

    def respond(text, lang="en"):
        return answer(text, lang, detect(text, APPS), now=now)

    assert "5:03 PM" in respond("Hey Hikari, what time is it?")
    assert "रविवार" in respond("आज कौन सा दिन है?", "hi")
    assert "December" in respond("Aaj date kya hai?", "hinglish")
    assert "can't check" in respond("How's the weather in Pune?")
    assert "ताज़ा" in respond("नमस्ते हिकारी आज मौसम कैसा है", "hi")
    assert "कितनी देर" in respond("कल मेरी meeting है मुझे reminder चाहिए", "hinglish")
    assert "How long" in respond("Hey, could you remind me to phone someone?")
    assert respond("Explain how to forecast weather") is None
    assert respond("What time is it in Tokyo?") is None
    assert respond("What time is it and why are you awake?") is None
    assert respond("Open Safari") is None
    assert respond("set a 5 minute timer") is None  # no success without an outcome


def test_timer_recognition_and_negation():
    assert calls("५ मिनट का टाइमर लगा दो")[0] == [("timer.set", "read", {"seconds": 300})]
    assert calls("set a timer for 1 hour 15 minutes")[0] == [("timer.set", "read", {"seconds": 4500})]
    assert calls("remind me in 2 minutes to open Safari")[0] == [
        ("timer.set", "read", {"seconds": 120, "label": "open Safari"})
    ]
    for text in (
        "timer band karo",
        "timer band kar do",
        "timer cancel karo",
        "timer stop karo",
        "टाइमर बंद करो",
        "टाइमर कैंसल करो",
    ):
        found, notes = calls(text, timers=1)
        assert found == [("timer.cancel", "read", {})] and "cancelled" in notes[0], text
    for text in (
        "5 minute ka timer band karo",
        "5 minute ka timer cancel karo",
        "cancel my 5 minute timer",
    ):
        found, notes = calls(text, timers=1)
        assert found == [("timer.cancel", "read", {"seconds": 300})] and "cancelled" in notes[0], text
    for text in (
        "Don't cancel my timer",
        "don’t set a 5 minute timer",
        "timer band mat karo",
        "timer band mat kar do",
        "5 मिनट का टाइमर मत लगाओ",
        "Did you set a timer for 5 minutes?",
        "remind me to open Safari tomorrow",
        "timer band kar raha hoon",
        "timer stop ho gaya",
    ):
        assert not calls(text, timers=1)[0], text


def test_timer_status_queries_never_start_a_timer():
    for text, expected_args in (
        ("how much time is left on my 10 minute timer", {"seconds": 600}),
        ("how long until my 10 minute timer goes off?", {"seconds": 600}),
        ("is my 10 minute timer still running?", {"seconds": 600}),
        ("How much time is left on the timer?", {}),
        ("how long is left on my tea timer?", {"label": "tea"}),
        ("are any timers running?", {}),
        ("10 minute wale timer mein kitna time bacha hai", {"seconds": 600}),
        ("timer mein kitna time bacha hai?", {}),
        ("mera 5 minute ka timer chal raha hai kya?", {"seconds": 300}),
        ("टाइमर में कितना समय बचा है?", {}),
        ("10 मिनट के टाइमर में कितना समय बचा है?", {"seconds": 600}),
        ("क्या मेरा टाइमर अभी चल रहा है?", {}),
    ):
        found, _ = calls(text, timers=1)
        assert found == [("timer.status", "read", expected_args)], f"{text!r} -> {found!r}"

    # Regression edge cases from review
    assert calls("cancel my half an hour timer", timers=1)[0] == [("timer.cancel", "read", {"seconds": 1800})]
    assert calls("cancel both timers", timers=2)[0] == [("timer.cancel", "read", {"all": True})]
    assert calls("cancel my 25 hour timer", timers=1)[0] == [("timer.cancel", "read", {"seconds": 90000})]
    assert calls("cancel the timer for water the plants", timers=1)[0] == [
        ("timer.cancel", "read", {"label": "water the plants"})
    ]
    assert calls("remind me in 5 minutes to check the timer", timers=1)[0] == [
        ("timer.set", "read", {"seconds": 300, "label": "check the timer"})
    ]


def test_hub_timer_status_and_targeted_cancel(monkeypatch, assert_valid):
    app, llm = hub_app(monkeypatch, [])
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()

        def ask(message: str):
            ws.send_json(env("text.in", {"text": message}))
            start = len(frames)
            until(ws, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames)
            reqs = [f["payload"] for f in frames[start:] if f["type"] == "tool.request"]
            ress = [f["payload"] for f in frames[start:] if f["type"] == "tool.result"]
            said = " ".join(f["payload"]["text"] for f in frames[start:] if f["type"] == "tts.chunk")
            return reqs, ress, said

        ask("set a 5 minute timer")
        ask("set a 10 minute timer")
        assert len(app.state.hub._timers) == 2

        # Asking how much time is left never starts another timer and answers right to the minute
        reqs, ress, said = ask("how much time is left on my 10 minute timer")
        assert len(reqs) == 1 and reqs[0]["tool"] == "timer.status"
        assert len(app.state.hub._timers) == 2
        assert "10 minutes" in said

        # Cancelling the 5-minute timer leaves the 10-minute timer running
        reqs, ress, said = ask("cancel my 5 minute timer")
        assert len(reqs) == 1 and reqs[0]["tool"] == "timer.cancel"
        assert ress[0]["result"]["cancelled"] == 1
        assert len(app.state.hub._timers) == 1
        remaining = next(iter(app.state.hub._timers.values()))
        assert remaining.seconds == 600

        # Two matching timers -> asks which instead of cancelling either
        ask("remind me in 10 minutes to check the oven")
        assert len(app.state.hub._timers) == 2
        reqs, ress, said = ask("cancel my 10 minute timer")
        assert ress[0]["result"]["cancelled"] == 0 and ress[0]["result"]["ambiguous"] is True
        assert len(app.state.hub._timers) == 2
        assert "Which one" in said

        # Cancelling by label removes only the labelled one
        reqs, ress, said = ask("cancel the timer for oven")
        assert ress[0]["result"]["cancelled"] == 1
        assert len(app.state.hub._timers) == 1
    assert not llm.requests
    assert_valid(frames)


def test_hub_timer_survives_restart_and_announces_missed_once(tmp_path, assert_valid):
    from hikari_core.server import create_app

    db_path = tmp_path / "memory.sqlite3"
    timers_file = tmp_path / "timers.json"

    def make_app():
        return create_app(
            Config(engines="auto", memory=True, memory_db=str(db_path)),
            engines=Engines(stt=MockSTT(), llm=Recorder(), tts=MockTTS()),
            warmup=False,
        )

    # First hub: set a 2-second timer and shut down before it rings
    app1 = make_app()
    frames1: list[dict] = []
    with TestClient(app1) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "set a 2 second timer"}))
        until(ws, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames1)
        assert timers_file.exists()

    # Second hub: starts back up and the timer still rings on time
    app2 = make_app()
    frames2: list[dict] = []
    with TestClient(app2) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        until(ws, lambda f: f["type"] == "turn.start", frames2)
        until(ws, lambda f: f["type"] == "tts.end", frames2)
    said2 = " ".join(f["payload"]["text"] for f in frames2 if f["type"] == "tts.chunk")
    assert "Time’s up!" in said2
    assert not app2.state.hub._timers
    assert_valid(frames2)

    # Missed timer while core was down: announced once, then cleared from disk
    timers_file.write_text('[{"id": "c-missed", "label": "tea", "seconds": 300, "ends_at": 1000.0}]', encoding="utf-8")
    app3 = make_app()
    frames3: list[dict] = []
    with TestClient(app3) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        until(ws, lambda f: f["type"] == "turn.start", frames3)
        until(ws, lambda f: f["type"] == "tts.end", frames3)
    said3 = " ".join(f["payload"]["text"] for f in frames3 if f["type"] == "tts.chunk")
    assert "ended while I was restarting" in said3 and "tea" in said3
    assert_valid(frames3)

    # A subsequent restart must not announce the missed timer again
    app4 = make_app()
    with TestClient(app4):
        assert not app4.state.hub._missed_timers
        assert not app4.state.hub._timers


def test_timers_never_write_to_disk_in_mock_replay_or_no_memory_modes(tmp_path):
    from hikari_core.server import create_app

    for name, cfg in (
        ("mock", Config(engines="mock", memory=True, memory_db=str(tmp_path / "mock" / "memory.sqlite3"))),
        ("nomem", Config(engines="auto", memory=False, memory_db=str(tmp_path / "nomem" / "memory.sqlite3"))),
        (
            "replay",
            Config(
                engines="auto",
                memory=True,
                memory_db=str(tmp_path / "replay" / "memory.sqlite3"),
                replay_turn=tmp_path / "dummy.jsonl",
            ),
        ),
    ):
        app = (
            create_app(cfg, engines=Engines(stt=MockSTT(), llm=Recorder(), tts=MockTTS()), warmup=False)
            if name != "replay"
            else None
        )
        if app is not None:
            with TestClient(app) as client, client.websocket_connect("/ws") as ws:
                ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
                ws.receive_json()
                ws.send_json(env("text.in", {"text": "set a 5 minute timer"}))
                until(ws, lambda f: f["type"] == "tts.end", [])
            assert not (tmp_path / name / "timers.json").exists(), name
        else:
            from hikari_core.server import _timers_path

            assert _timers_path(cfg) is None


def test_follow_up_creates_one_countdown_only_for_the_same_client(monkeypatch, assert_valid):
    app, llm = hub_app(monkeypatch, [])
    frames = []
    with TestClient(app) as client, client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        for ws in (a, b):
            ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
            ws.receive_json()

        def ask(ws, message):
            ws.send_json(env("text.in", {"text": message}))
            start = len(frames)
            # A barge_in tts.end from cancelling the previous (already finished speaking) turn can arrive
            # before this turn's own frames; only this turn's complete end ends the wait.
            until(a, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames)
            return [f["payload"] for f in frames[start:] if f["type"] == "tool.request"]

        assert not ask(a, "Remind me about my meeting tomorrow at 10")
        assert not llm.requests
        assert not ask(b, "five minutes")
        calls = ask(a, "in five minutes")
        assert len(calls) == 1 and calls[0]["args"]["seconds"] == 300
        assert "meeting" in calls[0]["args"]["label"]
        assert not ask(a, "ten minutes")
        assert len(llm.requests) == 2
        assert not ask(a, "Remind me to eat")
        assert not ask(a, "Never mind.")
        assert not ask(a, "ten minutes")
        assert len(app.state.hub._timers) == 1
    assert_valid(frames)


def test_compound_fractional_and_multilingual_timers():
    """Issue #163: compound durations, multi-word numbers, fractions, and Hindi/Hinglish timer forms."""
    cases = (
        # Exact reproduction table from issue #163 (including both सेकंड and सेकेंड spellings)
        ("1 minute 30 second timer", 90, None),
        ("set a timer for 1 minute 30 seconds", 90, None),
        ("set a timer for 5 minutes and 30 seconds", 330, None),
        ("2 hours 15 minutes 10 seconds timer", 8110, None),
        ("set a timer for an hour and a half", 5400, None),
        ("twenty five minute timer", 1500, None),
        ("set a timer for twenty five minutes", 1500, None),
        ("1 मिनट 30 सेकंड का टाइमर लगा दो", 90, None),
        ("1 मिनट 30 सेकेंड का टाइमर लगा दो", 90, None),
        ("1 घंटा 30 मिनट का टाइमर लगा दो", 5400, None),
        # Multi-unit punctuation, shorthand, and skipped middle units
        ("set a timer for 2 hours, 15 minutes, and 10 seconds", 8110, None),
        ("1-hour 30-minute timer", 5400, None),
        ("twenty-five-minute timer", 1500, None),
        ("1h 30m 10s timer", 5410, None),
        ("1h30m10s timer", 5410, None),
        ("set a timer for 1m 30s", 90, None),
        ("1 hour and 30 seconds timer", 3630, None),
        ("30 seconds and 1 minute timer", 90, None),
        # Compositional English word numbers and fractional phrases
        ("eleven minute timer", 660, None),
        ("set a timer for forty five seconds", 45, None),
        ("a hundred and twenty second timer", 120, None),
        ("set a timer for one hundred twenty five seconds", 125, None),
        ("a couple of minutes timer", 120, None),
        ("start an hour and a half timer", 5400, None),
        ("set a timer for one and a half hours", 5400, None),
        ("set a timer for 1 1/2 hours", 5400, None),
        ("set a timer for a quarter of an hour", 900, None),
        ("three quarters of an hour timer", 2700, None),
        ("1 hour and a half minute timer", 3630, None),
        ("set a timer for 1 hour and half a minute", 3630, None),
        ("set a timer for 2.3 minutes", 138, None),
        # Disambiguation: ordinal "second", trailing purpose, earlier clause duration, 24h boundary
        ("set a second timer for 5 minutes", 300, None),
        ("set a 5 minute timer for pasta", 300, "pasta"),
        ("I studied for 2 hours, now set a 10 minute timer", 600, None),
        ("put a timer on for 1 minute 30 seconds", 90, None),
        ("set a timer for 24 hours", 86400, None),
        ("remind me in 1 hour and 30 minutes to call Mom", 5400, "call Mom"),
        ("remind me after twenty five minutes to stretch", 1500, "stretch"),
        # Hindi & Hinglish numbers, Devanagari decimals, fractional idioms, and prefix/suffix forms
        ("५ मिनट ३० सेकंड का टाइमर लगा दो", 330, None),
        ("१.५ घंटे का टाइमर लगा दो", 5400, None),
        ("एक घंटा और तीस मिनट का टाइमर लगा दो", 5400, None),
        ("डेढ़ घंटे का टाइमर लगा दो", 5400, None),
        ("आधे घंटे का टाइमर लगा दो", 1800, None),
        ("ढाई मिनट का टाइमर लगा दो", 150, None),
        ("साढ़े तीन मिनट का टाइमर लगा दो", 210, None),
        ("सवा दो घंटे का टाइमर", 8100, None),
        ("पौने दो घंटे का टाइमर", 6300, None),
        ("1 घंटा 30 मिनट के लिए टाइमर लगा दो", 5400, None),
        ("टाइमर लगा दो 1 मिनट 30 सेकंड का", 90, None),
        ("1 घंटा 30 मिनट बाद मुझे याद दिला देना", 5400, None),
        ("1 ghanta aur 30 minute ka timer laga do", 5400, None),
        ("dedh ghante ka timer lagao", 5400, None),
        ("timer laga do 1 minute 30 second ka", 90, None),
    )
    tricky_apps = {**APPS, "hours": "Hours", "minutes": "Minutes"}
    for text, expected_s, expected_what in cases:
        d = detect(text, tricky_apps)
        expected = {"seconds": expected_s, **({"label": expected_what} if expected_what else {})}
        assert [(c.tool, c.tier, c.args) for c in d.calls] == [("timer.set", "read", expected)], text
        assert not d.asks_delay, text

    assert label(8110) == "2-hour 15-minute 10-second"
    assert label(3630) == "1-hour 30-second"
    assert calls("Open VS Code and start a 1 minute and 30 second timer")[0] == [
        ("timer.set", "read", {"seconds": 90}),
        ("open_app", "act", {"app": "Visual Studio Code"}),
    ]
    from hikari_core.tools import needs_app_lookup

    assert not needs_app_lookup("start a 1 minute and 30 second timer")
    assert not needs_app_lookup("start an hour and a half timer")


def test_partial_or_unreadable_timer_durations_ask_instead_of_guessing():
    """Never set part of a duration when another part is garbled, missing, or ambiguous."""
    for text in (
        "set a timer",
        "टाइमर लगा दो",
        "set a timer for twentyblarg minutes",
        "set a timer for a few minutes",
        "set a timer for some minutes and 30 seconds",
        "set a timer for 1 minute and foo seconds",
        "set a timer for 1 minute foo seconds",
        "set a timer for 1 minute, foo seconds",
        "set a timer for 1 and 30 seconds",
        "set a timer for 1 minute 30",
        "set a timer for 1 minute and",
        "set a timer for minutes and 30 seconds",
        "set a timer for 5 minutes and 10 minutes",
        "foo minutes 30 seconds timer",
        "foo hours, 30 minutes timer",
        "minutes and 30 seconds timer",
        "1 and 30 second timer",
        "1 30 second timer",
        "five thirty minute timer",
        "twentyblarg five minute timer",
        "set a twentyblarg five minute timer",
        "1 मिनट और कुछ सेकंड का टाइमर लगा दो",
        "कुछ मिनट 30 सेकंड का टाइमर लगा दो",
        "कुछ मिनट का टाइमर लगा दो",
        "remind me in foo minutes to check the oven",
    ):
        d = detect(text, APPS)
        assert d.calls == [], text
        assert d.asks_delay and d.notes, text

    # Out-of-range compound and zero-second timers are rejected with range notes, not clarification prompts.
    found, notes = calls("set a timer for 24 hours 1 second")
    assert found == [] and "24 hours" in notes[0]
    found, notes = calls("set a timer for 0 seconds")
    assert found == [] and "between 1 second and 24 hours" in notes[0]

    # Casual mentions and negated timers are neither timers nor clarification prompts.
    for chat in (
        "I bought a timer for my kitchen",
        "the movie was 2 hours and 15 minutes",
        "don't set a 1 minute 30 second timer",
        "1 मिनट 30 सेकंड का टाइमर मत लगाओ",
        "टाइमर नहीं लगाना",
        "timer mat lagana",
    ):
        d = detect(chat, APPS)
        assert d.calls == [] and d.notes == [] and not d.asks_delay, chat


def test_hub_compound_confirmation_and_clarification_follow_up(monkeypatch, assert_valid):
    app, llm = hub_app(monkeypatch, [])
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()

        def turn(message: str):
            start = len(frames)
            ws.send_json(env("text.in", {"text": message}))
            until(ws, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames)
            reqs = [f["payload"] for f in frames[start:] if f["type"] == "tool.request"]
            said = " ".join(f["payload"]["text"] for f in frames[start:] if f["type"] == "tts.chunk")
            return reqs, said

        # Compound timer with "and" is confirmed locally without needing the LLM.
        reqs, said = turn("set a timer for 5 minutes and 30 seconds")
        assert len(reqs) == 1 and reqs[0]["args"] == {"seconds": 330}
        assert "5 minutes 30 seconds" in said and not llm.requests

        # Unreadable partial duration asks how long, and a compound follow-up sets a clean timer with no bogus label.
        reqs, said = turn("set a timer for 1 minute and blarg seconds")
        assert reqs == [] and "How long" in said
        reqs, said = turn("1 minute 30 seconds")
        assert len(reqs) == 1 and reqs[0]["args"] == {"seconds": 90}
        assert "1 minute 30 seconds" in said

        # Reminder with unreadable duration keeps its subject across a fractional follow-up.
        reqs, said = turn("remind me in blarg minutes to check the oven")
        assert reqs == [] and "How long" in said
        reqs, _ = turn("an hour and a half")
        assert len(reqs) == 1 and reqs[0]["args"] == {"seconds": 5400, "label": "check the oven"}
    assert_valid(frames)


def test_pr187_review_edge_cases():
    from hikari_core.local_answers import answer

    # Major 1: Hinglish leading "do" (2) is not an English question.
    assert calls("do minute ka timer laga do")[0] == [("timer.set", "read", {"seconds": 120})]
    assert calls("do ghante 30 minute ka timer laga do")[0] == [("timer.set", "read", {"seconds": 9000})]
    assert calls("do you have a timer running?")[0] == [("timer.status", "read", {})]

    # Minor 1: Cap applies after unit conversion (ms -> s).
    assert calls("set a timer for 100000 milliseconds")[0] == [("timer.set", "read", {"seconds": 100})]
    assert calls("set a timer for 120000 ms")[0] == [("timer.set", "read", {"seconds": 120})]

    # Minor 2: Hindi fractional scale words preserve their multiplier.
    assert calls("सवा सौ सेकंड का टाइमर लगा दो")[0] == [("timer.set", "read", {"seconds": 125})]
    assert calls("पौने सौ सेकंड का टाइमर लगा दो")[0] == [("timer.set", "read", {"seconds": 75})]
    assert calls("साढ़े दो सौ सेकंड का टाइमर लगा दो")[0] == [("timer.set", "read", {"seconds": 250})]
    assert calls("डेढ़ सौ सेकंड का टाइमर लगा दो")[0] == [("timer.set", "read", {"seconds": 150})]
    assert calls("ढाई सौ सेकंड का टाइमर लगा दो")[0] == [("timer.set", "read", {"seconds": 250})]

    # Minor 3: Merged multi-note detection does not short-circuit as a standalone clarification.
    mixed = detect("set a timer for foo minutes and tell me the weather", APPS)
    assert mixed.asks_delay and mixed.multi_note
    assert answer("set a timer for foo minutes and tell me the weather", "en", mixed) is None

    # Minor 4: Shorthand unit following a word fraction or duration prevents silent truncation.
    for shorthand_bad in (
        "set a timer for 1 hour and a half s",
        "set a timer for 1 hour 30m s",
        "1 hour and a half s timer",
        "1 hour and a half m timer",
    ):
        d_shorthand = detect(shorthand_bad, APPS)
        assert d_shorthand.calls == [] and d_shorthand.asks_delay, shorthand_bad
    assert calls("set a timer for 1 hour and 1/2 m")[0] == [("timer.set", "read", {"seconds": 3630})]

    # Minor 5: Unknown non-whitespace characters inside a duration are not silently discarded.
    d_sym = detect("set a timer for 1 minute ~30 seconds", APPS)
    assert d_sym.calls == [] and d_sym.asks_delay
    d_eq = detect("set a timer for 1 minute = 30 seconds", APPS)
    assert d_eq.calls == [] and d_eq.asks_delay

    # Minor 6: Huge fractions do not raise OverflowError or ValueError out of detect().
    huge = "9" * 400
    d_huge = detect(f"set a timer for {huge}/2 minutes", APPS)
    assert d_huge.calls == [] and d_huge.asks_delay

    # Minor 7: Unreadable reminder tail still preserves the `to <subject>` label.
    d_rem = detect("remind me in 1 minute and foo seconds to check the oven", APPS)
    assert d_rem.calls == [] and d_rem.asks_delay and d_rem.delay_subject == "check the oven"

    # Minor 8: Independent app command after an unreadable timer tail is kept outside the timer span.
    d_app = detect("set a timer for 1 minute and foo seconds and open Safari", APPS)
    assert d_app.asks_delay
    assert [(c.tool, c.args) for c in d_app.calls] == [("open_app", {"app": "Safari"})]

    # Minor 9: Timer phrase inside a reminder subject does not override the reminder.
    assert calls("remind me in 5 minutes to set a 10 minute timer")[0] == [
        ("timer.set", "read", {"seconds": 300, "label": "set a 10 minute timer"})
    ]

    # Additional comment 3: Extra timer phrases in one message are kept in order and explicitly reported.
    multi1 = detect("set a 5 minute timer and a 10 minute timer", APPS)
    assert [(c.tool, c.args) for c in multi1.calls] == [("timer.set", {"seconds": 300})]
    assert multi1.multi_note and "another timer" in multi1.notes[0]
    multi2 = detect("set a timer for 1 minute and a half, set a 10 minute timer", APPS)
    assert [(c.tool, c.args) for c in multi2.calls] == [("timer.set", {"seconds": 90})]
    assert multi2.multi_note and "another timer" in multi2.notes[0]
    assert answer("set a timer for 1 minute and a half, set a 10 minute timer", "en", multi2, {"seconds": 90}) is None

    # Round-2 review fixes:
    # - Comma-separated multi-note reminder defers instead of returning reminder prompt.
    rem_weather = detect("remind me in foo minutes, tell me the weather", APPS)
    assert rem_weather.asks_delay and rem_weather.multi_note
    assert answer("remind me in foo minutes, tell me the weather", "en", rem_weather) is None

    # - Clean reminder stays within its clause and does not swallow later `to <action>`.
    rem_clause = detect("remind me in 5 minutes, I need to open Safari", APPS)
    assert [(c.tool, c.args) for c in rem_clause.calls] == [
        ("timer.set", {"seconds": 300}),
        ("open_app", {"app": "Safari"}),
    ]

    # - Malformed reminder stops at independent action boundaries so Safari is preserved.
    rem_bad_action = detect("remind me in 1 minute and foo seconds, open Safari", APPS)
    assert rem_bad_action.asks_delay and rem_bad_action.delay_subject == ""
    assert [(c.tool, c.args) for c in rem_bad_action.calls] == [("open_app", {"app": "Safari"})]

    # - Unreadable reminder claims `to <subject>` before suffix timers run.
    rem_nested = detect("remind me in foo minutes to set a 10 minute timer", APPS)
    assert rem_nested.calls == [] and rem_nested.asks_delay
    assert rem_nested.delay_subject == "set a 10 minute timer"

    # JayDev-27 review: ordinary words before the duration still set the timer.
    for text, expected_s in (
        ("set the 5-minute timer", 300),
        ("start the 10 minute timer", 600),
        ("set my 10 minute timer", 600),
        ("set a quick 5 minute timer", 300),
        ("start a pomodoro 25 minute timer", 1500),
    ):
        assert calls(text)[0] == [("timer.set", "read", {"seconds": expected_s})], text

    # JayDev-27 review: unreadable `timer for` duration still offers to open an independent app command.
    d_unreadable_open = detect("set a timer for foo minutes and open Safari", APPS)
    assert d_unreadable_open.asks_delay
    assert [(c.tool, c.args) for c in d_unreadable_open.calls] == [("open_app", {"app": "Safari"})]

    # Round-3 review fixes:
    # 1. Reminder subject containing another request defers local standalone confirmation.
    rem_joke = detect("remind me in 5 minutes to call mom and tell me a joke", APPS)
    assert answer("remind me in 5 minutes to call mom and tell me a joke", "en", rem_joke, {"seconds": 300}) is None

    # 2. Connector tail recognizes Hindi/Hinglish fractions like aadha / आधा.
    for frac_tail in ("set a timer for 1 ghanta aur aadha", "1 घंटा और आधा का टाइमर लगा दो"):
        d_frac = detect(frac_tail, APPS)
        assert d_frac.calls == [] and d_frac.asks_delay, frac_tail

    # 3. Unreadable duration parts anywhere after a timer verb are rejected while modifiers stay valid.
    for bad_mid in ("set a 1 minute foo 30 second timer", "set a twentyblarg 5 minute timer"):
        d_mid = detect(bad_mid, APPS)
        assert d_mid.calls == [] and d_mid.asks_delay, bad_mid

    # 4. Reminder span stops at the subject clause boundary so later sentences still run.
    rem_after = detect("remind me in 5 minutes to stretch. Open Safari", APPS)
    assert [(c.tool, c.args) for c in rem_after.calls] == [
        ("timer.set", {"seconds": 300, "label": "stretch"}),
        ("open_app", {"app": "Safari"}),
    ]

    # 5. Unreadable timer-prefix paths preserve an explicit subject from the same clause.
    d_pref_subj = detect("set a timer for 1 minute and foo seconds to boil eggs", APPS)
    assert d_pref_subj.calls == [] and d_pref_subj.asks_delay and d_pref_subj.delay_subject == "boil eggs"
    d_pref_subj2 = detect("set a timer for foo minutes to boil eggs", APPS)
    assert d_pref_subj2.calls == [] and d_pref_subj2.asks_delay and d_pref_subj2.delay_subject == "boil eggs"

    # 6. Following bare timer prefix (`timer for`, `remind me in`) is treated as a separate ignored timer.
    for two_timers, first_s in (
        ("set a timer for 5 minutes, timer for 10 minutes", 300),
        ("set a timer for 1 minute and a half, timer for 10 minutes", 90),
    ):
        d_two = detect(two_timers, APPS)
        assert [(c.tool, c.args) for c in d_two.calls] == [("timer.set", {"seconds": first_s})], two_timers
        assert d_two.multi_note and "another timer" in d_two.notes[0], two_timers

    # Round-3 remaining minor fixes (#1, #7, #8):
    # #1: Question filter applies only to the clause containing the timer trigger.
    assert calls("How are you? Set a 5 minute timer")[0] == [("timer.set", "read", {"seconds": 300})]

    # #7: Reminder without duration arms follow-up (`asks_delay=True`) even when going to the LLM.
    rem_llm = detect("remind me to eat, and tell me a joke", APPS)
    assert rem_llm.calls == [] and rem_llm.asks_delay
    assert answer("remind me to eat, and tell me a joke", "en", rem_llm) is None

    # #8: Oversized pasted messages are bounded on the event loop.
    huge_msg = "hello " * 2000 + "set a 5 minute timer"
    assert detect(huge_msg, APPS).calls == []

    # JayDev-27 #1/#2/#3 follow-up: ordinary leading words, timer labels, and task-first compound reminders.
    for text, expected_s in (
        ("bhai 5 minute ka timer laga do", 300),
        ("tum 5 minute ka timer laga do", 300),
        ("ab 5 minute ka timer laga do", 300),
        ("kya tum 5 minute ka timer laga sakti ho?", 300),
        ("I'd like a 5 minute timer", 300),
        ("let's do a 25 minute timer", 1500),
        ("turn on a 5 minute timer", 300),
        ("another 5 minute timer", 300),
        ("quick 5 minute timer", 300),
    ):
        assert calls(text)[0] == [("timer.set", "read", {"seconds": expected_s})], text
    assert calls("set a 10 minute timer for tea")[0] == [("timer.set", "read", {"seconds": 600, "label": "tea"})]
    assert calls("remind me to stretch in 1 minute 30 seconds")[0] == [
        ("timer.set", "read", {"seconds": 90, "label": "stretch"})
    ]


@pytest.mark.parametrize(
    "phrase",
    [
        "how many minutes are left on my 10 minute timer",
        "how much time does my 10 minute timer have left",
        "when will my 10 minute timer go off",
        "10 minute ka timer kab khatam hoga",
        "10 मिनट के टाइमर में कितना समय है",
    ],
)
def test_timer_questions_never_start_a_new_timer(phrase):
    found = detect(phrase, apps={})
    assert [c.tool for c in found.calls] == ["timer.status"]
    assert found.calls[0].args.get("seconds") == 600


@pytest.mark.parametrize(
    ("phrase", "expected_seconds"),
    [
        ("Set a timer for 10 minutes to check my alarm", 600),
        ("10 minute timer to check my alarm", 600),
        ("Can you set a 5 minute timer?", 300),
    ],
)
def test_set_timer_with_check_or_question_mark_still_sets_timer(phrase, expected_seconds):
    found = detect(phrase, apps={})
    assert [c.tool for c in found.calls] == ["timer.set"]
    assert found.calls[0].args["seconds"] == expected_seconds


def test_timer_change_recognition():
    cases = (
        ("add 5 minutes to the timer", "timer.extend", {"add_seconds": 300}),
        ("extend the pasta timer by 5 minutes", "timer.extend", {"label": "pasta", "add_seconds": 300}),
        ("add 5 minutes to the 10 minute timer", "timer.extend", {"seconds": 600, "add_seconds": 300}),
        ("extend my 10 minute timer by 5 minutes", "timer.extend", {"seconds": 600, "add_seconds": 300}),
        ("timer mein 5 minute aur add karo", "timer.extend", {"add_seconds": 300}),
        ("टाइमर में 5 मिनट और जोड़ दो", "timer.extend", {"add_seconds": 300}),
        ("pause the timer", "timer.pause", {}),
        ("pause the pasta timer", "timer.pause", {"label": "pasta"}),
        ("timer pause karo", "timer.pause", {}),
        ("टाइमर रोक दो", "timer.pause", {}),
        ("resume the timer", "timer.resume", {}),
        ("timer phir chalu karo", "timer.resume", {}),
        ("टाइमर फिर चालू करो", "timer.resume", {}),
        ("pause all timers", "timer.pause", {"all": True}),
    )
    for text, tool, args in cases:
        assert calls(text, timers=1)[0] == [(tool, "read", args)], text
    for text in ("pause the music", "add 5 minutes to my schedule", "don't pause the timer", "timer pause mat karo"):
        assert calls(text, timers=1)[0] == [], text
    found, notes = calls("add time to the timer", timers=1)
    assert found == [] and "how much" in notes[0]


def test_timer_change_reads_which_timer_and_how_much():
    cases = (
        (
            "can you add 5 minutes and 30 seconds to the pasta timer",
            "timer.extend",
            {"label": "pasta", "add_seconds": 330},
        ),
        ("extend the timer 5 minutes", "timer.extend", {"add_seconds": 300}),
        ("10 minute wale timer mein 5 minute jod do", "timer.extend", {"seconds": 600, "add_seconds": 300}),
        ("टाइमर 5 मिनट ब\u095dा दो", "timer.extend", {"add_seconds": 300}),
        ("टाइमर 5 मिनट ब\u0922\u093cा दो", "timer.extend", {"add_seconds": 300}),
        ("10 मिनट वाला टाइमर फिर से शुरू करो", "timer.resume", {"seconds": 600}),
        ("hold the timer", "timer.pause", {}),
    )
    for text, tool, args in cases:
        assert calls(text, timers=1)[0] == [(tool, "read", args)], text
    # The length only names the timer here, or is a new length: ask how much to add, and don't take the next
    # "5 minutes" for a second timer.
    for text in ("extend the timer", "extend my 10 minute timer", "increase my 10 minute timer to 15 minutes"):
        found = detect(text, {}, timers=1)
        assert not found.calls and not found.asks_delay and "how much" in found.notes[0], text


def test_new_timers_are_not_taken_for_changes():
    cases = {
        "add a 10 minute timer": 600,
        "add another 5 minute timer": 300,
        "add a 10 minute timer to check the oven timer": 600,
        "10 minute ka timer chalu karo": 600,
        "10 मिनट का टाइमर चालू करो": 600,
        "hold on, set a timer for 5 minutes": 300,
        "pause the music and set a 10 minute timer": 600,
        "set a timer for 10 minutes to pause the game": 600,
        "set a timer for 10 minutes to add salt": 600,
        "add milk to the list and set a timer for 3 minutes": 180,
        "remind me in 10 minutes to pause the timer": 600,
    }
    for text, seconds in cases.items():
        found = calls(text, timers=1)[0]
        assert [(c[0], c[2]["seconds"]) for c in found] == [("timer.set", seconds)], text
    for text in (
        "timer mat roko",
        "टाइमर मत रोको",
        "टाइमर में 5 मिनट मत जोड़ो",
        "continue the story until the timer rings",
    ):
        assert calls(text, timers=1)[0] == [], text
    assert calls("is the timer paused?", timers=1)[0][0][0] == "timer.status"


def test_hub_timer_pause_resume_and_extend(monkeypatch, assert_valid):
    app, llm = hub_app(monkeypatch, [])
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()

        def ask(message: str):
            ws.send_json(env("text.in", {"text": message}))
            start = len(frames)
            until(ws, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames)
            reqs = [f["payload"] for f in frames[start:] if f["type"] == "tool.request"]
            ress = [f["payload"] for f in frames[start:] if f["type"] == "tool.result"]
            said = " ".join(f["payload"]["text"] for f in frames[start:] if f["type"] == "tts.chunk")
            return reqs, ress, said

        ask("set a 5 minute timer")
        ask("set a 10 minute timer")
        reqs, ress, said = ask("pause the timer")
        assert reqs[0]["tool"] == "timer.pause" and ress[0]["result"]["ambiguous"] is True
        assert "Which one" in said
        assert all(t.paused_remaining is None for t in app.state.hub._timers.values())
        reqs, ress, said = ask("pause my 5 minute timer")
        assert ress[0]["result"]["changed"] == 1 and "Paused" in said
        paused = next(t for t in app.state.hub._timers.values() if t.seconds == 300)
        assert paused.paused_remaining is not None and paused.task is None
        reqs, ress, said = ask("add 2 minutes to my 5 minute timer")
        assert reqs[0]["tool"] == "timer.extend" and ress[0]["result"]["changed"] == 1
        assert 415 < paused.paused_remaining <= 420 and "Added 2 minutes" in said
        reqs, ress, said = ask("resume my 5 minute timer")
        assert ress[0]["result"]["changed"] == 1 and paused.paused_remaining is None
        assert paused.task is not None
        reqs, ress, said = ask("resume my 5 minute timer")
        assert ress[0]["result"]["changed"] == 0 and ress[0]["result"]["wrongState"] is True
        assert "not paused" in said
        running = next(t for t in app.state.hub._timers.values() if t.seconds == 600)
        before, old_task = running.ends_at, running.task
        reqs, ress, said = ask("add 5 minutes to the 10 minute timer")
        assert running.ends_at == before + 300 and running.task is not old_task
        reqs, ress, said = ask("add 24 hours to the 10 minute timer")
        assert ress[0]["result"]["tooLong"] is True and running.ends_at == before + 300 and "24 hours" in said
        ask("pause all timers")
        assert all(t.task is None for t in app.state.hub._timers.values())
        ask("cancel all timers")
        assert not app.state.hub._timers
        assert not llm.requests
    assert_valid(frames)


def test_resumed_timer_rings_once(monkeypatch):
    app, _ = hub_app(monkeypatch, [])
    frames: list[dict] = []
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()

        def ask(message: str):
            ws.send_json(env("text.in", {"text": message}))
            until(ws, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames)

        ask("set a 5 minute timer")
        ask("pause the timer")
        (timer,) = app.state.hub._timers.values()
        timer.paused_remaining = 0.2
        ask("resume the timer")
        until(ws, lambda f: f["type"] == "tts.chunk" and "Time’s up!" in f["payload"]["text"], frames)
        assert not app.state.hub._timers
    assert sum("Time’s up!" in f["payload"].get("text", "") for f in frames if f["type"] == "tts.chunk") == 1


def test_paused_timer_survives_restart_without_ringing(tmp_path, assert_valid):
    from hikari_core.server import create_app

    db_path = tmp_path / "memory.sqlite3"
    timers_file = tmp_path / "timers.json"
    timers_file.write_text(
        '[{"id": "paused-1", "label": "tea", "seconds": 300, "ends_at": 1000.0, "paused_remaining": 120.0}]',
        encoding="utf-8",
    )
    app = create_app(
        Config(engines="auto", memory=True, memory_db=str(db_path)),
        engines=Engines(stt=MockSTT(), llm=Recorder(), tts=MockTTS()),
        warmup=False,
    )
    with TestClient(app):
        restored = app.state.hub._timers["paused-1"]
        assert restored.paused_remaining == 120.0 and restored.task is None
        assert not app.state.hub._missed_timers


def test_restore_timers_skips_damaged_entries_and_invalid_utf8(tmp_path, caplog):
    import json
    import logging
    import time

    from hikari_core.server import create_app

    db_path = tmp_path / "memory.sqlite3"
    timers_file = tmp_path / "timers.json"

    def make_app():
        cfg = Config(engines="auto", memory=True, memory_db=str(db_path))
        return create_app(cfg, engines=Engines(stt=MockSTT(), llm=Recorder(), tts=MockTTS()), warmup=False)

    # 1. Non-UTF-8 bytes must not prevent the core from starting
    timers_file.write_bytes(b"\xff\xfe\x00not-utf8")
    with caplog.at_level(logging.WARNING, logger="hikari.server"):
        with TestClient(make_app()) as client:
            assert not client.app.state.hub._timers
    assert any("failed to load saved timers" in r.message for r in caplog.records)

    # 2. Bad entries (non-numeric, null, bool, non-dict, NaN) are skipped and logged while valid ones restore
    caplog.clear()
    future_end = time.time() + 600
    payload = [
        "not-a-dict",
        {"id": "bad-str", "label": "bad", "seconds": "ten", "ends_at": future_end},
        {"id": "bad-ends", "label": "bad", "seconds": 60, "ends_at": "never"},
        {"id": "bad-none", "label": "bad", "seconds": None, "ends_at": future_end},
        {"id": "bad-bool", "label": "bad", "seconds": True, "ends_at": future_end},
        {"id": "bad-nan", "label": "bad", "seconds": 60, "ends_at": float("nan")},
        {"id": "good-1", "label": "pasta", "seconds": 600, "ends_at": future_end},
    ]
    timers_file.write_text(json.dumps(payload), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="hikari.server"):
        with TestClient(make_app()) as client:
            restored = client.app.state.hub._timers
            assert list(restored.keys()) == ["good-1"]
            assert restored["good-1"].label == "pasta"
    assert any("skipping" in r.message for r in caplog.records)


def _make_fake_dst_tz():
    from datetime import UTC, datetime, timedelta, tzinfo

    class _Zone(tzinfo):
        _STD = timedelta(hours=-5)
        _DST = timedelta(hours=-4)

        def _is_dst_utc(self, utc_dt: datetime) -> bool:
            start = datetime(2026, 3, 8, 7, 0, tzinfo=UTC)  # 02:00 EST -> 03:00 EDT
            end = datetime(2026, 11, 1, 6, 0, tzinfo=UTC)  # 02:00 EDT -> 01:00 EST
            return start <= utc_dt < end

        def utcoffset(self, dt: datetime | None) -> timedelta:
            if dt is None:
                return self._STD
            naive = dt.replace(tzinfo=None)
            # Fall-back ambiguous hour: 2026-11-01 01:00..01:59
            if datetime(2026, 11, 1, 1, 0) <= naive < datetime(2026, 11, 1, 2, 0):
                return self._STD if dt.fold else self._DST
            # Spring-forward gap: 2026-03-08 02:00..02:59 (uses pre-gap STD offset for fold=0)
            if datetime(2026, 3, 8, 2, 0) <= naive < datetime(2026, 3, 8, 3, 0):
                return self._DST if dt.fold else self._STD
            if datetime(2026, 3, 8, 3, 0) <= naive < datetime(2026, 11, 1, 1, 0):
                return self._DST
            return self._STD

        def dst(self, dt: datetime | None) -> timedelta:
            return timedelta(hours=1) if self.utcoffset(dt) == self._DST else timedelta(0)

        def tzname(self, dt: datetime | None) -> str:
            return "EDT" if self.utcoffset(dt) == self._DST else "EST"

        def fromutc(self, dt: datetime) -> datetime:
            utc_naive = dt.replace(tzinfo=UTC)
            if self._is_dst_utc(utc_naive):
                local = (utc_naive + self._DST).replace(tzinfo=self, fold=0)
                return local
            local = (utc_naive + self._STD).replace(tzinfo=self)
            # Mark second occurrence of 2026-11-01 01:00..01:59 with fold=1
            naive = local.replace(tzinfo=None)
            if datetime(2026, 11, 1, 1, 0) <= naive < datetime(2026, 11, 1, 2, 0):
                return local.replace(fold=1)
            return local

    return _Zone()


def test_clock_time_reminders_multilingual():
    from datetime import datetime, timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    # 2026-12-30 06:00:00 IST
    now = datetime(2026, 12, 30, 6, 0, 0, tzinfo=ist)

    cases = (
        ("set an alarm for 7 am", datetime(2026, 12, 30, 7, 0, tzinfo=ist), "7 AM", None),
        ("remind me at 5 pm to call Mom", datetime(2026, 12, 30, 17, 0, tzinfo=ist), "5 PM", "call Mom"),
        ("remind me to call Mom at 5 pm", datetime(2026, 12, 30, 17, 0, tzinfo=ist), "5 PM", "call Mom"),
        ("set an alarm for 17:30", datetime(2026, 12, 30, 17, 30, tzinfo=ist), "5:30 PM", None),
        ("set an alarm for half past six", datetime(2026, 12, 30, 6, 30, tzinfo=ist), "6:30 AM", None),
        ("set an alarm for quarter to 7", datetime(2026, 12, 30, 6, 45, tzinfo=ist), "6:45 AM", None),
        ("set an alarm for 7:30 a.m.", datetime(2026, 12, 30, 7, 30, tzinfo=ist), "7:30 AM", None),
        ("remind me at noon to eat lunch", datetime(2026, 12, 30, 12, 0, tzinfo=ist), "12 PM", "eat lunch"),
        ("remind me at midnight to check server", datetime(2026, 12, 31, 0, 0, tzinfo=ist), "12 AM", "check server"),
        ("shaam 5 baje alarm laga do", datetime(2026, 12, 30, 17, 0, tzinfo=ist), "5 PM", None),
        ("shaam 5 baje call mom yaad dila dena", datetime(2026, 12, 30, 17, 0, tzinfo=ist), "5 PM", "call mom"),
        ("सुबह 7 बजे का अलार्म लगा दो", datetime(2026, 12, 30, 7, 0, tzinfo=ist), "7 AM", None),
        (
            "शाम 5 बजे मम्मी को कॉल करने की याद दिला देना",
            datetime(2026, 12, 30, 17, 0, tzinfo=ist),
            "5 PM",
            "मम्मी को कॉल करने",
        ),
        ("साढ़े सात बजे का अलार्म लगा दो", datetime(2026, 12, 30, 7, 30, tzinfo=ist), "7:30 AM", None),
        ("पौने सात बजे का अलार्म लगा दो", datetime(2026, 12, 30, 6, 45, tzinfo=ist), "6:45 AM", None),
        ("सवा छह बजे का अलार्म लगा दो", datetime(2026, 12, 30, 6, 15, tzinfo=ist), "6:15 AM", None),
        ("डेढ़ बजे का अलार्म लगा दो", datetime(2026, 12, 30, 13, 30, tzinfo=ist), "1:30 PM", None),
        ("ढाई बजे का अलार्म लगा दो", datetime(2026, 12, 30, 14, 30, tzinfo=ist), "2:30 PM", None),
        ("5 बजकर 30 मिनट का अलार्म लगा दो", datetime(2026, 12, 30, 17, 30, tzinfo=ist), "5:30 PM", None),
        ("7 बजे का अलार्म लगा दो", datetime(2026, 12, 30, 7, 0, tzinfo=ist), "7 AM", None),
        ("set an alarm for 7:30 am", datetime(2026, 12, 30, 7, 30, tzinfo=ist), "7:30 AM", None),
    )
    for text, expected_dt, expected_at, expected_label in cases:
        d = detect(text, APPS, now=now)
        assert len(d.calls) == 1, f"{text!r} -> {d}"
        call = d.calls[0]
        assert call.tool == "timer.set" and call.tier == "read", text
        assert call.args["at"] == expected_at, text
        assert call.args["ends_at"] == expected_dt.timestamp(), text
        assert call.args["seconds"] == int(round(expected_dt.timestamp() - now.timestamp())), text
        assert call.args.get("label") == expected_label, text
        assert not d.asks_delay and not d.too_long, text


def test_clock_time_passed_today_ambiguous_and_24h_cap():
    from datetime import datetime, timedelta, timezone

    from hikari_core.local_answers import answer

    ist = timezone(timedelta(hours=5, minutes=30))

    # Passed today rolls over to tomorrow
    now_9 = datetime(2026, 12, 30, 9, 0, 0, tzinfo=ist)
    d = detect("set an alarm for 7 am", APPS, now=now_9)
    assert d.calls[0].args["seconds"] == 22 * 3600
    assert d.calls[0].args["ends_at"] == datetime(2026, 12, 31, 7, 0, tzinfo=ist).timestamp()

    # Ambiguous bare hour "at 7" picks the next upcoming 7 o'clock and states AM/PM
    for now_dt, expected_s, expected_at in (
        (datetime(2026, 12, 30, 6, 0, tzinfo=ist), 3600, "7 AM"),
        (datetime(2026, 12, 30, 10, 0, tzinfo=ist), 9 * 3600, "7 PM"),
        (datetime(2026, 12, 30, 20, 0, tzinfo=ist), 11 * 3600, "7 AM"),
        (datetime(2026, 12, 30, 7, 0, tzinfo=ist), 12 * 3600, "7 PM"),
    ):
        d = detect("set an alarm for 7", APPS, now=now_dt)
        assert d.calls[0].args["seconds"] == expected_s
        assert d.calls[0].args["at"] == expected_at
        reply = answer("set an alarm for 7", "en", d, {"seconds": expected_s}, now=now_dt)
        assert reply == f"Alarm set for {expected_at}."

    # Exact tie with explicit AM rolls forward 24h
    now_7 = datetime(2026, 12, 30, 7, 0, tzinfo=ist)
    d_tie = detect("set an alarm for 7 am", APPS, now=now_7)
    assert d_tie.calls[0].args["seconds"] == 86400

    # 24-hour cap: >24h says so and does not guess
    now_10 = datetime(2026, 12, 30, 10, 0, tzinfo=ist)
    for far in (
        "set an alarm for tomorrow at 5 pm",
        "remind me day after tomorrow at 5 pm to call Mom",
        "parso subah 7 baje alarm laga do",
        "set an alarm for next Monday at 7 am",
    ):
        d_far = detect(far, APPS, now=now_10)
        assert d_far.calls == [] and d_far.too_long and not d_far.asks_delay, far
        reply = answer(far, "en", d_far, now=now_10)
        assert reply is not None and "24 hours" in reply, far

    # Tomorrow within 24 hours is allowed
    now_22 = datetime(2026, 12, 30, 22, 0, tzinfo=ist)
    d_tmrw = detect("set an alarm for tomorrow at 7 am", APPS, now=now_22)
    assert len(d_tmrw.calls) == 1 and d_tmrw.calls[0].args["seconds"] == 9 * 3600


def test_clock_time_non_triggers_and_invalid():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 30, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))

    for text in (
        "the meeting is at 5 pm",
        "what happened at 7 am?",
        "I woke up at 7 am",
        "don't set an alarm for 7 am",
        "सुबह 7 बजे का अलार्म मत लगाओ",
        "कल शाम 5 बजे मीटिंग है",
    ):
        d = detect(text, APPS, now=now)
        assert d.calls == [] and d.notes == [] and not d.asks_delay, text

    assert detect("when is my 7 am alarm?", APPS, timers=1, now=now).calls[0].tool == "timer.status"
    assert detect("cancel my 7 am alarm", APPS, timers=1, now=now).calls[0].tool == "timer.cancel"

    for bad in (
        "set an alarm for 25:00",
        "set an alarm for 13 pm",
        "set an alarm for 0 am",
        "set an alarm for 7:99",
    ):
        d_bad = detect(bad, APPS, now=now)
        assert d_bad.calls == [] and d_bad.asks_delay, bad


def test_clock_time_dst_transitions():
    from datetime import datetime

    tz = _make_fake_dst_tz()

    # Spring-forward night (2026-03-08: 02:00 -> 03:00): 23:00 EST to 07:00 EDT is 7 hours, not 8.
    spring_eve = datetime(2026, 3, 7, 23, 0, tzinfo=tz)
    d_spring = detect("set an alarm for 7 am", APPS, now=spring_eve)
    assert d_spring.calls[0].args["seconds"] == 7 * 3600
    assert d_spring.timer_at.hour == 7 and d_spring.timer_at.minute == 0

    # Fall-back night (2026-11-01: 02:00 -> 01:00): 23:00 EDT to 07:00 EST is 9 hours, not 8.
    fall_eve = datetime(2026, 10, 31, 23, 0, tzinfo=tz)
    d_fall = detect("set an alarm for 7 am", APPS, now=fall_eve)
    assert d_fall.calls[0].args["seconds"] == 9 * 3600
    assert d_fall.timer_at.hour == 7 and d_fall.timer_at.minute == 0

    # Non-existent spring-forward time (02:30 AM) snaps forward to 03:00 EDT.
    before_gap = datetime(2026, 3, 8, 1, 30, tzinfo=tz)
    d_gap = detect("set an alarm for 2:30 am", APPS, now=before_gap)
    assert d_gap.calls[0].args["seconds"] == 1800
    assert (d_gap.timer_at.hour, d_gap.timer_at.minute) == (3, 0)

    # Repeated fall-back time (01:30 AM): picks fold=0 before it, fold=1 between the two occurrences.
    before_fold = datetime(2026, 11, 1, 1, 0, tzinfo=tz, fold=0)
    d_f0 = detect("set an alarm for 1:30 am", APPS, now=before_fold)
    assert d_f0.calls[0].args["seconds"] == 1800 and d_f0.timer_at.fold == 0

    between_fold = datetime(2026, 11, 1, 1, 45, tzinfo=tz, fold=0)
    d_f1 = detect("set an alarm for 1:30 am", APPS, now=between_fold)
    assert d_f1.calls[0].args["seconds"] == 2700 and d_f1.timer_at.fold == 1

    # Also exercise real IANA ZoneInfo when installed (Ubuntu CI / macOS).
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        ny = ZoneInfo("America/New_York")
        ny_spring = detect("set an alarm for 7 am", APPS, now=datetime(2026, 3, 7, 23, 0, tzinfo=ny))
        assert ny_spring.calls[0].args["seconds"] == 7 * 3600
        ny_fall = detect("set an alarm for 7 am", APPS, now=datetime(2026, 10, 31, 23, 0, tzinfo=ny))
        assert ny_fall.calls[0].args["seconds"] == 9 * 3600
    except (ImportError, ZoneInfoNotFoundError):
        pass


def test_clock_time_local_answers():
    from datetime import datetime, timedelta, timezone

    from hikari_core.local_answers import answer

    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 12, 30, 10, 0, tzinfo=ist)

    d_rem = detect("remind me at 5 pm to call Mom", APPS, now=now)
    assert answer(
        "remind me at 5 pm to call Mom", "en", d_rem, {"seconds": d_rem.calls[0].args["seconds"]}, now=now
    ) == ("I'll remind you at 5 PM to call Mom.")
    d_alarm = detect("set an alarm for 7 am", APPS, now=now)
    assert answer("set an alarm for 7 am", "en", d_alarm, {"seconds": d_alarm.calls[0].args["seconds"]}, now=now) == (
        "Alarm set for 7 AM."
    )
    d_hi = detect("शाम 5 बजे मम्मी को कॉल करने की याद दिला देना", APPS, now=now)
    hi_reply = answer(
        "शाम 5 बजे मम्मी को कॉल करने की याद दिला देना",
        "hi",
        d_hi,
        {"seconds": d_hi.calls[0].args["seconds"]},
        now=now,
    )
    assert hi_reply is not None and "शाम 5 बजे" in hi_reply and "मम्मी को कॉल करने" in hi_reply

    d_mix = detect("shaam 5 baje call mom yaad dila dena", APPS, now=now)
    mix_reply = answer(
        "shaam 5 baje call mom yaad dila dena",
        "hinglish",
        d_mix,
        {"seconds": d_mix.calls[0].args["seconds"]},
        now=now,
    )
    assert mix_reply is not None and "5 PM" in mix_reply and "call mom" in mix_reply


def test_clock_time_edge_regressions():
    from datetime import datetime, timedelta, timezone

    from hikari_core.tools import countdown_reply

    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 12, 30, 6, 0, 0, tzinfo=ist)

    # Hindi fractional duration must stay a countdown, never parsed as a clock time.
    d_dur = detect("डेढ़ घंटे बाद मुझे याद दिला देना", APPS, now=now)
    assert len(d_dur.calls) == 1 and d_dur.calls[0].args["seconds"] == 5400
    assert d_dur.timer_at is None and "at" not in d_dur.calls[0].args

    # Alarm followed by an independent app command runs both.
    d_both = detect("set an alarm for 7 am and open Safari", APPS, now=now)
    assert [(c.tool, c.args.get("at") or c.args.get("app")) for c in d_both.calls] == [
        ("timer.set", "7 AM"),
        ("open_app", "Safari"),
    ]
    d_gym_both = detect("set an alarm for 7 am for gym and open Safari", APPS, now=now)
    assert [(c.tool, c.args.get("label") or c.args.get("app")) for c in d_gym_both.calls] == [
        ("timer.set", "gym"),
        ("open_app", "Safari"),
    ]

    # App verb inside reminder label does not open the app right now.
    d_lbl = detect("remind me at 5 pm to open Safari", APPS, now=now)
    assert [(c.tool, c.args.get("at"), c.args.get("label")) for c in d_lbl.calls] == [
        ("timer.set", "5 PM", "open Safari")
    ]

    # Polite question mentioning "alarm" inside a reminder sets the reminder, not timer.status.
    d_q = detect("Can you remind me at 5 pm to check my alarm?", APPS, timers=1, now=now)
    assert [(c.tool, c.args.get("at"), c.args.get("label")) for c in d_q.calls] == [
        ("timer.set", "5 PM", "check my alarm")
    ]

    # Standalone clock-time follow-ups resolve via countdown_reply + detect.
    follow_en = countdown_reply("at 5 pm")
    assert follow_en is not None
    d_f_en = detect(follow_en, APPS, now=now)
    assert len(d_f_en.calls) == 1 and d_f_en.calls[0].args["at"] == "5 PM"

    follow_hi = countdown_reply("सुबह 7 बजे")
    assert follow_hi is not None
    d_f_hi = detect(follow_hi, APPS, now=now)
    assert len(d_f_hi.calls) == 1 and d_f_hi.calls[0].args["at"] == "7 AM"


def test_hub_clock_time_reminder_survives_restart(tmp_path, monkeypatch, assert_valid):
    from datetime import datetime, timedelta, timezone

    import hikari_core.server as server
    from hikari_core.server import create_app

    db_path = tmp_path / "memory.sqlite3"
    timers_file = tmp_path / "timers.json"
    tz = timezone(timedelta(hours=5, minutes=30))
    clock = [datetime(2026, 12, 30, 16, 59, 58, tzinfo=tz)]

    def fake_now():
        return clock[0]

    monkeypatch.setattr(server.Hub, "_now", staticmethod(fake_now))

    def make_app():
        return create_app(
            Config(engines="auto", memory=True, memory_db=str(db_path)),
            engines=Engines(stt=MockSTT(), llm=Recorder(), tts=MockTTS()),
            warmup=False,
        )

    app1 = make_app()
    frames1: list[dict] = []
    with TestClient(app1) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        ws.send_json(env("text.in", {"text": "remind me at 5 pm to call Mom"}))
        req = until(ws, lambda f: f["type"] == "tool.request", frames1)["payload"]
        res = until(ws, lambda f: f["type"] == "tool.result", frames1)["payload"]
        until(ws, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") == "complete", frames1)
        assert req["tool"] == "timer.set" and req["args"]["at"] == "5 PM"
        assert res["ok"] and res["result"]["at"] == "5 PM"
        assert timers_file.exists()
    said1 = " ".join(f["payload"]["text"] for f in frames1 if f["type"] == "tts.chunk")
    assert "I'll remind you at 5 PM to call Mom." in said1
    assert_valid(frames1)

    # Step clock right past 5 PM before the second app restores timers (no setup race).
    clock[0] = datetime(2026, 12, 30, 17, 0, 5, tzinfo=tz)
    app2 = make_app()
    frames2: list[dict] = []
    with TestClient(app2) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()
        until(ws, lambda f: f["type"] == "turn.start", frames2)
        until(ws, lambda f: f["type"] == "tts.end", frames2)
    said2 = " ".join(f["payload"]["text"] for f in frames2 if f["type"] == "tts.chunk")
    assert "5 PM" in said2 and "call Mom" in said2
    assert not app2.state.hub._timers
    assert_valid(frames2)


def test_clock_time_review_fixes(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    import hikari_core.server as server
    from hikari_core.local_answers import answer
    from hikari_core.server import create_app
    from hikari_core.tools import local_timezone

    tz = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 12, 30, 6, 0, tzinfo=tz)

    # Past-tense Hindi/Hinglish must NOT create a reminder.
    for past in (
        "usne mujhe 5 baje yaad dilaya",
        "उसने मुझे 5 बजे याद दिलाया",
        "usne mujhe 5 baje yaad dila diya",
        "उसने मुझे 5 बजे याद दिला दिया",
        "5 minute baad usne yaad dilaya",
    ):
        assert detect(past, APPS, now=now).calls == [], past

    # "today" time already passed is distinct from >24h too_long.
    d_past = detect("set an alarm for 5 am today", APPS, now=now)
    assert not d_past.calls and d_past.already_passed and not d_past.too_long
    reply_past = answer("set an alarm for 5 am today", "en", d_past, now=now)
    assert reply_past is not None and "already passed" in reply_past.lower()

    # Independent action after task-first clock reminder runs both.
    for phrase in (
        "remind me to call Mom at 5 pm and open Safari",
        "set a reminder to call Mom at 5 pm and open Safari",
    ):
        d = detect(phrase, APPS, now=now)
        assert [(c.tool, c.args.get("at") or c.args.get("app")) for c in d.calls] == [
            ("timer.set", "5 PM"),
            ("open_app", "Safari"),
        ], phrase

    # Nested alarm phrase inside a countdown reminder keeps the countdown and label.
    for phrase in (
        "remind me in 5 minutes to set an alarm for 7 am",
        "remind me to set an alarm for 7 am in 5 minutes",
    ):
        d = detect(phrase, APPS, now=now)
        assert len(d.calls) == 1 and d.calls[0].tool == "timer.set", phrase
        assert d.calls[0].args["seconds"] == 300 and "at" not in d.calls[0].args, phrase
        assert d.calls[0].args.get("label") == "set an alarm for 7 am", phrase

    # Rule-aware local timezone from TZ preserves DST rules when tzdata is available.
    monkeypatch.setenv("TZ", "America/New_York")
    try:
        ny = ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        ny = None
    if ny is not None:
        got_tz = local_timezone()
        assert getattr(got_tz, "key", None) == "America/New_York"

    # Address clock-time alarms by saved time, and refresh `at` on extend/resume.
    clock = [datetime(2026, 12, 30, 15, 0, tzinfo=tz)]
    monkeypatch.setattr(server.Hub, "_now", staticmethod(lambda: clock[0]))
    db_path = tmp_path / "review.sqlite3"
    app = create_app(
        Config(engines="auto", memory=True, memory_db=str(db_path)),
        engines=Engines(stt=MockSTT(), llm=Recorder(), tts=MockTTS()),
        warmup=False,
    )
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json(env("hello", {"role": "ui", "protocolVersion": PROTOCOL_VERSION}))
        ws.receive_json()

        def send(msg: str) -> list[dict]:
            frames: list[dict] = []
            ws.send_json(env("text.in", {"text": msg}))
            # The last answer may still be wrapping up when this arrives; its "barge_in" end isn't this one's.
            until(ws, lambda f: f["type"] == "tts.end" and f["payload"].get("reason") != "barge_in", frames)
            return frames

        send("set an alarm for 5 pm")
        f_status = send("is my 5 pm alarm set?")
        res_status = next(f["payload"]["result"] for f in f_status if f["type"] == "tool.result")
        assert res_status["matched"] == 1 and res_status["timers"][0]["at"] == "5 PM"

        f_ext = send("add 10 minutes to my 5 pm alarm")
        res_ext = next(f["payload"]["result"] for f in f_ext if f["type"] == "tool.result")
        assert res_ext["changed"] == 1 and res_ext["timers"][0]["at"] == "5:10 PM"

        f_pause = send("pause my 5:10 pm alarm")
        res_pause = next(f["payload"]["result"] for f in f_pause if f["type"] == "tool.result")
        assert res_pause["changed"] == 1 and res_pause["timers"][0]["at"] == "5:10 PM"

        clock[0] = datetime(2026, 12, 30, 15, 15, tzinfo=tz)
        f_resume = send("resume my 5:10 pm alarm")
        res_resume = next(f["payload"]["result"] for f in f_resume if f["type"] == "tool.result")
        assert res_resume["changed"] == 1 and res_resume["timers"][0]["at"] == "5:25 PM"

        f_cancel = send("cancel my 5:25 pm alarm")
        res_cancel = next(f["payload"]["result"] for f in f_cancel if f["type"] == "tool.result")
        assert res_cancel["cancelled"] == 1

    # Missed clock-time reminder note uses saved `at`, not raw duration.
    hub = app.state.hub
    assert "5 PM reminder (call Mom)" in hub._timer_desc({"seconds": 7200, "at": "5 PM", "label": "call Mom"})
    assert "2-hour timer" in hub._timer_desc({"seconds": 7200})


def test_clock_time_followup_review_edge_cases():
    from datetime import datetime, timedelta, timezone

    tz = timezone(timedelta(hours=5, minutes=30))
    now_3pm = datetime(2026, 12, 30, 15, 0, tzinfo=tz)

    # Additional past-tense Hindi/Hinglish reminder and alarm creation statements must not fire.
    for past in (
        "usne mujhe 5 baje yaad dila di",
        "उसने मुझे 5 बजे याद दिला दिए",
        "उसने 5 बजे का अलार्म लगा दिया",
        "usne 5 baje ka alarm set kiya",
    ):
        assert detect(past, APPS, now=now_3pm).calls == [], past

    # AM/PM applied before subtracting minutes across 12.
    d_q12pm = detect("set an alarm for quarter to 12 pm", APPS, now=now_3pm)
    assert len(d_q12pm.calls) == 1 and d_q12pm.calls[0].args["at"] == "11:45 AM"
    d_15_12am = detect("set an alarm for 15 to 12 am", APPS, now=now_3pm)
    assert len(d_15_12am.calls) == 1 and d_15_12am.calls[0].args["at"] == "11:45 PM"

    # Spoken minutes without AM/PM must not be silently dropped.
    for phrase in ("set an alarm for seven thirty", "set an alarm for 7 30"):
        d = detect(phrase, APPS, now=now_3pm)
        assert len(d.calls) == 1 and d.calls[0].args["at"] == "7:30 PM", phrase

    # Tonight/aaj raat after midnight resolves to upcoming night (next calendar date).
    for phrase, expected_at in (
        ("set an alarm for 12 tonight", "12 AM"),
        ("aaj raat 12 baje ka alarm lagao", "12 AM"),
        ("आज रात 1 बजे का अलार्म लगाओ", "1 AM"),
    ):
        d = detect(phrase, APPS, now=now_3pm)
        assert len(d.calls) == 1 and d.calls[0].args["at"] == expected_at, phrase

    # Bare clock hours work in selectors; duration units and clock text inside task labels stay separate.
    for phrase in ("cancel the 7 alarm", "cancel my alarm at 7", "cancel my alarm for 7"):
        d = detect(phrase, APPS, timers=1, now=now_3pm)
        assert len(d.calls) == 1 and d.calls[0].tool == "timer.cancel", phrase
        assert d.calls[0].args.get("at") == "7" and "label" not in d.calls[0].args, phrase

    d_dur = detect("cancel the 7 minute timer", APPS, timers=1, now=now_3pm)
    assert d_dur.calls[0].args.get("seconds") == 420 and "at" not in d_dur.calls[0].args

    d_task = detect("cancel my timer to attend the 7 am meeting", APPS, timers=1, now=now_3pm)
    assert d_task.calls[0].tool == "timer.cancel"
    assert "at" not in d_task.calls[0].args
    assert d_task.calls[0].args.get("label") == "attend the 7 am meeting"


def test_two_clock_times_in_one_request_ask_instead_of_dropping_one():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 31, 15, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    for phrase in (
        "set an alarm for 7 am and another for 8 am",
        "set an alarm for 7 and 8 am",
        "set an alarm for 7 am, 8 am",
        "set a 7 am and 8 am alarm",
        "remind me at 5 and 6 pm to stretch",
        "7 aur 8 baje ka alarm laga do",
        "सुबह 7 और 8 बजे का अलार्म लगा दो",
    ):
        d = detect(phrase, APPS, now=now)
        assert d.calls == [] and d.notes, phrase

    # One time next to something else is still one alarm.
    for phrase, at in (
        ("set an alarm for 7 am and open Safari", "7 AM"),
        ("set an alarm for 7 am and call Mom at 8", "7 AM"),
        ("remind me at 5 pm to call Mom and Dad", "5 PM"),
        ("5 baje mummy ko call karo aur 8 baje ka alarm laga do", "8 PM"),
    ):
        d = detect(phrase, APPS, now=now)
        assert [c.args["at"] for c in d.calls if c.tool == "timer.set"] == [at], phrase
