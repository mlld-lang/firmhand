"""The terminal and programmatic clients select the same model without sharing connection secrets."""
import json
import secrets

import pytest

from firmhand import control, session, ui
from firmhand.host.connection import Connection
from firmhand.runtime import auth, providers


def gateway():
    return {"api_base": "https://gateway.example/v1/", "anthropic_api_base": "https://messages.example",
            "api_key_env": "UNSET_GATEWAY_KEY"}


def setup_gateway():
    session.write_settings({"gateway": gateway(), "model": "first", "reasoning_effort": "medium"})
    session._atomic_write_json(auth.home() / "models.json", {"efforts": {
        "gateway.example": {"first": "low medium", "team-claude-next": "low"},
        "messages.example": {"team-claude-next": "none high"},
    }})


def test_picker_and_pending_effort_use_the_target_service(tmp_path, monkeypatch):
    setup_gateway()
    directory = session.create(tmp_path, interactive=True, web=True)
    ctl = control.Controller(directory, tmp_path)
    try:
        names = ["first", "team-claude-next"]
        monkeypatch.setattr(ui, "offered_models", lambda _: names)
        assert ui.models_reply(ctl.agent.cfg)["efforts"] == {"first": ["low", "medium"],
                                                           "team-claude-next": ["none", "high"]}
        ctl.busy = True
        ctl.configure("model", names[1])
        assert ctl.state()["efforts"] == ["none", "high"]
        with pytest.raises(control.ControlError):
            ctl.configure("reasoning_effort", "low")
        ctl.configure("reasoning_effort", "none")
        assert ctl.agent.cfg["provider"] == providers.RESPONSES
        ctl.busy = False
        assert ctl.apply_pending() is None
        cfg = json.loads((directory / "config.json").read_text())
        assert cfg["provider"] == providers.ANTHROPIC and cfg["api_base"] == gateway()["anthropic_api_base"]
        assert cfg["reasoning_effort"] == "none"
    finally:
        ctl.closed = True
        ctl.agent.close()


@pytest.mark.parametrize("model, protocol", [("claude-test", providers.ANTHROPIC), ("gw-gemini-test", providers.CHAT),
                                             ("other", providers.RESPONSES)])
def test_gateway_new_session_matches_terminal(tmp_path, installed_mlld, monkeypatch, model, protocol):
    setup_gateway()
    session.save_setting("model_options", {model: {"context_window": 8192, "max_output_tokens": 500,
                                                   "reasoning_effort": "high", "request_extra": {"temperature": 0}}})
    cfg = session.new_config(tmp_path, interactive=True, overrides={"model": model})
    monkeypatch.setenv("UNSET_GATEWAY_KEY", secrets.token_urlsafe())
    target = Connection.select(auth.Store(), model=model, binary=installed_mlld, cwd=tmp_path)
    assert cfg["provider"] == protocol
    for key in (*Connection.parameters, "api_base", "provider", "model"):
        assert cfg.get(key) == target.cfg.get(key), key


def test_cached_resolution_rebinds_private_extensions_and_refreshes_catalog(monkeypatch):
    from firmhand.host import models

    calls = []
    original = models.History.pure

    def record(self, module, function, **args):
        calls.append(args["input"])
        return original(self, module, function, **args)

    monkeypatch.setattr(models.History, "pure", record)
    cfg = {"provider": providers.RESPONSES, "api_base": "https://public.example/private-path",
           "model_defaults": {"reasoning_effort": "medium", "request_extra": {"default_field": 1}},
           "model_options": {"private-test": {"request_extra": {"selected_field": 2}}}}
    cache = {"efforts": {"public.example": {"private-test": "low high"}}}
    first = models.resolve(cfg, "private-test", cache)
    assert first["parameters"]["reasoning_effort"] == "high"
    assert first["parameters"]["request_extra"] == {"selected_field": 2}
    first["offered"].clear()
    cfg["model_options"]["private-test"]["request_extra"] = {"other_field": 3}
    second = models.resolve(cfg, "private-test", cache)
    assert second["parameters"]["request_extra"] == {"other_field": 3}
    assert second["offered"] == ["low", "high"]
    assert len(calls) == 1
    assert calls[0]["host"] == "public.example"
    assert calls[0]["selected"]["request_extra"] == "selected"
    assert calls[0]["defaults"]["request_extra"] == "default"
    assert "private-path" not in json.dumps(calls)
    cache["efforts"]["public.example"]["private-test"] = "low"
    assert models.resolve(cfg, "private-test", cache)["parameters"]["reasoning_effort"] == "low"
    assert len(calls) == 2
