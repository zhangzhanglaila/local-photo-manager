"""Location matching for search: the geocoder returns latin names, users type Chinese."""

from __future__ import annotations

from pathlib import Path

from iPhoto.agent.services import place_aliases
from iPhoto.gui.services import search_thread


def test_chinese_place_names_become_pinyin_needles():
    needles = place_aliases.aliases_for("武汉科技大学")

    assert "wuhan" in needles
    # The raw query stays available so English/pinyin queries keep working.
    assert "武汉科技大学" in needles


def test_english_queries_pass_through():
    assert place_aliases.aliases_for("tokyo") == ["tokyo"]


def test_unknown_text_has_only_the_raw_needle():
    assert place_aliases.aliases_for("红色的花") == ["红色的花"]


def test_province_aliases_are_included():
    needles = place_aliases.aliases_for("新疆")

    assert "xinjiang" in needles


def test_location_match_uses_aliases(monkeypatch):
    index = [
        ("a1", "wuhan — hubei"),
        ("a2", "harbin — heilongjiang sheng"),
        ("a3", "tokyo"),
    ]
    monkeypatch.setattr(
        search_thread, "build_location_index", lambda root, rows=None: index
    )

    hits = search_thread.match_location_hits(Path("."), "武汉", None)
    assert [asset_id for asset_id, _label in hits] == ["a1"]

    hits = search_thread.match_location_hits(Path("."), "东京", None)
    assert [asset_id for asset_id, _label in hits] == ["a3"]

    assert search_thread.match_location_hits(Path("."), "不存在的城市", None) == []


def test_short_queries_are_ignored(monkeypatch):
    monkeypatch.setattr(
        search_thread,
        "build_location_index",
        lambda root, rows=None: [("a1", "wuhan — hubei")],
    )

    assert search_thread.match_location_hits(Path("."), "武", None) == []


def test_session_rows_uses_the_application_query(tmp_path: Path) -> None:
    """The location tier reads through the session, not a dead import path.

    ``session_rows`` imported ``AssetQuery`` from ``iPhoto.application.dtos``,
    where it does not exist. The resulting ImportError was swallowed by the
    location-search ``except``, so place-name hits never reached the results.
    """

    from iPhoto.domain.models.query import AssetQuery

    class _Queries:
        def __init__(self) -> None:
            self.queries: list[AssetQuery] = []

        def read_query_asset_rows(self, root, query):
            self.queries.append(query)
            return [{"id": "asset-a"}]

    class _Session:
        def __init__(self) -> None:
            self.asset_queries = _Queries()

    session = _Session()
    rows = search_thread.session_rows(session, tmp_path)

    assert rows == [{"id": "asset-a"}]
    assert isinstance(session.asset_queries.queries[0], AssetQuery)
