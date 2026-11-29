"""The bounded ORT policy must reach InsightFace's model sessions."""

from __future__ import annotations

from iPhoto.people.insightface_compat import (
    _patch_model_router_session_options,
)


def _router_cls():
    class Router:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def get_model(self, **kwargs):
            self.calls.append(dict(kwargs))
            return kwargs

    return Router


def test_router_patch_injects_session_options() -> None:
    sentinel = object()
    router_cls = _router_cls()

    assert _patch_model_router_session_options(router_cls, lambda: sentinel) is True

    result = router_cls().get_model(providers=["CPUExecutionProvider"])

    assert result["sess_options"] is sentinel
    assert result["providers"] == ["CPUExecutionProvider"]


def test_router_patch_keeps_explicit_session_options() -> None:
    explicit = object()
    router_cls = _router_cls()
    _patch_model_router_session_options(router_cls, lambda: object())

    result = router_cls().get_model(sess_options=explicit)

    assert result["sess_options"] is explicit


def test_router_patch_is_idempotent() -> None:
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        return object()

    router_cls = _router_cls()

    assert _patch_model_router_session_options(router_cls, factory) is True
    assert _patch_model_router_session_options(router_cls, factory) is False

    router_cls().get_model()
    assert calls["n"] == 1, "the router must not be wrapped twice"
