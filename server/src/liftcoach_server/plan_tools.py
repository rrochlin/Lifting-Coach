"""The coach reads the plan (#27) — the other half of the snapshot.

The log tools answer "what did they lift"; these answer "what were they asked
to lift". Without them the coach could see five years of sets and not one
prescription, so "where did I leave off in my block?" had no answer and every
suggestion about the program was written blind.

Same rules as `log_tools`, whose reader runs these: named, read-only, bounded,
and every answer says how current the snapshot is.

**Weights are resolved the way the phone resolves them.** A program is mostly
written as a percentage of a goal max; a percentage alone makes the coach do
arithmetic the app already does, and get it slightly differently. So every
percentage is shown beside the weight the phone would show for it —
`LoadPrescription.resolvedWeight`: the max times the percentage, rounded to
the plate increment of the max's unit (5 lb, 2.5 kg), half away from zero as
Swift's `rounded()` is. A max that isn't recorded leaves the percentage
unresolved and says so (Core Tenets §10).

**A day counts as trained when a finished workout started on it**, in the
lifter's own time zone. That's the join the phone's planner and Home use
(`BlockCompletion`) — nothing records that a session *was* a programmed day —
so the coach and the app can't disagree about which days are done.

Week numbers count 7-day spans from the block's start, as the planner does
(`WorkoutBlock.programmedWeeks`), falling back to the earliest programmed day
when a block has no start.
"""

from __future__ import annotations

import datetime
import json
import math
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable

#: The plan tools say more per answer than the log tools: a week of a real
#: program, with what was logged against it, is ~40 lines.
OUTPUT_LIMIT = 10000

#: Weeks one `plan_week` call may cover. A week of the owner's six-day
#: program is about 4,300 characters, so two is the most that fits the limit.
MAX_WEEKS_PER_CALL = 2

TOOLS: list[dict[str, Any]] = [
    {
        "name": "training_plan",
        "description": (
            "The lifter's training blocks: each block's id, name, dates and length, which block is "
            "current, and week by week how many programmed days they actually trained or skipped — "
            "so you can see where they left off. Also the goal maxes the plan's percentages resolve "
            "against. Start here for any question about their program; then plan_week for the "
            "prescriptions themselves."
        ),
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "plan_week",
        "description": (
            "The prescriptions for one or more weeks of a block, day by day: each exercise (with its "
            "exercise_id and catalog slug, or marked as an open choice the lifter fills), sets × reps, "
            "load as written (absolute, or a percentage of a max) and the weight that resolves to, RPE "
            "targets, rest and the coach's notes. Days already trained also show what was logged that day."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "block_id": {"type": "string", "description": "From training_plan. Default: the current block."},
                "week": {"type": "integer", "description": "1-based week of the block."},
                "through_week": {
                    "type": "integer",
                    "description": f"Last week to include, at most {MAX_WEEKS_PER_CALL} weeks in one call. Default: week.",
                },
                "include_logged": {
                    "type": "boolean",
                    "description": "Show what was logged on trained days. Default true.",
                },
            },
            "required": ["week"],
            "additionalProperties": False,
        },
    },
]

NAMES = frozenset(tool["name"] for tool in TOOLS)


# ── The plan, as plain data ──────────────────────────────────────────────────


@dataclass
class PlanSet:
    count: int
    reps: int | None
    set_type: str
    load_kind: str | None
    load_value: float | None
    load_unit: str | None
    max_ref: str | None
    rpe: float | None
    rest: int | None
    notes: str | None


@dataclass
class PlanExercise:
    exercise_id: int
    name: str
    variant: str | None
    slug: str | None
    open_choice: bool
    muscle_group: str
    suggestions: list[str]
    rpe: float | None
    notes: str | None
    sets: list[PlanSet] = field(default_factory=list)

    @property
    def display_name(self) -> str:
        return self.variant or self.name


@dataclass
class PlanDay:
    id: str
    date: datetime.date
    label: str | None
    skipped: bool
    #: Supersets are groups of more than one.
    groups: list[list[PlanExercise]] = field(default_factory=list)


@dataclass
class Block:
    id: str
    name: str | None
    start: datetime.date | None
    end: datetime.date | None
    days: list[PlanDay]
    rest_defaults: dict[str, int]

    @property
    def anchor(self) -> datetime.date | None:
        if self.start:
            return self.start
        return min((d.date for d in self.days), default=None)

    def week_of(self, day: datetime.date) -> int:
        anchor = self.anchor
        assert anchor is not None
        return (day - anchor).days // 7 + 1

    @property
    def planned_weeks(self) -> int | None:
        if self.start and self.end:
            return (self.end - self.start).days // 7 + 1
        return None

    def weeks(self) -> dict[int, list[PlanDay]]:
        out: dict[int, list[PlanDay]] = {}
        for day in sorted(self.days, key=lambda d: d.date):
            if day.groups:
                out.setdefault(self.week_of(day.date), []).append(day)
        return dict(sorted(out.items()))


class PlanSource:
    """Reads blocks out of an open snapshot, in the lifter's time zone."""

    def __init__(self, db: sqlite3.Connection, local_date: Callable[[Any], datetime.date | None]) -> None:
        self._db = db
        self._local_date = local_date

    def block_rows(self) -> list[sqlite3.Row]:
        return list(self._db.execute(
            "SELECT id, notes, startDate, endDate FROM block "
            "ORDER BY startDate IS NULL, startDate DESC"
        ))

    def current_block_id(self, today: datetime.date) -> str | None:
        """The last block whose start is on or before today — `WorkoutPlan.currentBlock`."""
        current: tuple[datetime.date, str] | None = None
        for row in self.block_rows():
            start = self._local_date(row["startDate"])
            if start is not None and start <= today and (current is None or start > current[0]):
                current = (start, row["id"])
        return current[1] if current else None

    def load(self, block_id: str) -> Block | None:
        row = self._db.execute(
            "SELECT id, notes, startDate, endDate FROM block WHERE id = ?", (block_id,)
        ).fetchone()
        if row is None:
            return None
        days: list[PlanDay] = []
        for w in self._db.execute(
            "SELECT id, date, notes, skippedAt FROM plannedWorkout WHERE blockId = ?", (block_id,)
        ):
            date = self._local_date(w["date"])
            if date is None:
                continue
            days.append(PlanDay(w["id"], date, w["notes"], w["skippedAt"] is not None, self._groups(w["id"])))
        days.sort(key=lambda d: d.date)
        rest = {r["setType"]: int(r["seconds"]) for r in self._db.execute(
            "SELECT setType, seconds FROM blockDefaultRest WHERE blockId = ?", (block_id,)
        )}
        return Block(
            id=row["id"], name=row["notes"], start=self._local_date(row["startDate"]),
            end=self._local_date(row["endDate"]), days=days, rest_defaults=rest,
        )

    def _groups(self, planned_workout_id: str) -> list[list[PlanExercise]]:
        groups: dict[int, list[PlanExercise]] = {}
        for e in self._db.execute(
            "SELECT pe.id, pe.exerciseId, pe.groupIndex, pe.effortRPE, pe.notes, pe.variant, "
            "  x.name, x.sourceSlug, x.isOpenChoice, x.muscleGroup, x.suggestions "
            "FROM plannedExercise pe JOIN exercise x ON x.id = pe.exerciseId "
            "WHERE pe.plannedWorkoutId = ? ORDER BY pe.groupIndex, pe.position",
            (planned_workout_id,),
        ):
            exercise = PlanExercise(
                exercise_id=int(e["exerciseId"]), name=e["name"], variant=e["variant"], slug=e["sourceSlug"],
                open_choice=bool(e["isOpenChoice"]), muscle_group=e["muscleGroup"],
                suggestions=_string_list(e["suggestions"]), rpe=e["effortRPE"], notes=e["notes"],
            )
            for s in self._db.execute(
                "SELECT setCount, reps, setType, loadKind, loadValue, loadUnit, loadMaxRef, effortRPE, restTime, notes "
                "FROM plannedSet WHERE plannedExerciseId = ? ORDER BY position",
                (e["id"],),
            ):
                exercise.sets.append(PlanSet(
                    count=int(s["setCount"] or 1), reps=s["reps"], set_type=s["setType"] or "working",
                    load_kind=s["loadKind"], load_value=s["loadValue"], load_unit=s["loadUnit"],
                    max_ref=s["loadMaxRef"], rpe=s["effortRPE"], rest=s["restTime"], notes=s["notes"],
                ))
            groups.setdefault(int(e["groupIndex"]), []).append(exercise)
        return [groups[i] for i in sorted(groups)]

    def trained_dates(self) -> set[datetime.date]:
        """Local days with a finished workout on them."""
        out = set()
        for row in self._db.execute("SELECT startTime FROM workout WHERE endTime IS NOT NULL"):
            day = self._local_date(row["startTime"])
            if day is not None:
                out.add(day)
        return out

    def maxes(self) -> "Maxes":
        goals = {int(r["exerciseId"]): (float(r["value"]), r["unit"]) for r in self._db.execute(
            "SELECT exerciseId, value, unit FROM goalMax"
        )}
        achieved: dict[int, tuple[float, str]] = {}
        for r in self._db.execute("SELECT exerciseId, value, unit FROM achievedMax"):
            current = achieved.get(int(r["exerciseId"]))
            if current is None or _kg(float(r["value"]), r["unit"]) > _kg(*current):
                achieved[int(r["exerciseId"])] = (float(r["value"]), r["unit"])
        return Maxes(goals, achieved)


@dataclass
class Maxes:
    goal: dict[int, tuple[float, str]]
    achieved: dict[int, tuple[float, str]]

    def resolve(self, exercise_id: int, percent: float, reference: str | None) -> tuple[float, str] | None:
        """`LoadPrescription.resolvedWeight`: max × percent, to the plate increment."""
        found = (self.achieved if reference == "achieved" else self.goal if reference == "goal" else {}).get(exercise_id)
        if found is None:
            return None
        value, unit = found
        increment = 2.5 if unit == "kg" else 5.0
        return math.floor(value * percent / increment + 0.5) * increment, unit


# ── Rendering ────────────────────────────────────────────────────────────────


class PlanTools:
    """The two plan tools, given an open snapshot and the lifter's calendar."""

    def __init__(
        self,
        db: sqlite3.Connection,
        local_date: Callable[[Any], datetime.date | None],
        today: datetime.date,
        logged_sets: Callable[[datetime.date], list[tuple[str, str]]],
    ) -> None:
        self._source = PlanSource(db, local_date)
        self._today = today
        self._logged_sets = logged_sets

    def training_plan(self, args: dict[str, Any]) -> str:
        rows = self._source.block_rows()
        if not rows:
            return "The lifter has no training blocks in the planner."
        current = self._source.current_block_id(self._today)
        trained = self._source.trained_dates()
        lines = [f"{len(rows)} block{'s' if len(rows) != 1 else ''}, newest first. Today is {_day(self._today)}.", ""]
        for row in rows[:8]:
            block = self._source.load(row["id"])
            if block is None:
                continue
            lines += self._block_summary(block, trained, is_current=block.id == current)
            lines.append("")
        if len(rows) > 8:
            lines.append(f"({len(rows) - 8} older blocks not shown.)")
        lines += self._goal_lines()
        return "\n".join(lines).rstrip()

    def _block_summary(self, block: Block, trained: set[datetime.date], is_current: bool) -> list[str]:
        head = f"- block_id {block.id} — {block.name or 'Untitled block'}"
        if is_current:
            head += " (CURRENT)"
        lines = [head]
        if block.start:
            span = f"  Starts {_day(block.start)}"
            if block.end:
                span += f", planned to end {_day(block.end)} ({block.planned_weeks} weeks)"
            lines.append(span)
            if is_current:
                lines.append(f"  Today falls in week {block.week_of(self._today)} of this block's calendar.")
        weeks = block.weeks()
        if not weeks:
            lines.append("  Nothing programmed.")
            return lines
        last_trained: PlanDay | None = None
        rendered: list[tuple[int, str]] = []
        for index, days in weeks.items():
            dates = sorted({d.date for d in days})
            done = [d for d in dates if d in trained]
            skipped = {d.date for d in days if d.skipped and d.date not in trained}
            for d in days:
                if d.date in trained:
                    last_trained = d
            text = f"{len(done)}/{len(dates)} days trained"
            if skipped:
                text += f", {len(skipped)} skipped"
            rendered.append((index, text))
        lines += [f"  {label}: {text}" for label, text in _collapse(rendered)]
        if last_trained is not None:
            lines.append(
                f"  Last trained programmed day: week {block.week_of(last_trained.date)}, "
                f"{_day(last_trained.date)}{' — ' + last_trained.label if last_trained.label else ''}."
            )
        else:
            lines.append("  No programmed day of this block has been trained.")
        return lines

    def _goal_lines(self) -> list[str]:
        db = self._source._db
        rows = list(db.execute(
            "SELECT e.id, e.name, g.value, g.unit FROM goalMax g JOIN exercise e ON e.id = g.exerciseId ORDER BY e.name"
        ))
        if not rows:
            return ["No goal maxes are set, so percentage-of-goal loads don't resolve to a weight."]
        return ["Goal maxes (what percentage-of-goal loads resolve against):"] + [
            f"- {r['id']} — {r['name']}: {_number(r['value'])} {r['unit']}" for r in rows
        ]

    def plan_week(self, args: dict[str, Any]) -> str:
        block_id = args.get("block_id") or self._source.current_block_id(self._today)
        if not block_id:
            return "There's no current block. Use training_plan to find a block_id."
        block = self._source.load(str(block_id))
        if block is None:
            return "No block has that block_id. Use training_plan to list them."
        weeks = block.weeks()
        if not weeks:
            return f"{block.name or 'That block'} has nothing programmed."
        first = _int(args.get("week"), 0)
        last = _int(args.get("through_week"), first)
        if first not in weeks:
            return f"Week {first} has nothing programmed. This block has weeks {_ranges(list(weeks))}."
        last = min(max(last, first), first + MAX_WEEKS_PER_CALL - 1)
        include_logged = args.get("include_logged", True) is not False
        trained = self._source.trained_dates()
        maxes = self._source.maxes()
        lines = [f"{block.name or 'Block'} (block_id {block.id})."]
        for index in range(first, last + 1):
            days = weeks.get(index)
            if not days:
                continue
            lines += ["", f"WEEK {index}"]
            for day in days:
                lines += self._day_lines(day, day.date in trained, include_logged, maxes, block)
        if last < max(weeks):
            lines += ["", f"(The block continues to week {max(weeks)}.)"]
        return "\n".join(lines)

    def _day_lines(self, day: PlanDay, trained: bool, include_logged: bool, maxes: Maxes, block: Block) -> list[str]:
        status = "trained" if trained else ("skipped" if day.skipped else ("upcoming" if day.date >= self._today else "not trained"))
        lines = [f"{_day(day.date)} — {day.label or 'Workout'} [{status}]"]
        number = 0
        for group in day.groups:
            number += 1
            for position, exercise in enumerate(group):
                tag = f"{number}{'abcdefgh'[position]}" if len(group) > 1 else str(number)
                lines.append(f"  {tag}. {self._exercise_head(exercise)}")
                for s in exercise.sets:
                    lines.append(f"      {self._set_text(s, exercise, maxes, block)}")
        if trained and include_logged:
            logged = self._logged_sets(day.date)
            if logged:
                lines.append("  Logged that day:")
                lines += [f"    {name}: {sets}" for name, sets in logged]
        return lines

    @staticmethod
    def _exercise_head(e: PlanExercise) -> str:
        if e.open_choice:
            ident = f"open choice — {e.muscle_group}"
            if e.suggestions:
                ident += f"; suggested: {', '.join(e.suggestions)}"
        else:
            ident = f"exercise_id {e.exercise_id}" + (f", {e.slug}" if e.slug else "")
            if e.variant and e.variant != e.name:
                ident += f", catalog: {e.name}"
        head = f"{e.display_name} [{ident}]"
        if e.rpe is not None:
            head += f" RPE {_number(e.rpe)}"
        if e.notes:
            head += f" — note: {e.notes}"
        return head

    @staticmethod
    def _set_text(s: PlanSet, e: PlanExercise, maxes: Maxes, block: Block) -> str:
        text = f"{s.count}×{s.reps if s.reps is not None else '?'}"
        if s.load_kind == "absolute" and s.load_value is not None:
            text += f" @ {_number(s.load_value)} {s.load_unit or 'lb'}"
        elif s.load_kind == "percentOf" and s.load_value is not None:
            percent = f"{_number(round(s.load_value * 100, 2))}% of {s.max_ref or 'goal'} max"
            resolved = maxes.resolve(e.exercise_id, s.load_value, s.max_ref)
            text += f" @ {percent} (= {_number(resolved[0])} {resolved[1]})" if resolved else f" @ {percent} (no {s.max_ref} max recorded, so no weight)"
        if s.rpe is not None:
            text += f", RPE {_number(s.rpe)}"
        if s.set_type != "working":
            text += f", {s.set_type}"
        if s.rest is not None:
            text += f", rest {s.rest // 60}:{s.rest % 60:02d}"
        if s.notes:
            text += f" — {s.notes}"
        return text


# ── Helpers ──────────────────────────────────────────────────────────────────


def _collapse(weeks: list[tuple[int, str]]) -> list[tuple[str, str]]:
    """Runs of consecutive weeks with the same summary read as one line —
    six identical "0/6 days trained" lines say less than "Weeks 7–12"."""
    out: list[tuple[str, str]] = []
    run: list[int] = []
    for i, (index, text) in enumerate(weeks):
        run.append(index)
        nxt = weeks[i + 1] if i + 1 < len(weeks) else None
        if nxt is None or nxt[1] != text or nxt[0] != index + 1:
            out.append((f"Week {run[0]}" if len(run) == 1 else f"Weeks {run[0]}–{run[-1]}", text))
            run = []
    return out


def _ranges(numbers: list[int]) -> str:
    return ", ".join(label.removeprefix("Weeks ").removeprefix("Week ") for label, _ in _collapse([(n, "") for n in numbers]))


def _day(day: datetime.date) -> str:
    return day.strftime("%a %Y-%m-%d")


def _kg(value: float, unit: str | None) -> float:
    return value if unit == "kg" else value / 2.20462


def _string_list(stored: Any) -> list[str]:
    if not stored:
        return []
    try:
        value = json.loads(stored)
    except (TypeError, ValueError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _number(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    return str(int(number)) if number == int(number) else f"{number:g}"


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
