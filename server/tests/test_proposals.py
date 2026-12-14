"""The coach proposes a block (Roadmap 2.3 drafts).

Built on the owner's real program (`Block1.json`, loaded as `ProgramLoader`
loads it), because the user story this exists for is "I dropped off my block
in week 6 — take it from there, adjusted, as a new block".
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from conftest import REPO_ROOT  # noqa: F401 - keeps conftest's path setup
from program_fixture import BLOCK1, block1_snapshot, load_program, new_snapshot

from liftcoach_server import coach, handlers, log_tools, proposals
from liftcoach_server.accounts import AccountUser, InvalidToken
from liftcoach_server.coach import InMemoryReplyStore, ModelAnswer
from liftcoach_server.log_source import LocalSnapshotSource, describe

LA = "America/Los_Angeles"
SQUAT, BENCH, DEADLIFT = 64, 44, 47
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    path = block1_snapshot(tmp_path / "snap.sqlite")
    db = sqlite3.connect(path)
    # A lift the lifter's own import created: no catalog slug.
    db.execute("INSERT INTO exercise (id, name, muscleGroup, isOpenChoice) VALUES (950, 'Belt Squat (Strong)', 'Quadriceps', 0)")
    db.commit()
    db.close()
    return path


def reader(path: Path) -> log_tools.LogReader:
    r = log_tools.LogReader(describe(path, "2026-12-13 05:00:00.000"), LA)
    r.now = datetime.datetime(2026, 12, 14, 20, tzinfo=datetime.UTC)
    return r


def propose(path: Path, **args: Any) -> tuple[str, bool, proposals.Proposal | None]:
    desk = proposals.ProposalDesk(reader(path))
    base = {"name": "Block 2", "rationale": "Picking up where you left off.", "source_block_id": "block-1"}
    text, error = desk.run("propose_block", {**base, **args})
    return text, error, desk.proposal


def days(proposal: proposals.Proposal, week: int) -> list[dict[str, Any]]:
    return [d for d in proposal.program["days"] if d["week"] == week]


def entries(proposal: proposals.Proposal, slug: str, week: int | None = None) -> list[dict[str, Any]]:
    return [e for d in proposal.program["days"] if week is None or d["week"] == week
            for g in d["exercises"] for e in g if e.get("exercise") == slug]


# ── Carrying weeks over ──────────────────────────────────────────────────────


def test_weeks_carry_over_renumbered_from_week_one(snapshot: Path) -> None:
    text, error, p = propose(snapshot, from_week=6)
    assert not error, text
    assert p is not None
    assert p.program["weeks"] == 7
    assert p.program["name"] == "Block 2"
    first = days(p, 1)
    assert [d["dayOfWeek"] for d in first] == [1, 2, 3, 4, 5, 7]
    # The label said "Week 6 Mon"; in the new block that day is week 1.
    assert first[0]["label"].startswith("Week 1 Mon")
    source = json.loads(BLOCK1.read_text())
    week6 = [d for d in source["days"] if d["week"] == 6]
    assert [d["label"].removeprefix("Week 6") for d in week6] == [d["label"].removeprefix("Week 1") for d in first]
    # Goals are never touched unless asked.
    assert p.program["goalMaxes"] == []
    # No start given: the next day on the source's weekday (it began on a
    # Monday; "today" in these tests is Monday 2026-12-14).
    assert p.start_date == "2026-12-14"
    assert propose(snapshot, from_week=6, start_date="2027-01-06")[2].start_date == "2027-01-06"  # type: ignore[union-attr]
    assert "nothing has changed until they accept" in text


def test_an_unchanged_carry_is_the_source_program_itself(snapshot: Path) -> None:
    """Weeks 1–12 with no changes must reproduce Block1.json's prescriptions
    exactly — the only lossless test of the read-back."""
    _, error, p = propose(snapshot, from_week=1)
    assert not error and p is not None
    source = json.loads(BLOCK1.read_text())

    def shape(program: dict[str, Any]) -> list[Any]:
        out = []
        for d in program["days"]:
            for g in d["exercises"]:
                for e in g:
                    out.append((d["week"], d["dayOfWeek"], d["label"], e.get("exercise"), e.get("variant"),
                                e.get("rpe"), e.get("notes"),
                                [(s.get("count", 1), s.get("reps"), s.get("type"), json.dumps({k: float(v) if k == "value" else v for k, v in (s.get("load") or {}).items()}, sort_keys=True),
                                  s.get("rpe"), s.get("restTime")) for s in e["sets"]]))
        return out

    assert shape(p.program) == shape(source)
    open_slots = {s["name"] for s in p.program["openChoiceExercises"]}
    assert open_slots == {s["name"] for s in source["openChoiceExercises"]}
    assert sum(s["count"] for d in p.program["days"] for g in d["exercises"] for e in g for s in e["sets"]) == 698


# ── Changes ──────────────────────────────────────────────────────────────────


def test_scaling_a_lift_meets_the_lifter_where_they_are(snapshot: Path) -> None:
    _, _, before = propose(snapshot, from_week=6)
    text, error, p = propose(snapshot, from_week=6, changes=[
        {"op": "scale_load", "exercise_id": SQUAT, "factor": 0.9, "weeks": [1, 2]},
    ])
    assert not error, text
    assert p is not None and before is not None
    for week in (1, 2):
        for old, new in zip(entries(before, "Barbell_Squat", week), entries(p, "Barbell_Squat", week)):
            for a, b in zip(old["sets"], new["sets"]):
                if a.get("load"):
                    assert b["load"]["value"] == proposals._round_percent(a["load"]["value"] * 0.9)
    # Week 3 untouched.
    assert entries(before, "Barbell_Squat", 3) == entries(p, "Barbell_Squat", 3)
    assert "scaled" in text and "weeks 1–2" in text


def test_set_load_and_variant_narrow_to_one_entry(snapshot: Path) -> None:
    text, error, p = propose(snapshot, from_week=6, changes=[
        {"op": "set_load", "exercise_id": BENCH, "variant": "back-off", "weeks": [1, 1],
         "load": {"kind": "absolute", "weight": 225, "unit": "lb"}},
    ])
    assert not error, text
    assert p is not None
    monday = [d for d in days(p, 1) if d["dayOfWeek"] == 1]
    bench = [e for d in monday for g in d["exercises"] for e in g
             if e.get("exercise") == "Barbell_Bench_Press_-_Medium_Grip"]
    backoff = [e for e in bench if "back-off" in e["variant"].lower()]
    others = [e for e in bench if "back-off" not in e["variant"].lower()]
    assert backoff and all(s["load"] == {"kind": "absolute", "value": 225.0, "unit": "lb"} for e in backoff for s in e["sets"])
    assert all(s["load"]["kind"] != "absolute" for e in others for s in e["sets"] if s.get("load"))


def test_structural_changes(snapshot: Path) -> None:
    text, error, p = propose(snapshot, from_week=6, changes=[
        {"op": "insert_week", "after_week": 0, "copy_of_week": 1},           # a ramp-in week
        {"op": "scale_load", "exercise_id": DEADLIFT, "weeks": [1, 1], "factor": 0.8},
        {"op": "remove_day", "days": [3]},                                  # no Wednesday walk
        {"op": "replace_exercise", "exercise_id": 308, "with": {"exercise_id": 950, "variant": "Belt squat"}},
        {"op": "add_exercise", "weeks": [1, 8], "days": [7], "position": 1,
         "exercise": {"open_choice": {"name": "Neck", "muscle_group": "Neck"}, "rpe": 8,
                      "sets": [{"count": 2, "reps": 15}]}},
        {"op": "set_rpe", "exercise_id": SQUAT, "variant": "paused", "rpe": 6.5},
        {"op": "remove_week", "week": 8},
    ])
    assert not error, text
    assert p is not None
    assert p.program["weeks"] == 7
    assert all(d["dayOfWeek"] != 3 for d in p.program["days"])
    # The inserted week is a lighter copy of the first.
    dl1 = [s["load"]["value"] for e in entries(p, "Barbell_Deadlift", 1) for s in e["sets"] if s.get("load")]
    dl2 = [s["load"]["value"] for e in entries(p, "Barbell_Deadlift", 2) for s in e["sets"] if s.get("load")]
    assert dl1 == [proposals._round_percent(v * 0.8) for v in dl2]
    # The hack squat became the imported belt squat, keeping its sets, by id.
    assert not entries(p, "Hack_Squat")
    belt = [e for d in p.program["days"] for g in d["exercises"] for e in g if e.get("exerciseId") == 950]
    assert belt and belt[0]["variant"] == "Belt squat" and belt[0]["sets"][0]["reps"] == 8
    # A new open slot is declared, and comes first on Sundays.
    assert {"key": "slot-neck", "name": "Neck", "muscleGroup": "Neck", "suggestions": []} in p.program["openChoiceExercises"]
    sunday = [d for d in p.program["days"] if d["dayOfWeek"] == 7]
    assert sunday and all(d["exercises"][0][0] == {"openChoice": "slot-neck", "rpe": 8.0,
                                                   "sets": [{"count": 2, "reps": 15, "type": "working"}]} for d in sunday)
    paused = [e for e in entries(p, "Barbell_Squat") if "paused" in e["variant"].lower()]
    assert paused and all(e["rpe"] == 6.5 for e in paused)


def test_block_rest_defaults_carry_over(snapshot: Path) -> None:
    db = sqlite3.connect(snapshot)
    db.execute("INSERT INTO blockDefaultRest (blockId, setType, seconds) VALUES ('block-1', 'working', 210)")
    db.commit()
    db.close()
    _, _, p = propose(snapshot, from_week=6)
    assert p is not None and p.program["defaultRestTimes"] == {"working": 210}


def test_goal_changes_only_when_asked_and_shown(snapshot: Path) -> None:
    text, error, p = propose(snapshot, from_week=6, goal_maxes=[{"exercise_id": SQUAT, "weight": 515, "unit": "lb"}])
    assert not error, text
    assert p is not None
    assert p.program["goalMaxes"] == [{"weight": 515.0, "unit": "lb", "exercises": ["Barbell_Squat"]}]
    assert "Goal maxes change: Barbell Squat: 495 lb → 515 lb" in p.summary


# ── Mistakes are errors the coach can read ───────────────────────────────────


@pytest.mark.parametrize("change, says", [
    ({"op": "scale_load", "exercise_id": 9999, "factor": 0.9}, "nothing in the selected weeks/days matches exercise_id 9999"),
    ({"op": "scale_load", "exercise_id": SQUAT, "variant": "zercher", "factor": 0.9}, "with 'zercher' in its name"),
    ({"op": "scale_load", "exercise_id": SQUAT, "factor": 3}, "factor must be between 0.5 and 1.5"),
    ({"op": "scale_load", "exercise_id": 604, "factor": 0.9}, "have no loads to scale"),
    ({"op": "set_rpe", "exercise_id": SQUAT, "rpe": 8.25}, "half steps"),
    ({"op": "set_load", "exercise_id": SQUAT, "load": {"kind": "percent_of_goal", "percent": 0.7}}, "20–110%"),
    ({"op": "replace_exercise", "exercise_id": SQUAT, "with": {"exercise_id": 123456}}, "isn't in the lifter's catalog"),
    ({"op": "replace_exercise", "exercise_id": SQUAT, "with": {"exercise_id": 874}}, "is an open slot"),
    ({"op": "add_exercise", "days": [1], "exercise": {"exercise_id": SQUAT}}, "needs sets"),
    ({"op": "remove_week", "week": 30}, "week 30 has nothing programmed"),
    ({"op": "scale_load", "exercise_id": SQUAT, "weeks": [5, 9], "factor": 0.9}, "weeks must fall within 1–7"),
    ({"op": "add_day", "days": [1], "label": "x", "exercises": [{"exercise_id": SQUAT, "sets": [{"reps": 5}]}]}, "already has a workout"),
    ({"op": "teleport"}, "unknown op"),
])
def test_a_bad_change_fails_with_a_reason(snapshot: Path, change: dict[str, Any], says: str) -> None:
    text, error, p = propose(snapshot, from_week=6, changes=[change])
    assert error and p is None
    assert text.startswith("Not proposed: change 1")
    assert says in text


def test_bad_ranges_and_blocks(snapshot: Path) -> None:
    assert "No block has block_id" in propose(snapshot, from_week=1, source_block_id="nope")[0]
    assert "from_week 13 has nothing programmed" in propose(snapshot, from_week=13)[0]
    assert "through_week must be between 6 and 12" in propose(snapshot, from_week=6, through_week=4)[0]
    assert "rationale is required" in propose(snapshot, from_week=6, rationale=" ")[0]


def test_a_failed_call_leaves_the_previous_proposal_standing(snapshot: Path) -> None:
    desk = proposals.ProposalDesk(reader(snapshot))
    base = {"name": "Block 2", "rationale": "r", "source_block_id": "block-1", "from_week": 6}
    assert not desk.run("propose_block", base)[1]
    first = desk.proposal
    assert desk.run("propose_block", {**base, "changes": [{"op": "teleport"}]})[1]
    assert desk.proposal is first


def test_no_snapshot_means_no_proposal(tmp_path: Path) -> None:
    desk = proposals.ProposalDesk(log_tools.LogReader(None, LA))
    text, error = desk.run("propose_block", {"name": "x", "rationale": "y", "source_block_id": "b", "from_week": 1})
    assert error and "hasn't backed up" in text and desk.proposal is None


# ── What the lifter reviews ──────────────────────────────────────────────────


def test_the_summary_shows_main_lifts_week_by_week_at_real_weights(snapshot: Path) -> None:
    _, _, p = propose(snapshot, from_week=6, changes=[
        {"op": "scale_load", "exercise_id": SQUAT, "factor": 0.9},
    ])
    assert p is not None
    assert p.summary[0].startswith("7 weeks · about 6 days a week · ")
    assert p.summary[1] == "From weeks 6–12 of Block 1 — Deadlift-Led Strength, Bench Rebuild (6-day), with 1 change"
    squat = next(line for line in p.summary if line.startswith("Barbell Squat:"))
    assert squat.count("W") == 7
    # Every cell is a set shape and a weight a person can load.
    for cell in squat.removeprefix("Barbell Squat: ").split(" · "):
        week, shape, weight = cell.split(" ")
        assert "×" in shape and float(weight) % 5 == 0


def test_the_program_loads_the_way_the_phone_loads_it(snapshot: Path, tmp_path: Path) -> None:
    """The proposal loaded into a fresh database by ProgramLoader's mirror
    reads back, through plan_week, as what the summary promised."""
    _, _, p = propose(snapshot, from_week=6, changes=[{"op": "scale_load", "exercise_id": SQUAT, "factor": 0.9}])
    assert p is not None
    fresh = tmp_path / "fresh.sqlite"
    db = new_snapshot(fresh)
    db.execute("INSERT INTO goalMax (userId, exerciseId, value, unit) VALUES ('u-1', 64, 495, 'lb')")
    load_program(db, p.program, datetime.date(2026, 12, 21), LA, block_id=p.id)
    db.commit()
    db.close()
    r = reader(fresh)
    week1 = r.run("plan_week", {"block_id": p.id, "week": 1})[0]
    squat_cell = next(line for line in p.summary if line.startswith("Barbell Squat:")).split(" · ")[0]
    weight = squat_cell.split(" ")[-1]
    assert f"(= {weight} lb)" in week1


def test_the_phone_contract_fixture_is_current(snapshot: Path) -> None:
    """`fixtures/proposed-program.json` is what the Swift ProgramLoader test
    loads. Regenerate it with `REGENERATE=1 uv run pytest -k contract`."""
    import os

    _, _, p = propose(snapshot, from_week=6, changes=[
        {"op": "scale_load", "exercise_id": SQUAT, "factor": 0.9},
        {"op": "replace_exercise", "exercise_id": 308, "with": {"exercise_id": 950}},
        {"op": "set_load", "exercise_id": BENCH, "variant": "back-off",
         "load": {"kind": "percent_of_achieved", "percent": 80}},
    ])
    assert p is not None
    path = FIXTURES / "proposed-program.json"
    text = json.dumps(p.program, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    if os.environ.get("REGENERATE"):
        path.write_text(text)
    assert path.read_text() == text


# ── Through the coach ────────────────────────────────────────────────────────


class Accounts:
    def user(self, token: str) -> AccountUser:
        if token != "token":
            raise InvalidToken("bad")
        return AccountUser(subject="sub-a", username="x")


class Scripted:
    def __init__(self, calls: list[tuple[str, dict[str, Any]]]) -> None:
        self.calls = calls
        self.tool_names: list[str] = []
        self.runs = 0

    def answer(self, system: str, context: str, messages: Any, toolbox: coach.Toolbox) -> ModelAnswer:
        self.runs += 1
        self.tool_names = [t["name"] for t in toolbox.tools]
        for name, args in self.calls:
            toolbox.run(name, args)
        return ModelAnswer(text="Here's a block that picks up at week 6.")


CALL = ("propose_block", {"name": "Block 2", "rationale": "r", "source_block_id": "block-1", "from_week": 6})
MESSAGE = "8f2c1d9e-4b6a-4c3e-9f1a-2d7b5e6c8a90"


def send(capabilities: Any) -> dict[str, Any]:
    return handlers.coach_reply({"accessToken": "token", "messageId": MESSAGE, "text": "Redo my block?",
                                 "timeZone": LA, "capabilities": capabilities})


def test_a_proposal_comes_back_beside_the_reply(snapshot: Path) -> None:
    model = Scripted([CALL])
    store = InMemoryReplyStore()
    handlers.configure_coach(handlers.CoachDeps(accounts=Accounts(), store=store, model=model,
                                                snapshots=LocalSnapshotSource(snapshot)))
    body = send(["blockProposals"])["reply"]
    assert "propose_block" in model.tool_names
    proposal = body["proposal"]
    assert proposal["name"] == "Block 2" and proposal["fromWeek"] == 6 and proposal["sourceBlockId"] == "block-1"
    assert proposal["program"]["weeks"] == 7 and proposal["summary"]
    # Re-sent: the same proposal, same id, without asking the model again.
    again = send(["blockProposals"])["reply"]
    assert again["proposal"] == proposal and model.runs == 1


def test_an_older_phone_is_never_offered_the_tool(snapshot: Path) -> None:
    model = Scripted([])
    handlers.configure_coach(handlers.CoachDeps(accounts=Accounts(), store=InMemoryReplyStore(), model=model,
                                                snapshots=LocalSnapshotSource(snapshot)))
    body = send(None)["reply"]
    assert "propose_block" not in model.tool_names and "proposal" not in body


def test_without_a_snapshot_source_there_is_no_tool(snapshot: Path) -> None:
    model = Scripted([])
    handlers.configure_coach(handlers.CoachDeps(accounts=Accounts(), store=InMemoryReplyStore(), model=model,
                                                snapshots=None))
    send(["blockProposals"])
    assert "propose_block" not in model.tool_names


def test_the_tool_schema_is_one_the_api_accepts() -> None:
    schema = proposals.TOOL["input_schema"]
    assert schema["type"] == "object" and set(schema["required"]) <= set(schema["properties"])
    assert len(json.dumps(proposals.TOOL)) < 12000


def test_the_default_start_keeps_the_programs_weekdays(snapshot: Path) -> None:
    r = reader(snapshot)
    r.now = datetime.datetime(2026, 12, 16, 20, tzinfo=datetime.UTC)  # a Wednesday
    desk = proposals.ProposalDesk(r)
    desk.run("propose_block", {"name": "B", "rationale": "r", "source_block_id": "block-1", "from_week": 6})
    assert desk.proposal is not None and desk.proposal.start_date == "2026-12-21"  # the next Monday
