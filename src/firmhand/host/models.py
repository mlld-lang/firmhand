"""Public facts for settings.mld. Addresses, credentials and request extensions stay in the host."""
from __future__ import annotations

import contextlib
import json
from functools import lru_cache
from urllib.parse import urlsplit

from firmhand import modelmetadata
from firmhand.runtime import providers

from . import AGENT_DIR, pinned_project, project
from .history import History, HistoryError, interpreter

PARAMETERS = ("context_window", "max_output_tokens", "image_max_bytes", "request_extra", "service_tier",
              "reasoning_effort")


@lru_cache(maxsize=128)
def _cached(binary, directory, function, facts):
    # The web server polls configuration repeatedly. Cache only pure calls on public inputs, including
    # the local catalog facts, never live planners, connection data or mutable results.
    pin = pinned_project(directory) if directory == AGENT_DIR else contextlib.nullcontext()
    with pin, contextlib.closing(History(binary, project())) as planner:
        return json.dumps(planner.pure("settings.mld", function, **json.loads(facts)))


def _call(planner, function, **facts):
    if planner is not None:
        return planner.pure("settings.mld", function, **facts)
    data = json.dumps(facts)
    # Do not retain a catalog-sized cache key per model after `models --sync`.
    call = _cached if len(data) <= 65536 else _cached.__wrapped__
    return json.loads(call(interpreter(), project(), function, data))


def target(provider, configured, requested, gateway, *, planner=None):
    choice = _call(planner, "selectTarget", provider=provider, configured=configured, requested=requested,
                   gateway=gateway)
    if not isinstance(choice, dict) or "model" not in choice or not isinstance(choice["model"], (str, type(None))):
        raise HistoryError("Invalid model selection.")
    if gateway and choice.get("protocol") not in (providers.ANTHROPIC, providers.CHAT, providers.RESPONSES):
        raise HistoryError("Invalid gateway protocol.")
    return choice


def _host(base):
    return urlsplit(str(base or "")).hostname or ""


def _valid_levels(row):
    return isinstance(row, list) and all(level in modelmetadata.LEVELS for level in row)


def menu(cfg, names, cache):
    if not names:
        return {}
    gw = cfg.get("gateway") or {}
    levels = _call(None, "effortMenu", models=names, host=_host(gw.get("api_base") or cfg.get("api_base")),
                   messagesHost=_host(gw.get("anthropic_api_base")), cached=modelmetadata.clean_efforts(cache))
    if not isinstance(levels, list) or len(levels) != len(names) or not all(map(_valid_levels, levels)):
        raise HistoryError("Invalid reasoning effort menu.")
    return dict(zip(names, levels))


def effort_order():
    return _call(None, "effortOrder")


def fit(value, offered):
    return _call(None, "fitLevel", value=value, offered=offered)


def resolve(cfg, model, cache, *, planner=None, requested=None, current=None, saved=None, defer=False):
    options = cfg.get("model_options") or {}
    selected = options.get(model) or {}
    defaults = cfg.get("model_defaults") or {}
    window = modelmetadata.clean((cache.get("models") or {}).get(model)).get("context_window")

    def facts(source, name):
        return {k: name if k == "request_extra" and source.get(k) is not None else source.get(k)
                for k in PARAMETERS}

    choice = _call(planner, "resolveModel", input={
        "model": model, "provider": cfg.get("provider"), "host": _host(cfg.get("api_base")),
        "accounts": cfg.get("accounts") if planner is not None else None,
        "cache": {"window": window, "efforts": modelmetadata.clean_efforts(cache.get("efforts"))},
        "effort": cfg.get("reasoning_effort"), "defaults": facts(defaults, "default"),
        "selected": facts(selected, "selected"), "enabled": bool(options), "requested": requested,
        "saved": saved, "current": current, "defer": defer,
    })
    if not isinstance(choice, dict):
        raise HistoryError("Invalid model selection.")
    if choice.get("error"):
        raise ValueError(choice["error"])
    plan = choice.get("parameters")
    if not isinstance(plan, dict) or set(plan).difference(PARAMETERS) or not _valid_levels(choice.get("offered")):
        raise HistoryError("Invalid model parameter selection.")
    if "request_extra" in plan:
        source = plan["request_extra"]
        if source not in (None, "default", "selected"):
            raise HistoryError("Invalid request extension selection.")
        plan["request_extra"] = (selected if source == "selected" else defaults).get("request_extra")
    return choice
