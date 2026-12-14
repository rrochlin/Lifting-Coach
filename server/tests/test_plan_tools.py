"""The coach reading the plan (#27): which weeks were trained, what each day
prescribes, and the weights it resolves to — matching what the phone shows."""

from __future__ import annotations

import datetime
import sqlite3
from pathlib import Path
from typing import Any

from conftest import REPO_ROOT  # noqa: F401 - keeps conftest's path setup

from liftcoach_server import coach, log_tools, plan_tools
from liftcoach_server.log_source import describe

FIXTURE = Path(__file__).parent / "fixtures" / "schema.sql"
USER = "u-1"
LA = "America/Los_Angeles"


def build(path: Path) -> Path:
    """A three-week block starting Mon 2026-10-05 (LA), Mon/Wed/Fri.

    Week 1 fully trained — Wednesday's session at 6 pm LA, which is Thursday
    in UTC, so a UTC join would miss it. Week 2: Monday trained, Wednesday
    skipped, Friday not. Week 3 untouched."""
    db = sqlite3.connect(path)
    db.executescript(FIXTURE.read_text())
    days = {  # (week, weekday offset) -> plannedWorkout date, 07:00 UTC = LA midnight (PDT)
        (1, 0): "2026-10-05", (1, 2): "2026-10-07", (1, 4): "2026-10-09",
        (2, 0): "2026-10-12", (2, 2): "2026-10-14", (2, 4): "2026-10-16",
        (3, 0): "2026-10-19", (3, 2): "2026-10-21", (3, 4): "2026-10-23",
    }
    rows = []
    for (week, offset), day in days.items():
        pid = f"p{week}{offset}"
        skipped = "'2026-10-14 20:00:00.000'" if (week, offset) == (2, 2) else "NULL"
        label = f"Week {week} {['Mon', '', 'Wed', '', 'Fri'][offset]} - Squat"
        rows.append(f"INSERT INTO plannedWorkout (id, blockId, date, notes, skippedAt) VALUES "
                    f"('{pid}', 'b1', '{day} 07:00:00.000', '{label}', {skipped});")
        rows.append(f"INSERT INTO plannedExercise (id, plannedWorkoutId, exerciseId, groupIndex, position, effortRPE, notes, variant) "
                    f"VALUES ('{pid}-sq', '{pid}', 1, 0, 0, 7, 'comp stance', 'Squat — volume');")
        rows.append(f"INSERT INTO plannedSet (id, plannedExerciseId, position, reps, setType, loadKind, loadValue, loadMaxRef, setCount) "
                    f"VALUES ('{pid}-s1', '{pid}-sq', 0, 5, 'working', 'percentOf', {0.70 + 0.025 * week}, 'goal', 4);")
        # A superset: bench with an open triceps slot.
        rows.append(f"INSERT INTO plannedExercise (id, plannedWorkoutId, exerciseId, groupIndex, position, variant) "
                    f"VALUES ('{pid}-bp', '{pid}', 2, 1, 0, NULL), ('{pid}-tr', '{pid}', 9, 1, 1, 'Triceps (your pick)');")
        rows.append(f"INSERT INTO plannedSet (id, plannedExerciseId, position, reps, setType, loadKind, loadValue, loadUnit, effortRPE, restTime, setCount) "
                    f"VALUES ('{pid}-s2', '{pid}-bp', 0, 8, 'working', 'absolute', 225, 'lb', 8, 150, 3), "
                    f"('{pid}-s3', '{pid}-tr', 0, 12, 'working', NULL, NULL, NULL, NULL, NULL, 3);")
    db.executescript(f"""
        INSERT INTO user (id, name, email, preferredUnit) VALUES ('{USER}', 'Rob', '', 'lb');
        INSERT INTO exercise (id, name, muscleGroup, sourceSlug, isOpenChoice, suggestions) VALUES
          (1, 'Barbell Squat', 'quadriceps', 'Barbell_Squat', 0, NULL),
          (2, 'Barbell Bench Press - Medium Grip', 'chest', 'Barbell_Bench_Press_-_Medium_Grip', 0, NULL),
          (9, 'Triceps', 'triceps', NULL, 1, '["Overhead extension","Pushdown"]'),
          (10, 'Triceps Pushdown', 'triceps', 'Triceps_Pushdown', 0, NULL);
        INSERT INTO goalMax (userId, exerciseId, value, unit) VALUES ('{USER}', 1, 495, 'lb');
        INSERT INTO block (id, userId, startDate, endDate, notes) VALUES
          ('b0', '{USER}', '2026-06-01 07:00:00.000', '2026-08-23 07:00:00.000', 'Old block'),
          ('b1', '{USER}', '2026-10-05 07:00:00.000', '2026-10-25 07:00:00.000', 'Block 1 — Strength');
        INSERT INTO blockDefaultRest (blockId, setType, seconds) VALUES ('b1', 'working', 180);
        {''.join(rows)}
        INSERT INTO workout (id, startTime, endTime, notes) VALUES
          ('w1', '2026-10-05 23:00:00.000', '2026-10-06 00:10:00.000', 'Mon'),
          ('w2', '2026-10-08 01:00:00.000', '2026-10-08 02:00:00.000', 'Wed evening'),
          ('w3', '2026-10-09 17:00:00.000', '2026-10-09 18:00:00.000', 'Fri'),
          ('w4', '2026-10-12 17:00:00.000', '2026-10-12 18:00:00.000', 'Mon'),
          ('w5', '2026-10-16 17:00:00.000', NULL, 'Fri, never finished');
        INSERT INTO workoutExercise (id, workoutId, exerciseId, groupIndex, position) VALUES
          ('e1', 'w2', 1, 0, 0), ('e2', 'w2', 10, 1, 0), ('e3', 'w4', 1, 0, 0);
        INSERT INTO workoutSet (id, workoutExerciseId, position, reps, weightValue, weightUnit, complete, setType, rpe) VALUES
          ('s1', 'e1', 0, 5, 360, 'lb', 1, 'working', 7.5),
          ('s2', 'e2', 0, 12, 60, 'lb', 1, 'working', 9),
          ('s3', 'e3', 0, 5, 370, 'lb', 1, 'working', 8);
    """)
    db.commit()
    db.close()
    return path


def reader(tmp_path: Path, today: str = "2026-12-14") -> log_tools.LogReader:
    path = tmp_path / "snap.sqlite"
    snapshot = describe(path if path.exists() else build(path), "2026-12-13 05:00:00.000")
    r = log_tools.LogReader(snapshot, LA)
    r.now = datetime.datetime.fromisoformat(f"{today}T20:00:00+00:00")
    return r


def ask(r: log_tools.LogReader, name: str, **args: Any) -> str:
    text, error = r.run(name, args)
    assert not error, text
    return text


def test_the_coach_is_offered_the_plan_tools() -> None:
    names = {tool["name"] for tool in log_tools.TOOLS}
    assert {"training_plan", "plan_week"} <= names
    assert plan_tools.NAMES <= log_tools.NAMES


def test_training_plan_shows_where_the_lifter_left_off(tmp_path: Path) -> None:
    text = ask(reader(tmp_path), "training_plan")
    assert text.startswith("Log as of ")
    assert "block_id b1 — Block 1 — Strength (CURRENT)" in text
    assert "block_id b0 — Old block" in text and "(CURRENT)" not in text.split("block_id b0")[1]
    # Wednesday 6 pm LA is Thursday in UTC; it still counts as Wednesday.
    assert "Week 1: 3/3 days trained" in text
    # The skipped day is reported; the unfinished workout doesn't count.
    assert "Week 2: 1/3 days trained, 1 skipped" in text
    assert "Week 3: 0/3 days trained" in text
    assert "Last trained programmed day: week 2, Mon 2026-10-12 — Week 2 Mon - Squat." in text
    assert "Today falls in week 11 of this block's calendar." in text
    assert "1 — Barbell Squat: 495 lb" in text


def test_identical_weeks_collapse_into_one_line(tmp_path: Path) -> None:
    rows = [(1, "3/3 days trained"), (2, "0/3 days trained"), (3, "0/3 days trained"), (5, "0/3 days trained")]
    assert plan_tools._collapse(rows) == [
        ("Week 1", "3/3 days trained"), ("Weeks 2–3", "0/3 days trained"), ("Week 5", "0/3 days trained"),
    ]


def test_plan_week_resolves_percentages_the_way_the_phone_does(tmp_path: Path) -> None:
    text = ask(reader(tmp_path), "plan_week", week=1)
    # 72.5% of 495 = 358.875 → nearest 5 lb = 360.
    assert "4×5 @ 72.5% of goal max (= 360 lb), RPE" not in text  # RPE lives on the exercise, not repeated per set
    assert "4×5 @ 72.5% of goal max (= 360 lb)" in text
    assert "Squat — volume [exercise_id 1, Barbell_Squat, catalog: Barbell Squat] RPE 7 — note: comp stance" in text
    # An absolute load, a per-set RPE and rest.
    assert "3×8 @ 225 lb, RPE 8, rest 2:30" in text
    # The superset is numbered as one, and the open slot says it's the lifter's pick.
    assert "2a. Barbell Bench Press - Medium Grip [exercise_id 2, Barbell_Bench_Press_-_Medium_Grip]" in text
    assert "2b. Triceps (your pick) [open choice — triceps; suggested: Overhead extension, Pushdown]" in text
    assert "(The block continues to week 3.)" in text


def test_plan_week_shows_what_was_logged_on_trained_days(tmp_path: Path) -> None:
    text = ask(reader(tmp_path), "plan_week", week=1)
    wednesday = text.split("Wed 2026-10-07")[1].split("Fri 2026-10-09")[0]
    assert "[trained]" in wednesday
    assert "Barbell Squat: 360lb×5 @7.5" in wednesday
    assert "Triceps Pushdown: 60lb×12 @9" in wednesday
    quiet = ask(reader(tmp_path), "plan_week", week=1, include_logged=False)
    assert "Logged that day" not in quiet


def test_plan_week_marks_skipped_untrained_and_upcoming_days(tmp_path: Path) -> None:
    text = ask(reader(tmp_path, today="2026-10-15"), "plan_week", week=2)
    assert "Mon 2026-10-12 — Week 2 Mon - Squat [trained]" in text
    assert "Wed 2026-10-14 — Week 2 Wed - Squat [skipped]" in text
    assert "Fri 2026-10-16 — Week 2 Fri - Squat [upcoming]" in text
    later = ask(reader(tmp_path), "plan_week", week=2)
    assert "Fri 2026-10-16 — Week 2 Fri - Squat [not trained]" in later


def test_plan_week_is_bounded_and_answers_bad_input_in_words(tmp_path: Path) -> None:
    r = reader(tmp_path)
    many = ask(r, "plan_week", week=1, through_week=40)
    assert "WEEK 2" in many and "WEEK 3" not in many and "(The block continues to week 3.)" in many
    assert "Week 9 has nothing programmed. This block has weeks 1–3." in ask(r, "plan_week", week=9)
    assert "No block has that block_id" in ask(r, "plan_week", block_id="nope", week=1)
    assert "WEEK" not in ask(r, "plan_week", block_id="b0", week=1)  # an empty block says so


def test_an_unresolvable_percentage_says_why(tmp_path: Path) -> None:
    path = build(tmp_path / "snap.sqlite")
    db = sqlite3.connect(path)
    db.execute("DELETE FROM goalMax")
    db.commit()
    db.close()
    r = log_tools.LogReader(describe(path, "2026-12-13 05:00:00.000"), LA)
    text = ask(r, "plan_week", block_id="b1", week=1)
    assert "72.5% of goal max (no goal max recorded, so no weight)" in text
    assert "No goal maxes are set" in ask(r, "training_plan")


def test_no_blocks_is_an_honest_answer(tmp_path: Path) -> None:
    path = build(tmp_path / "snap.sqlite")
    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("DELETE FROM block")
    db.commit()
    db.close()
    r = log_tools.LogReader(describe(path, "2026-12-13 05:00:00.000"), LA)
    assert "no training blocks" in ask(r, "training_plan")
    assert "There's no current block" in ask(r, "plan_week", week=1)


def test_the_prompt_points_the_coach_at_the_plan() -> None:
    prompt = coach.SYSTEM_PROMPT
    assert "training_plan" in prompt and "plan_week" in prompt


def test_a_week_of_the_real_program_fits_one_answer(tmp_path: Path) -> None:
    """The owner's 12-week block, loaded as the phone loads it: every week
    renders whole within the limit, and the totals match the file."""
    from program_fixture import block1_snapshot

    r = log_tools.LogReader(describe(block1_snapshot(tmp_path / "b1.sqlite"), "2026-12-13 05:00:00.000"), LA)
    r.now = datetime.datetime(2026, 12, 14, 20, tzinfo=datetime.UTC)
    overview = ask(r, "training_plan")
    assert "Weeks 1–3: 0/6 days trained\n  Week 4: 0/5 days trained" in overview
    assert "Barbell Squat: 495 lb" in overview
    for week in range(1, 13):
        text = ask(r, "plan_week", week=week)
        assert "cut off" not in text, (week, len(text))
    week1 = ask(r, "plan_week", week=1)
    # 72.5% of the 365 lb goal bench = 264.6 → 265.
    assert "3×5 @ 72.5% of goal max (= 265 lb)" in week1
    two = ask(r, "plan_week", week=1, through_week=2)
    assert "cut off" not in two
