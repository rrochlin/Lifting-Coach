"""A snapshot holding the owner's real program, built the way the phone builds it.

`ProgramLoader.swift` transcribed into SQL, against the app's real schema and
the vendored catalog, so server tests can read a 12-week block with the
shapes the phone actually writes — not a three-row fixture that happens to
fit every query. Kept deliberately literal: it mirrors the loader's choices
(open slots minted from id 100, a row's `count` as `setCount`, the day label
as the planned workout's notes) rather than having any of its own.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
RESOURCES = REPO / "LiftingCoachModel/Sources/LiftingCoachPersistence/Resources"
SCHEMA = Path(__file__).parent / "fixtures" / "schema.sql"
BLOCK1 = RESOURCES / "Block1.json"
CATALOG = RESOURCES / "FreeExerciseDB.json"
USER = "u-1"


def utc_text(moment: datetime.datetime) -> str:
    return moment.astimezone(datetime.UTC).strftime("%Y-%m-%d %H:%M:%S.000")


def local_midnight(day: datetime.date, zone: str) -> str:
    return utc_text(datetime.datetime.combine(day, datetime.time(), ZoneInfo(zone)))


def new_snapshot(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA.read_text())
    db.execute("INSERT INTO user (id, name, email, preferredUnit) VALUES (?, 'Rob', '', 'lb')", (USER,))
    for index, entry in enumerate(json.loads(CATALOG.read_text()), start=1):
        muscles = entry.get("primaryMuscles") or []
        db.execute(
            "INSERT INTO exercise (id, name, muscleGroup, equipment, category, sourceSlug, isOpenChoice) "
            "VALUES (?, ?, ?, ?, ?, ?, 0)",
            (index, entry["name"], muscles[0].capitalize() if muscles else "Other",
             entry.get("equipment"), entry.get("category"), entry["id"]),
        )
    return db


def load_program(db: sqlite3.Connection, program: dict, start: datetime.date, zone: str,
                 block_id: str = "block-1") -> str:
    """`ProgramLoader.load`, for a snapshot."""
    slug_ids = {row[0]: row[1] for row in db.execute("SELECT sourceSlug, id FROM exercise WHERE sourceSlug IS NOT NULL")}
    open_ids: dict[str, int] = {}
    next_id = max(100, db.execute("SELECT MAX(id) FROM exercise").fetchone()[0] + 1)
    for slot in program["openChoiceExercises"]:
        found = db.execute("SELECT id FROM exercise WHERE name = ? AND isOpenChoice = 1", (slot["name"],)).fetchone()
        if found:
            open_ids[slot["key"]] = found[0]
            continue
        db.execute(
            "INSERT INTO exercise (id, name, muscleGroup, isOpenChoice, suggestions) VALUES (?, ?, ?, 1, ?)",
            (next_id, slot["name"], slot["muscleGroup"], json.dumps(slot["suggestions"]) if slot["suggestions"] else None),
        )
        open_ids[slot["key"]] = next_id
        next_id += 1
    for goal in program.get("goalMaxes", []):
        for slug in goal["exercises"]:
            db.execute(
                "INSERT OR REPLACE INTO goalMax (userId, exerciseId, value, unit, dateSet) VALUES (?, ?, ?, ?, ?)",
                (USER, slug_ids[slug], goal["weight"], goal["unit"], local_midnight(start, zone)),
            )
    end = start + datetime.timedelta(days=program["weeks"] * 7 - 1)
    db.execute(
        "INSERT INTO block (id, userId, startDate, endDate, notes) VALUES (?, ?, ?, ?, ?)",
        (block_id, USER, local_midnight(start, zone), local_midnight(end, zone), program["name"]),
    )
    for day in program["days"]:
        date = start + datetime.timedelta(days=(day["week"] - 1) * 7 + day["dayOfWeek"] - 1)
        pid = str(uuid.uuid4())
        db.execute(
            "INSERT INTO plannedWorkout (id, blockId, date, notes) VALUES (?, ?, ?, ?)",
            (pid, block_id, local_midnight(date, zone), day["label"]),
        )
        for group_index, group in enumerate(day["exercises"]):
            for position, entry in enumerate(group):
                exercise_id = open_ids[entry["openChoice"]] if entry.get("openChoice") else slug_ids[entry["exercise"]]
                eid = str(uuid.uuid4())
                db.execute(
                    "INSERT INTO plannedExercise (id, plannedWorkoutId, exerciseId, groupIndex, position, effortRPE, notes, variant) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (eid, pid, exercise_id, group_index, position, entry.get("rpe"), entry.get("notes"), entry.get("variant")),
                )
                for set_position, s in enumerate(entry["sets"]):
                    load = s.get("load")
                    kind = value = unit = ref = None
                    if load and load["kind"] == "absolute":
                        kind, value, unit = "absolute", load["value"], load.get("unit") or "lb"
                    elif load and load["kind"] in ("percentOfGoal", "percentOfAchieved"):
                        kind, value, ref = "percentOf", load["value"], load["kind"].removeprefix("percentOf").lower()
                    db.execute(
                        "INSERT INTO plannedSet (id, plannedExerciseId, position, reps, setType, loadKind, loadValue, "
                        "loadUnit, loadMaxRef, effortRPE, restTime, notes, setCount) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (str(uuid.uuid4()), eid, set_position, s.get("reps"), s.get("type"), kind, value, unit, ref,
                         s.get("rpe"), s.get("restTime"), s.get("notes"), s.get("count") or 1),
                    )
    return block_id


def block1_snapshot(path: Path, start: datetime.date = datetime.date(2026, 9, 7), zone: str = "America/Los_Angeles") -> Path:
    db = new_snapshot(path)
    load_program(db, json.loads(BLOCK1.read_text()), start, zone)
    db.commit()
    db.close()
    return path
