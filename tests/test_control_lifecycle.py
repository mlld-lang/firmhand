"""Shared web/ACP lifecycle, with an offline streaming transport."""
import base64
import threading

import pytest

from fakes import make_session, say
from firmhand import control
from firmhand.runtime import providers


@pytest.fixture
def controller(tmp_path):
    directory = make_session(tmp_path, "https://example.invalid/v1", auth="none", project_instructions=False)
    client = control.Controller(directory, tmp_path / "work")
    try:
        yield client
    finally:
        client.closed = True
        client.agent.close()


def test_failed_request_returns_both_queues_without_replaying_steering(controller, monkeypatch):
    sent = []
    png = b"\x89PNG\r\n\x1a\nsteering"

    def send(host, *_):
        sent.append(str(host.items))
        if len(sent) == 1:
            controller.send("later", mode="queue")
            controller.send("change course", [("screen.png", png)])
            raise providers.HTTPStatusError(400, "bad setting")
        return {"status": "completed", "output": [say("ok")]}

    monkeypatch.setattr(controller.agent.provider, "send", send)
    for text in ("first", "fresh"):
        assert controller.send(text) == "started"
        controller.worker.join(15)
        assert not controller.busy and not controller.state()["queued_messages"]
    assert len(sent) == 2 and "fresh" in sent[1]
    assert "change course" not in sent[1] and "later" not in sent[1] and "input_image" not in sent[1]
    returned, = [event for event in controller.buffer if event["type"] == "returned"]
    assert returned["texts"] == ["later", "change course"]
    image, = returned["images"]
    assert image["name"] == "screen.png" and base64.b64decode(image["data"]) == png


def test_uncertain_steer_is_not_returned_with_identical_unsent_draft(controller):
    controller.busy = True
    controller.send("same")
    controller.send("same")
    first, second = controller.state()["queued_messages"]
    client = controller.agent
    client.uncertain_steers([client._inbox[0]])
    event = controller.buffer[-1]
    assert event["type"] == "steering_uncertain" and event["queue_id"] == first["id"]
    assert controller.state()["queued_messages"] == [second]
    assert [row.queue_id for row in client.take_queued()] == [second["id"]]


def test_duplicate_steers_withdraw_and_acknowledge_by_id(controller):

    controller.busy = True
    controller.send("same", [("one.png", b"\x89PNG\r\n\x1a\none")])
    controller.send("same", [("two.png", b"\x89PNG\r\n\x1a\ntwo")])
    first, second = controller.state()["queued_messages"]
    controller.unqueue("", first["id"])
    with pytest.raises(control.ControlError):
        controller.unqueue("same", first["id"])
    controller.agent.stage_stream()
    event = controller.buffer[-1]
    assert event["queue_id"] == second["id"] and len(event["pictures"]) == 1
    assert (controller.dir / "images" / event["pictures"][0]).read_bytes().endswith(b"two")
    assert not controller.waiting


def test_live_receipt_does_not_claim_an_identical_neighbor(controller):
    controller.busy = True
    sent = []
    controller.agent._steer = sent.append
    controller.send("same")
    controller.send("same")
    first, second = controller.state()["queued_messages"]
    controller.agent.steered([sent[1]])
    assert controller.buffer[-1]["queue_id"] == second["id"]
    assert controller.state()["queued_messages"] == [first]
    assert controller.agent.take_queued() == [sent[0]]


def test_success_drains_steering_before_separate_turns(controller, monkeypatch):
    controller.busy = True
    controller.send("queued", mode="queue")
    controller.send("steer")
    queued, steer = controller.state()["queued_messages"]
    turns = []

    def turn(text, images):
        turns.append(text)
        return True

    monkeypatch.setattr(controller, "turn", turn)
    controller.work("first", [])
    assert turns == ["first", "steer", "queued"]
    ids = [ev["queue_id"] for ev in controller.buffer if ev["type"] == "user"]
    assert ids == [steer["id"], queued["id"]]
    assert not controller.busy and not controller.waiting


def test_stop_wins_over_late_success_and_never_repeats_cancel(controller, monkeypatch):
    cancellations = []
    monkeypatch.setattr(controller.agent, "cancel", lambda: cancellations.append(True))

    def turn(text, images):
        assert text == "start"
        controller.send("draft")
        controller.interrupt()
        controller.interrupt()
        assert controller.stopping
        with pytest.raises(control.ControlError):
            controller.send("late")
        return True

    monkeypatch.setattr(controller, "turn", turn)
    controller.busy = True
    controller.work("start", [])
    assert cancellations == [True]
    assert not controller.busy and not controller.stopping and not controller.agent.take_pending()
    assert [e["texts"] for e in controller.buffer if e["type"] == "returned"] == [["draft"]]


def test_late_shell_cannot_leak_after_failed_turn(controller, monkeypatch):
    controller.busy = True
    entered, release = threading.Event(), threading.Event()

    def run(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return 0, "obsolete"

    monkeypatch.setattr(control.inputs, "run_shell", run)
    monkeypatch.setattr(controller, "turn", lambda *_: False)
    worker = threading.Thread(target=controller.shell, args=("example",))
    worker.start()
    try:
        assert entered.wait(5)
        controller.work("start", [])
        controller.busy = True
    finally:
        release.set()
        worker.join(5)
    assert controller.buffer[-1]["type"] == "shell" and not controller.buffer[-1]["shared"]
    assert not controller.agent.take_pending()


def test_setting_conversion_reserves_session_without_holding_inbox(controller, monkeypatch):
    controller.busy = True
    controller.configure("progress_updates", True)
    controller.configure("model", "new-model")
    entered, release = threading.Event(), threading.Event()
    changes = []

    def configure(key, value):
        changes.append(key)
        if key == "model":
            entered.set()
            assert release.wait(5)

    monkeypatch.setattr(controller, "turn", lambda *_: True)
    monkeypatch.setattr(controller, "_write_setting", configure)
    worker = threading.Thread(target=controller.work, args=("start", []))
    worker.start()
    try:
        assert entered.wait(5)
        assert controller.lock.acquire(timeout=1)
        try:
            assert controller.busy
            controller.configure("next_question", True)
            with pytest.raises(control.ControlError):
                controller.send("racing prompt")
        finally:
            controller.lock.release()
    finally:
        release.set()
        worker.join(5)
    assert changes == ["model", "progress_updates", "next_question"]
    assert not controller.busy and not controller.pending


def test_acp_never_accepts_a_busy_followup(tmp_path):
    directory = make_session(tmp_path, "https://example.invalid/v1", auth="none")
    client = control.Controller(directory, tmp_path / "work", client="acp")
    try:
        client.busy = True
        for mode in ("steer", "queue"):
            with pytest.raises(control.ControlError):
                client.send("another prompt", mode=mode)
        assert not client.waiting and not client.agent.take_pending()
    finally:
        client.closed = True
        client.agent.close()


def test_refuse_a_plan_that_could_resubmit_after_failure(monkeypatch):
    import copy
    from firmhand.host import stream

    rules = copy.deepcopy(stream.stream_lifecycle("web"))
    rules["states"]["busy"]["after"]["failed"]["follow"] = ["steer"]
    monkeypatch.setattr(stream.History, "pure", lambda *args, **kwargs: rules)
    with pytest.raises(stream.HistoryError, match="lifecycle"):
        stream.stream_lifecycle.__wrapped__("web")


@pytest.mark.parametrize("sent", [False, True])
def test_web_stop_returns_only_known_unsent_before_or_during_dispatch(tmp_path, monkeypatch, sent):
    from contextlib import closing
    from fakes import FakeResponses
    from firmhand import session

    def cancel(*args):
        owner.interrupt()
        if not sent:
            owner.agent._check_cancel()
        return [say("lost reply")]

    with closing(FakeResponses(([cancel] if sent else []) + [[say("fresh answer")]])) as srv:
        cfg = dict(auth="none", model="local", api_base=srv.url, provider="openai-responses")
        folder = session.create(tmp_path, interactive=True, web=True, overrides=cfg)
        owner = control.Controller(folder, tmp_path)
        with closing(owner.agent):
            if not sent:
                monkeypatch.setattr(owner.agent, "_send_once", cancel)
            png = b"\x89PNG\r\n\x1a\nprivate"
            assert owner.send("original", [("screen.png", png)]) == "started"
            owner.worker.join(15)
            assert not owner.busy and len(srv.requests) == int(sent)
            stopped, = [event for event in owner.buffer if event["type"] == "turn_end"]
            assert owner.outcome == owner.application_snapshot()["final"]
            assert owner.outcome["status"] == "stopped" and owner.outcome["reason"] == "interrupted"
            assert stopped["not_sent"] == stopped["give_back"] == ([] if sent else ["original"])
            assert any(event["type"] == "input_uncertain" for event in owner.buffer) == sent
            prior = owner.recovered_inputs()
            assert bool(prior["uncertain"]) == sent and not owner.state()["queued_messages"]
            if not sent:
                row, = prior["drafts"]
                assert [row["id"]] == stopped["draft_ids"]
                assert base64.b64decode(row["images"][0]["data"]) == png
        other = control.Controller(folder, tmp_path, client="acp")
        with closing(other.agent):
            assert other.recovered_inputs() is None
        fresh = control.Controller(folder, tmp_path)
        with closing(fresh.agent):
            assert fresh.recovered_inputs() == prior and not fresh.agent.items
            assert fresh.send("new submission") == "started"
            fresh.worker.join(15)
            assert not fresh.busy and len(srv.requests) == int(sent) + 1
            idle = fresh.buffer[-1]
            assert idle["type"] == "idle" and fresh.suggestion_turn
            assert idle["state"]["suggestion_turn"] == fresh.suggestion_turn
            latest = str(srv.requests[-1]["input"])
            assert "new submission" in latest and "original" not in latest and "input_image" not in latest


@pytest.mark.parametrize("client", ["web", "acp"])
def test_missing_final_ack_cannot_publish_success_or_repeat_input(tmp_path, client, monkeypatch):
    from contextlib import closing
    from fakes import FakeResponses
    from firmhand import session
    from firmhand.host.history import History, HistoryError

    write = History.record

    def lose_reply(history, rows):
        write(history, rows)
        if any(row.get("data", {}).get("kind") == "final" for row in rows):
            raise HistoryError("lost final acknowledgement")

    with closing(FakeResponses([[say("done")]])) as server:
        cfg = dict(auth="none", model="local", api_base=server.url, provider="openai-responses")
        folder = session.create(tmp_path, interactive=True, overrides=cfg)
        owner = control.Controller(folder, tmp_path, client=client)
        monkeypatch.setattr(History, "record", lose_reply)
        with closing(owner.agent):
            owner.send("only once")
            owner.worker.join(15)
            assert not owner.busy and owner.outcome is None
            assert [e["status"] for e in owner.buffer if e["type"] == "turn_end"] == ["error"]
            assert not any(e.get("give_back") or e["type"] == "returned" for e in owner.buffer)
        fresh = control.Controller(folder, tmp_path, client=client)
        with closing(fresh.agent):
            assert fresh.application_snapshot()["final"]["reason"] == "done"
            assert fresh.recovered_inputs() is None
            assert len(server.requests) == 1
