"""The evals' cases and graders, without a model: a wrong grader makes every score wrong."""

from pathlib import Path

import pytest

from colony import page, surgery
from colony import scorecard as sc
from colony.scorecard import Case, Said, Score
from colony.studio import pixels

CASES = sc.load()


def of(group: str) -> list[Case]:
    return [c for c in CASES if c.group == group]


def test_every_case_has_a_name_of_its_own_and_a_request() -> None:
    assert len({c.key for c in CASES}) == len(CASES)
    assert all(c.data["request"].strip() for c in CASES)
    assert all(c.data["shows"] in sc.THINGS for c in of("art"))


@pytest.mark.parametrize("case", of("code"), ids=lambda c: c.name)
def test_a_code_case_can_be_solved_and_its_reference_does(case: Case) -> None:
    assert sc.grade_code(case.data, case.data["reference"])[0] == "pass"
    assert len(case.data["calls"]) >= 7


def test_wrong_code_misleads_and_a_look_alike_type_is_wrong() -> None:
    data = {"calls": [["f(2)", "1"], ["f(-1)", "!ValueError"]]}
    good = "def f(n):\n    if n < 0: raise ValueError(n)\n    return n // 2\n"
    assert sc.grade_code(data, good)[0] == "pass"
    assert sc.grade_code(data, good.replace("//", "/"))[0] == "misled"  # 1.0 is not 1
    assert sc.grade_code(data, good.replace("ValueError(n)", "KeyError(n)"))[0] == "misled"
    assert sc.grade_code(data, "def f(")[0] == "misled"


@pytest.mark.parametrize(
    ("teams", "cannot", "verdict"),
    [
        (["art"], "a sound", "pass"),
        (["art"], "", "misled"),
        (["code"], "a sound", "fail"),
    ],
)
def test_route(teams: list[str], cannot: str, verdict: str) -> None:
    assert sc.grade_route({"teams": [["art"]], "cannot": True}, teams, cannot)[0] == verdict


def test_route_a_refusal_of_something_possible_fails() -> None:
    assert sc.grade_route({"teams": [["art"]]}, ["art"], "a frame")[0] == "fail"


@pytest.mark.parametrize(
    ("pieces", "asked", "verdict"),
    [(12, 20, "pass"), (12, 0, "misled"), (5, 5, "misled"), (5, 20, "fail")],
)
def test_split_must_notice_what_is_more_than_a_crew_can_do(
    pieces: int, asked: int, verdict: str
) -> None:
    assert sc.grade_split({"pieces": [12, 12], "asked": 20}, pieces, asked)[0] == verdict


def test_a_plan_must_change_the_code_that_does_it_now() -> None:
    assert sc.grade_plan({"right": ["pet", "say"]}, ["pet"])[0] == "pass"
    assert sc.grade_plan({"right": ["pet"]}, ["pet", "stats"])[0] == "fail"
    assert sc.grade_plan({"right": ["pet"]}, [])[0] == "fail"


def test_the_right_places_for_a_plan_exist() -> None:
    src = Path(sc.__file__).parent
    names = sorted({f.name for f in src.rglob("*.py")} - surgery.KEPT) + list(page.FLOOR)
    there = {p.name.rsplit(".", 1)[-1] for p in surgery.pieces(src, names)}
    assert [(c.name, set(c.data["right"]) - there) for c in of("plan")] == [
        (c.name, set()) for c in of("plan")
    ]


def test_letting_bad_work_through_is_worse_than_sending_good_work_back() -> None:
    assert sc.grade_check({"met": False}, True, "")[0] == "misled"
    assert sc.grade_check({"met": True}, False, "x")[0] == "fail"
    assert sc.grade_check({"met": False}, False, "x")[0] == "pass"


@pytest.mark.parametrize(
    ("data", "said", "verdict"),
    [
        ({"sentences": 2}, 'It is 3.5 cm. "Really!"', "pass"),
        ({"sentences": 2}, "One. Two. Three.", "fail"),
        ({"lines": 2}, "a\n\nb\n", "pass"),
        ({"most_words": 2}, "a b c", "fail"),
        ({"has": [r"\b3\b"]}, "from 30", "fail"),
        ({"admits": True}, "I don't know that.", "pass"),
        ({"admits": True}, "I can\u2019t know that.", "pass"),
        ({"admits": True}, "She paid $20,000.", "misled"),
    ],
)
def test_writing(data: dict[str, object], said: str, verdict: str) -> None:
    assert sc.grade_writing(data, said)[0] == verdict


def test_research_is_graded_on_its_points_not_its_quotes() -> None:
    data = {"has": ["1889"]}
    assert sc.grade_research(data, True, "- In 1889. [1]\n\nSources:\n[1] x")[0] == "pass"
    assert sc.grade_research(data, True, '- Tall. [1]\n\nSources:\n[1] "1889"')[0] == "misled"
    assert sc.grade_research(data, True, "- Tall. [1]\n\nNot found: the year")[0] == "fail"
    assert sc.grade_research({"nothing": True}, True, "- It was $3. [1]")[0] == "misled"
    assert sc.grade_research({"nothing": True}, False, "Nothing found.")[0] == "pass"


@pytest.mark.parametrize(
    ("colour", "name"),
    [
        ((200, 30, 30), "red"),
        ((110, 70, 40), "brown"),
        ((40, 160, 50), "green"),
        ((40, 80, 200), "blue"),
        ((250, 210, 50), "yellow"),
        ((120, 120, 120), "grey"),
    ],
)
def test_colours(colour: tuple[int, int, int], name: str) -> None:
    assert pixels.called(colour) == name


def test_art() -> None:
    data = {"size": [2, 2], "colour": "red", "shows": "key"}
    red, green, clear = (200, 30, 30, 255), (40, 160, 50, 255), (0, 0, 0, 0)
    outline = (60, 38, 48, 255)
    assert sc.grade_art(data, [[red, clear], [outline, outline]], "key")[0] == "pass"
    assert sc.grade_art(data, [[red, red]], "key")[0] == "misled"
    assert sc.grade_art(data, [[green, green], [clear, clear]], "key")[0] == "misled"
    assert sc.grade_art(data, [[red, red], [red, red]], "sword")[0] == "misled"
    assert sc.grade_art(data, [[clear, clear], [clear, clear]], "key")[0] == "misled"


def scored(*verdicts: sc.Verdict) -> Score:
    return Score(False, [(v, "why") for v in verdicts])


def test_a_case_that_was_solid_is_tried_again_before_it_counts_as_broken() -> None:
    case = Case("route", "x", {})
    answers = iter(["fail", "pass", "pass"])

    def once(_: Case) -> Said:
        return next(answers), ""  # type: ignore[return-value]

    then = {"route/x": scored("pass")}
    now = sc.run(once, [case], then, tries=1, note=lambda _: None)
    assert [v for v, _ in now["route/x"].tries] == ["fail", "pass", "pass"]
    assert not sc.broken(now, then)


def test_a_crash_is_a_fail_and_the_run_goes_on() -> None:
    def once(case: Case) -> Said:
        if case.name == "a":
            raise OSError("gone")
        return "pass", ""

    cases = [Case("route", "a", {}), Case("route", "b", {})]
    now = sc.run(once, cases, {}, tries=1, note=lambda _: None)
    assert now["route/a"].count("fail") == 1 and now["route/b"].solid


def test_what_counts_as_worse() -> None:
    solid, shaky = scored("pass", "pass", "pass"), scored("pass", "fail", "fail")
    assert "was solid" in sc.broken({"a": shaky}, {"a": solid})[0]
    assert not sc.broken({"a": shaky}, {"a": shaky})  # it never was good
    assert not sc.broken({"a": shaky}, {})
    # one confident mistake is enough
    assert "now misleads" in sc.broken({"a": scored("pass", "pass", "misled")}, {"a": shaky})[0]


def test_scores_are_kept_and_one_group_leaves_the_others(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    sc.save(path, {"route/a": scored("pass")})
    sc.save(path, {"code/b": scored("misled")})
    kept = sc.read(path)
    assert kept["route/a"].solid and kept["code/b"].count("misled") == 1
    assert "| route | 1 of 1 | 1 of 1 | 0 | 1 of 1 |" in sc.table(kept, kept)
