"""The UI team: measuring the page, tuning the theme, proposing the rest."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from colony import proposals, ui_team
from colony.api import create_app
from colony.budget import ClaudeBudget
from colony.floor import theme
from colony.floor.art import contrast
from colony.logs import EventLog
from colony.models import ChatMessage, Completion
from colony.store import Store
from colony.ui_team import Inspection, UiTeam


def seen(
    small: int = 0, tap: int = 0, screens: float = 1, wide: int = 0, unlabelled: int = 0
) -> Inspection:
    view = {
        "small_text": ['.src "a"'] * small,
        "low_contrast": [],
        "small_targets": ['.tab "Floor" 50x20'] * tap,
        "unlabelled": ["li"] * unlabelled,
        "overflow_px": wide,
        "screens": screens,
    }
    size = {"ready_ms": 200, "errors": [], "views": {"floor": view}}
    return Inspection.model_validate({"sizes": {"phone": size}})


class Designer:
    def __init__(self, *themes: dict[str, Any]) -> None:
        self.themes, self.prompts = list(themes), []

    def chat(self, model: str, messages: list[ChatMessage], **_: object) -> Completion:
        self.prompts.append(messages[0]["content"])
        t = self.themes.pop(0) if self.themes else {}
        return Completion(json.dumps(t), model, 1, 1, 1)


def team(
    store: Store, log: EventLog, home: Path, designer: Designer, *results: Inspection
) -> UiTeam:
    left = list(results)
    return UiTeam(store, log, designer, home / "ui", lambda candidate: left.pop(0))  # type: ignore[arg-type]


def test_the_computed_theme_meets_the_limits_and_changes_nothing_that_already_does() -> None:
    t = ui_team.legible(theme.Theme())
    assert (t.small_px, t.tap_px, t.text) == (12, 44, theme.Theme().text)
    assert all(contrast(c, ui_team.PANEL) >= 4.5 for c in (t.dim, t.heading))
    assert ui_team.legible(t) == t


def test_a_theme_that_measures_better_is_used(store: Store, log: EventLog, tmp_path: Path) -> None:
    t = team(store, log, tmp_path, Designer(), seen(small=9), seen())
    assert t.trial(store.clock()) == "checked the dashboard: 9 problems, 0 left"
    assert theme.load(tmp_path / "ui").small_px == 12
    assert ui_team.summary(store)["changes"][0]["adopted"]  # type: ignore[index]
    assert proposals.board(store) == []


def test_the_next_theme_builds_on_the_last_until_nothing_is_left(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    d = Designer({"small_px": 13}, {"small_px": 12, "tap_px": 48})
    steps = [seen(small=9, tap=3), seen(tap=3, screens=1.4), seen(tap=2, screens=1.6), seen()]
    t = team(store, log, tmp_path, d, *steps)
    t.trial(store.clock())
    used = theme.load(tmp_path / "ui")
    assert (used.small_px, used.tap_px) == (12, 48)
    assert "helped and is in use" in d.prompts[0] and '"small_px":12' in d.prompts[0]
    assert "much longer: 1.0 to 1.6" in d.prompts[1]  # measured from the start, not step by step
    assert len(d.prompts) == 2


def test_a_theme_that_fixes_one_thing_and_breaks_another_is_refused(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    d = Designer({"small_px": 99}, {"small_px": 16, "text_px": 18})
    # fewer problems in total, but the page now runs off the side; then: too long to scroll
    t = team(store, log, tmp_path, d, seen(small=9), seen(wide=40), seen(screens=3))
    t.trial(store.clock())
    assert theme.load(tmp_path / "ui") == theme.Theme()
    assert "overflow on phone went from 0 to 1" in d.prompts[0]
    assert "was invalid: ('small_px'" in d.prompts[1]
    assert "ui-small_text" in {p["key"] for p in proposals.board(store)}


def test_what_a_theme_cannot_fix_goes_on_the_board(
    store: Store, log: EventLog, tmp_path: Path
) -> None:
    d = Designer()
    team(store, log, tmp_path, d, seen(unlabelled=3)).trial(store.clock())
    [p] = proposals.board(store)
    assert (p["key"], p["team"]) == ("ui-unlabelled", "ui")
    assert d.prompts == []  # nothing for a designer to do


def test_it_checks_daily_and_whenever_the_page_changes(
    store: Store, log: EventLog, clock, tmp_path: Path
) -> None:
    t = team(store, log, tmp_path, Designer(), seen())
    t.page = tmp_path / "index.html"
    t.page.write_text("one", encoding="utf-8")
    assert t.due(clock(), clock())
    t.trial(clock())
    assert not t.due(clock(), clock())
    t.page.write_text("two", encoding="utf-8")
    assert t.due(clock(), clock())
    t.page.write_text("one", encoding="utf-8")
    clock.advance(ui_team.EVERY_S)
    assert t.due(clock(), clock())


def test_only_the_inspection_being_waited_for_is_accepted(tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    body = seen(small=1).model_dump()
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        assert c.post("/dashboard/inspection?run=", json=body).status_code == 409
        store.kv_set(ui_team.PENDING_KEY, "abc")
        assert c.post("/dashboard/inspection?run=other", json=body).status_code == 409
        assert c.post("/dashboard/inspection?run=abc", json={"sizes": {}}).status_code == 422
        assert c.post("/dashboard/inspection?run=abc", json=body).status_code == 204
        assert c.post("/dashboard/inspection?run=abc", json=body).status_code == 409  # once
        assert ui_team.Inspector(store, timeout_s=1)._wait("abc").total() == 1


def test_the_page_gets_the_theme_as_plain_variables(tmp_path: Path) -> None:
    store = Store(tmp_path / "c.db")
    log = EventLog(tmp_path / "logs" / "e.jsonl")
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "candidate.json").write_text('{"text_px": 15}', encoding="utf-8")
    with TestClient(create_app(store, ClaudeBudget(store), log)) as c:
        assert "--fs:13px" in c.get("/dashboard/theme.css").text
        assert "--fs:15px" in c.get("/dashboard/theme.css?ui=candidate").text
        (tmp_path / "ui" / "theme.json").write_text('{"text": "red;}*{x"}', encoding="utf-8")
        assert c.get("/dashboard/theme.css").text == theme.Theme().css()


@pytest.mark.parametrize("bad", [{"text_px": 40}, {"text_px": 12, "small_px": 14}, {"js": "x"}])
def test_the_theme_has_limits(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        theme.Theme.model_validate(bad)
