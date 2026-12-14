"""The coach proposes a training block (Roadmap 2.3: drafts).

The coach still writes nothing (Core Tenets §1, §8). What it can do now is
*propose*: hand back, beside its reply, a complete program in the app's own
language (`Resources/Block1.json`'s shape), which the phone shows the lifter
and, only if they tap Accept, loads through `ProgramLoader` as a new block.
The proposal and the decision are two events with the lifter's tap between
them.

**The coach describes changes; this module writes the program.** A 12-week
block is ~100 KB of JSON, and a reply has an 8,000-token budget inside a
120-second function, so the coach can't retype one, and shouldn't: the job is
almost always "this block, from where I left off, adjusted". So the tool takes
a source block, a range of its weeks, and a short ordered list of edits —
scale a lift's loads, set a prescription, swap or add an exercise, insert a
deload week — and this applies them to the snapshot's copy of the block.

**An edit that matches nothing is an error, not a no-op.** "Scale the squat
by 0.9" that silently touched no sets would leave the coach telling the lifter
about a change the program doesn't contain. Every edit reports what it
touched, and the tool fails with the reason when one touches nothing; the
coach reads that and fixes the call.

**Nothing here guesses at an exercise.** Exercises are named by the
`exercise_id`s the plan and log tools show; an id not in the lifter's catalog
is refused (Concepts.md, "Programs name exercises, they don't describe them").

**What the lifter reviews is computed, not written by the model.** The
summary under the reply — each main lift's top set, week by week, at the
weight it resolves to — is rendered here from the program itself, so it
cannot disagree with what Accept would load.
"""

from __future__ import annotations

import copy
import datetime
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from .plan_tools import Block, Maxes, PlanExercise, PlanSet, PlanSource

#: Bounds on what a proposal may say — beyond these it's a mistake, not a program.
MAX_WEEKS = 26
MAX_CHANGES = 40
PERCENT_RANGE = (20.0, 110.0)
FACTOR_RANGE = (0.5, 1.5)
SET_TYPES = ("warmup", "working", "drop")
LOAD_KINDS = ("absolute", "percent_of_goal", "percent_of_achieved")

_SELECTOR = {
    "exercise_id": {"type": "integer", "description": "Which exercise, by the exercise_id plan_week shows."},
    "variant": {
        "type": "string",
        "description": "Narrow to entries whose name contains this (case-insensitive) — e.g. 'back-off' when "
                       "heavy and back-off bench share an exercise_id.",
    },
    "weeks": {
        "type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2,
        "description": "[first, last] week of the NEW block this applies to. Default: every week.",
    },
    "days": {
        "type": "array", "items": {"type": "integer"},
        "description": "Days of the week, 1–7, counted from the block's first day. Default: every day.",
    },
}

_LOAD = {
    "type": "object",
    "description": "kind absolute takes weight and unit; the percent kinds take percent (72.5 means 72.5%).",
    "properties": {
        "kind": {"type": "string", "enum": list(LOAD_KINDS)},
        "percent": {"type": "number"},
        "weight": {"type": "number"},
        "unit": {"type": "string", "enum": ["lb", "kg"]},
    },
    "required": ["kind"],
}

_SET = {
    "type": "object",
    "properties": {
        "count": {"type": "integer", "description": "How many identical sets. Default 1."},
        "reps": {"type": "integer"},
        "type": {"type": "string", "enum": list(SET_TYPES)},
        "load": _LOAD,
        "rpe": {"type": "number", "description": "Only where this set's RPE differs from the exercise's."},
        "rest_seconds": {"type": "integer"},
        "notes": {"type": "string"},
    },
}

_EXERCISE = {
    "type": "object",
    "description": "An exercise to program. Name it by exercise_id, or give open_choice for a slot the lifter fills.",
    "properties": {
        "exercise_id": {"type": "integer"},
        "open_choice": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "muscle_group": {"type": "string"},
                "suggestions": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["name", "muscle_group"],
        },
        "variant": {"type": "string", "description": "The program's wording, e.g. 'Squat — paused (2s)'."},
        "rpe": {"type": "number"},
        "notes": {"type": "string"},
        "superset_with_previous": {"type": "boolean"},
        "sets": {"type": "array", "items": _SET},
    },
    "required": ["sets"],
}

TOOL: dict[str, Any] = {
    "name": "propose_block",
    "description": (
        "Propose a new training block for the lifter to review. Nothing changes unless they accept it in the "
        "app; then it becomes a new block starting on a date they pick, and their old block and log are "
        "untouched. Build it from an existing block (training_plan gives block_ids): the weeks from_week to "
        "through_week are copied and renumbered from week 1, then `changes` apply in order. Week numbers in "
        "changes refer to the NEW block as it stands when that change applies. Ops:\n"
        "- scale_load {selector…, factor}: multiply loads (percentages and absolute weights) — e.g. 0.9.\n"
        "- set_load {selector…, load, set_type?}: replace the load on matching sets (default: working sets).\n"
        "- set_sets {selector…, sets}: replace an exercise's whole prescription.\n"
        "- set_rpe {selector…, rpe}: the exercise-level RPE target.\n"
        "- set_notes {selector…, notes}: the programmed note ('' clears it).\n"
        "- replace_exercise {selector…, with}: swap in another exercise (an _EXERCISE without sets keeps "
        "the old sets).\n"
        "- remove_exercise {selector…}.\n"
        "- add_exercise {weeks?, days, position?, exercise}: position is 1-based in the day; default last.\n"
        "- remove_day {weeks?, days}.\n"
        "- add_day {weeks?, days, label, exercises}.\n"
        "- insert_week {after_week, copy_of_week}: a copy of a week, inserted; later weeks shift.\n"
        "- remove_week {week}: later weeks shift back.\n"
        "Selector fields: exercise_id, variant, weeks, days. Each change must match something or the call "
        "fails with the reason — fix it and call again. Calling again replaces the earlier proposal. "
        "Day labels starting 'Week N' are renumbered for you."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "The new block's name."},
            "rationale": {
                "type": "string",
                "description": "Two or three sentences for the lifter: what changed from the source and why.",
            },
            "source_block_id": {"type": "string"},
            "from_week": {"type": "integer", "description": "First week of the source block to carry over."},
            "through_week": {"type": "integer", "description": "Last week to carry over. Default: its last week."},
            "start_date": {"type": "string", "description": "Suggested start, YYYY-MM-DD. The lifter can change it."},
            "changes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": [
                            "scale_load", "set_load", "set_sets", "set_rpe", "set_notes", "replace_exercise",
                            "remove_exercise", "add_exercise", "remove_day", "add_day", "insert_week",
                            "remove_week",
                        ]},
                        **_SELECTOR,
                        "factor": {"type": "number"},
                        "load": _LOAD,
                        "set_type": {"type": "string", "enum": list(SET_TYPES)},
                        "sets": {"type": "array", "items": _SET},
                        "rpe": {"type": "number"},
                        "notes": {"type": "string"},
                        "with": _EXERCISE,
                        "exercise": _EXERCISE,
                        "exercises": {"type": "array", "items": _EXERCISE},
                        "position": {"type": "integer"},
                        "label": {"type": "string"},
                        "after_week": {"type": "integer"},
                        "copy_of_week": {"type": "integer"},
                        "week": {"type": "integer"},
                    },
                    "required": ["op"],
                },
            },
            "goal_maxes": {
                "type": "array",
                "description": (
                    "Only if the lifter wants their goal maxes changed. A goal max is the target the block "
                    "builds toward; to meet the lifter where they are now, change the percentages, not the goal."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "exercise_id": {"type": "integer"},
                        "weight": {"type": "number"},
                        "unit": {"type": "string", "enum": ["lb", "kg"]},
                    },
                    "required": ["exercise_id", "weight", "unit"],
                },
            },
        },
        "required": ["name", "rationale", "source_block_id", "from_week"],
        "additionalProperties": False,
    },
}

NAMES = frozenset({TOOL["name"]})

_SELECTOR_OPS = frozenset({"scale_load", "set_load", "set_sets", "set_rpe", "set_notes", "replace_exercise",
                           "remove_exercise"})


class ProposalError(Exception):
    """A proposal that can't be built as asked. The message goes back to the
    coach, so it says what to fix."""


# ── The draft: a block in week/day coordinates ───────────────────────────────


@dataclass
class DraftDay:
    week: int
    day: int
    label: str | None
    groups: list[list[PlanExercise]] = field(default_factory=list)


@dataclass
class Draft:
    days: list[DraftDay]

    @property
    def weeks(self) -> int:
        return max((d.week for d in self.days), default=0)

    def select_days(self, weeks: Any, days: Any) -> list[DraftDay]:
        first, last = _week_range(weeks, self.weeks)
        wanted = days if isinstance(days, set) else _day_set(days)
        return [d for d in self.days if first <= d.week <= last and (wanted is None or d.day in wanted)]

    def sort(self) -> None:
        self.days.sort(key=lambda d: (d.week, d.day))


@dataclass
class Proposal:
    id: str
    name: str
    rationale: str
    source_block_id: str
    source_name: str | None
    from_week: int
    through_week: int
    start_date: str | None
    program: dict[str, Any]
    summary: list[str]
    goal_changes: list[str]

    def as_body(self) -> dict[str, Any]:
        """What travels to the phone beside the reply."""
        return {
            "id": self.id,
            "name": self.name,
            "rationale": self.rationale,
            "sourceBlockId": self.source_block_id,
            "fromWeek": self.from_week,
            "throughWeek": self.through_week,
            "startDate": self.start_date,
            "summary": self.summary,
            "program": self.program,
        }


# ── The tool ─────────────────────────────────────────────────────────────────


class ProposalDesk:
    """Runs `propose_block` calls against the snapshot a `LogReader` opened.

    Holds the latest valid proposal of the turn: calling again replaces it,
    and a call that fails leaves the previous one standing."""

    def __init__(self, reader: Any) -> None:
        self._reader = reader
        self.proposal: Proposal | None = None

    def run(self, name: str, tool_input: Any) -> tuple[str, bool]:
        if name not in NAMES:
            return f"Unknown tool {name!r}.", True
        if (unavailable := self._reader.ensure()) is not None:
            text, _ = unavailable
            return f"Can't propose a block without reading the plan: {text}", True
        args = tool_input if isinstance(tool_input, dict) else {}
        try:
            proposal, report = build(self._reader.plan_source(), args, self._reader.today())
        except ProposalError as error:
            return f"Not proposed: {error}", True
        self.proposal = proposal
        return "\n".join([
            f"Proposed (built from the plan as of {self._reader.as_of}). The lifter sees this under your "
            "reply with an Accept button; nothing has changed until they accept, so don't say it has.",
            "",
            "What each change touched:",
            *[f"- {line}" for line in report],
            "",
            "What the lifter will see:",
            *proposal.summary,
        ]), False


def build(source: PlanSource, args: dict[str, Any], today: datetime.date) -> tuple[Proposal, list[str]]:
    """`(proposal, one line per change saying what it touched)`."""
    name = _text(args.get("name"), "name", limit=80)
    rationale = _text(args.get("rationale"), "rationale", limit=600)
    block_id = str(args.get("source_block_id") or "")
    block = source.load(block_id)
    if block is None:
        raise ProposalError(f"No block has block_id {block_id!r}. Use training_plan to find it.")
    weeks = block.weeks()
    if not weeks:
        raise ProposalError("That block has nothing programmed to build from.")
    from_week = _int(args.get("from_week"), "from_week")
    through_week = _int(args.get("through_week"), "through_week") if args.get("through_week") is not None else max(weeks)
    if from_week not in weeks:
        raise ProposalError(f"from_week {from_week} has nothing programmed; the block has weeks {min(weeks)}–{max(weeks)}.")
    if through_week < from_week or through_week > max(weeks):
        raise ProposalError(f"through_week must be between {from_week} and {max(weeks)}.")

    draft = _carry(block, from_week, through_week)
    catalog = _Catalog(source)
    changes = args.get("changes") or []
    if not isinstance(changes, list) or len(changes) > MAX_CHANGES:
        raise ProposalError(f"changes must be a list of at most {MAX_CHANGES}.")
    report = []
    for index, change in enumerate(changes, start=1):
        if not isinstance(change, dict):
            raise ProposalError(f"Change {index} isn't an object.")
        try:
            report.append(f"{index}. {_apply(draft, change, catalog)}")
        except ProposalError as error:
            raise ProposalError(f"change {index} ({change.get('op')}): {error}") from None
    draft.days = [d for d in draft.days if d.groups]
    if not draft.days:
        raise ProposalError("The result has no programmed days.")
    if draft.weeks > MAX_WEEKS:
        raise ProposalError(f"The result is {draft.weeks} weeks; at most {MAX_WEEKS}.")
    _renumber_labels(draft)

    maxes = source.maxes()
    goal_entries, goal_changes = _goals(args.get("goal_maxes"), catalog, maxes)
    start = args.get("start_date")
    start_date = None
    if start:
        try:
            start_date = datetime.date.fromisoformat(str(start)).isoformat()
        except ValueError:
            raise ProposalError("start_date must be YYYY-MM-DD.") from None

    if start_date is None and block.anchor is not None:
        # The next day on the source's weekday, so a program written Monday
        # to Sunday still starts on a Monday unless someone says otherwise.
        start_date = (today + datetime.timedelta(days=(block.anchor.weekday() - today.weekday()) % 7)).isoformat()

    program = _program(name, draft, block, goal_entries, catalog)
    preview = Maxes(dict(maxes.goal), dict(maxes.achieved))
    for exercise_id, weight, unit in (g[:3] for g in goal_entries):
        preview.goal[exercise_id] = (weight, unit)
    summary = _summary(draft, block, from_week, through_week, preview, goal_changes, report_count=len(report))
    proposal = Proposal(
        id=str(uuid.uuid4()), name=name, rationale=rationale, source_block_id=block.id, source_name=block.name,
        from_week=from_week, through_week=through_week, start_date=start_date, program=program,
        summary=summary, goal_changes=goal_changes,
    )
    return proposal, report or ["(no changes — the weeks are carried over as they are)"]


# ── Carrying weeks over ──────────────────────────────────────────────────────


def _carry(block: Block, first: int, last: int) -> Draft:
    anchor = block.anchor
    assert anchor is not None
    days = []
    for week, planned in block.weeks().items():
        if not first <= week <= last:
            continue
        for day in planned:
            days.append(DraftDay(
                week=week - first + 1,
                day=(day.date - anchor).days % 7 + 1,
                label=day.label,
                groups=copy.deepcopy(day.groups),
            ))
    draft = Draft(days)
    draft.sort()
    return draft


def _renumber_labels(draft: Draft) -> None:
    """"Week 6 Mon - Squat" carried to week 1 reads "Week 1 Mon - Squat"."""
    for day in draft.days:
        if day.label:
            day.label = re.sub(r"^(Week|Wk)\s*\d+", lambda m: f"{m.group(1)} {day.week}", day.label)


# ── Applying one change ──────────────────────────────────────────────────────


def _apply(draft: Draft, change: dict[str, Any], catalog: "_Catalog") -> str:
    op = change.get("op")
    if op == "insert_week":
        after = _int(change.get("after_week"), "after_week")
        source_week = _int(change.get("copy_of_week"), "copy_of_week")
        if not 0 <= after <= draft.weeks:
            raise ProposalError(f"after_week must be 0–{draft.weeks}.")
        copied = [d for d in draft.days if d.week == source_week]
        if not copied:
            raise ProposalError(f"week {source_week} has nothing to copy.")
        for d in draft.days:
            if d.week > after:
                d.week += 1
        draft.days += [DraftDay(after + 1, d.day, d.label, copy.deepcopy(d.groups)) for d in copied]
        draft.sort()
        return f"inserted a copy of week {source_week} as week {after + 1} ({len(copied)} days)"
    if op == "remove_week":
        week = _int(change.get("week"), "week")
        removed = [d for d in draft.days if d.week == week]
        if not removed:
            raise ProposalError(f"week {week} has nothing programmed.")
        draft.days = [d for d in draft.days if d.week != week]
        for d in draft.days:
            if d.week > week:
                d.week -= 1
        return f"removed week {week} ({len(removed)} days); later weeks moved up"
    if op == "remove_day":
        days = draft.select_days(change.get("weeks"), _required_days(change))
        if not days:
            raise ProposalError("no programmed day matches.")
        draft.days = [d for d in draft.days if d not in days]
        return f"removed {len(days)} days"
    if op == "add_day":
        first, last = _week_range(change.get("weeks"), draft.weeks)
        wanted = _required_days(change)
        exercises = change.get("exercises")
        if not isinstance(exercises, list) or not exercises:
            raise ProposalError("add_day needs exercises.")
        groups = _groups([catalog.exercise(e, needs_sets=True) for e in exercises], exercises)
        added = 0
        for week in range(first, last + 1):
            for day in wanted:
                if any(d.week == week and d.day == day for d in draft.days):
                    raise ProposalError(f"week {week} day {day} already has a workout; use add_exercise.")
                draft.days.append(DraftDay(week, day, _text(change.get("label"), "label", limit=80),
                                           copy.deepcopy(groups)))
                added += 1
        draft.sort()
        return f"added {added} days"
    if op == "add_exercise":
        days = draft.select_days(change.get("weeks"), _required_days(change))
        if not days:
            raise ProposalError("no programmed day matches; add_day creates a new one.")
        spec = change.get("exercise")
        exercise = catalog.exercise(spec, needs_sets=True)
        position = change.get("position")
        for day in days:
            group = [copy.deepcopy(exercise)]
            if isinstance(spec, dict) and spec.get("superset_with_previous") and day.groups:
                index = len(day.groups) - 1 if position is None else max(0, min(_int(position, "position") - 2, len(day.groups) - 1))
                day.groups[index].append(group[0])
            else:
                index = len(day.groups) if position is None else max(0, min(_int(position, "position") - 1, len(day.groups)))
                day.groups.insert(index, group)
        return f"added {exercise.variant or exercise.name} to {len(days)} days"

    # Everything else edits exercises picked by a selector.
    if op not in _SELECTOR_OPS:
        raise ProposalError(f"unknown op {op!r}.")
    targets = _targets(draft, change)
    if op == "remove_exercise":
        for day, group, exercise in targets:
            group.remove(exercise)
            if not group:
                day.groups.remove(group)
        return f"removed {len(targets)} entries ({_where(targets)})"
    if op == "replace_exercise":
        spec = change.get("with")
        replacement = catalog.exercise(spec, needs_sets=False)
        keeps_sets = not (isinstance(spec, dict) and spec.get("sets"))
        for _, group, exercise in targets:
            new = copy.deepcopy(replacement)
            if keeps_sets:
                new.sets = copy.deepcopy(exercise.sets)
                if new.rpe is None:
                    new.rpe = exercise.rpe
                if new.notes is None:
                    new.notes = exercise.notes
            group[group.index(exercise)] = new
        return f"replaced {len(targets)} entries with {replacement.variant or replacement.name} ({_where(targets)})"
    if op == "set_rpe":
        rpe = _rpe(change.get("rpe"))
        for _, _, exercise in targets:
            exercise.rpe = rpe
        return f"set RPE {_num(rpe)} on {len(targets)} entries ({_where(targets)})"
    if op == "set_notes":
        notes = str(change.get("notes") or "").strip() or None
        for _, _, exercise in targets:
            exercise.notes = notes
        return f"{'set' if notes else 'cleared'} the note on {len(targets)} entries ({_where(targets)})"
    if op == "set_sets":
        sets = _sets(change.get("sets"))
        for _, _, exercise in targets:
            exercise.sets = copy.deepcopy(sets)
        return f"replaced the sets of {len(targets)} entries ({_where(targets)})"
    if op == "scale_load":
        factor = _number(change.get("factor"), "factor", *FACTOR_RANGE)
        touched = 0
        for _, _, exercise in targets:
            for s in exercise.sets:
                if s.load_kind == "percentOf" and s.load_value is not None:
                    s.load_value = _round_percent(s.load_value * factor)
                    _check_percent(s.load_value * 100)
                    touched += s.count
                elif s.load_kind == "absolute" and s.load_value is not None:
                    s.load_value = _round_plate(s.load_value * factor, s.load_unit)
                    touched += s.count
        if not touched:
            raise ProposalError(f"the matching entries ({_where(targets)}) have no loads to scale.")
        return f"scaled {touched} sets by {_num(factor)} ({_where(targets)})"
    if op == "set_load":
        load = _load(change.get("load"))
        set_type = str(change.get("set_type") or "working")
        touched = 0
        for _, _, exercise in targets:
            for s in exercise.sets:
                if s.set_type == set_type:
                    s.load_kind, s.load_value, s.load_unit, s.max_ref = load
                    touched += s.count
        if not touched:
            raise ProposalError(f"the matching entries ({_where(targets)}) have no {set_type} sets.")
        return f"set the load on {touched} {set_type} sets ({_where(targets)})"
    raise ProposalError(f"unknown op {op!r}.")


def _targets(draft: Draft, change: dict[str, Any]) -> list[tuple[DraftDay, list[PlanExercise], PlanExercise]]:
    if change.get("exercise_id") is None:
        raise ProposalError("needs an exercise_id to say which exercise.")
    exercise_id = _int(change.get("exercise_id"), "exercise_id")
    variant = str(change.get("variant") or "").strip().lower()
    out = []
    for day in draft.select_days(change.get("weeks"), change.get("days")):
        for group in day.groups:
            for exercise in group:
                if exercise.exercise_id != exercise_id:
                    continue
                if variant and variant not in (exercise.variant or exercise.name).lower():
                    continue
                out.append((day, group, exercise))
    if not out:
        scope = f"exercise_id {exercise_id}" + (f" with {change.get('variant')!r} in its name" if variant else "")
        raise ProposalError(f"nothing in the selected weeks/days matches {scope}.")
    return out


def _where(targets: list[tuple[DraftDay, Any, Any]]) -> str:
    weeks = sorted({d.week for d, _, _ in targets})
    span = f"week {weeks[0]}" if len(weeks) == 1 else f"weeks {weeks[0]}–{weeks[-1]}"
    return f"{len(targets)} × in {span}"


# ── Building blocks ──────────────────────────────────────────────────────────


class _Catalog:
    """Exercises the lifter's database actually has, by id."""

    def __init__(self, source: PlanSource) -> None:
        self._db = source._db
        self.open_slots: dict[str, PlanExercise] = {}

    def row(self, exercise_id: int) -> Any:
        row = self._db.execute(
            "SELECT id, name, muscleGroup, sourceSlug, isOpenChoice, suggestions FROM exercise WHERE id = ?",
            (exercise_id,),
        ).fetchone()
        if row is None:
            raise ProposalError(f"exercise_id {exercise_id} isn't in the lifter's catalog.")
        return row

    def exercise(self, spec: Any, needs_sets: bool) -> PlanExercise:
        if not isinstance(spec, dict):
            raise ProposalError("an exercise must be an object with exercise_id or open_choice.")
        if spec.get("exercise_id") is not None:
            row = self.row(_int(spec.get("exercise_id"), "exercise_id"))
            if row["isOpenChoice"]:
                raise ProposalError(f"exercise_id {row['id']} is an open slot; use open_choice to program one.")
            exercise = PlanExercise(
                exercise_id=int(row["id"]), name=row["name"], variant=None, slug=row["sourceSlug"],
                open_choice=False, muscle_group=row["muscleGroup"], suggestions=[], rpe=None, notes=None,
            )
        elif isinstance(spec.get("open_choice"), dict):
            slot = spec["open_choice"]
            name = _text(slot.get("name"), "open_choice.name", limit=60)
            group = _text(slot.get("muscle_group"), "open_choice.muscle_group", limit=40)
            suggestions = [str(s).strip() for s in slot.get("suggestions") or [] if str(s).strip()][:8]
            existing = self._db.execute(
                "SELECT id, muscleGroup, suggestions FROM exercise WHERE name = ? AND isOpenChoice = 1", (name,)
            ).fetchone()
            exercise = PlanExercise(
                # An existing slot is reused by name, as ProgramLoader does; a
                # new one has no id until the phone mints it.
                exercise_id=int(existing["id"]) if existing else -1, name=name, variant=None, slug=None,
                open_choice=True, muscle_group=existing["muscleGroup"] if existing else group,
                suggestions=suggestions, rpe=None, notes=None,
            )
        else:
            raise ProposalError("an exercise needs exercise_id or open_choice.")
        if spec.get("variant"):
            exercise.variant = _text(spec.get("variant"), "variant", limit=80)
        if spec.get("rpe") is not None:
            exercise.rpe = _rpe(spec.get("rpe"))
        if spec.get("notes"):
            exercise.notes = _text(spec.get("notes"), "notes", limit=600)
        if spec.get("sets"):
            exercise.sets = _sets(spec.get("sets"))
        elif needs_sets:
            raise ProposalError(f"{exercise.variant or exercise.name} needs sets.")
        return exercise


def _groups(exercises: list[PlanExercise], specs: list[Any]) -> list[list[PlanExercise]]:
    groups: list[list[PlanExercise]] = []
    for exercise, spec in zip(exercises, specs):
        if groups and isinstance(spec, dict) and spec.get("superset_with_previous"):
            groups[-1].append(exercise)
        else:
            groups.append([exercise])
    return groups


def _sets(raw: Any) -> list[PlanSet]:
    if not isinstance(raw, list) or not raw:
        raise ProposalError("sets must be a non-empty list.")
    out = []
    for s in raw:
        if not isinstance(s, dict):
            raise ProposalError("each set must be an object.")
        count = _int(s.get("count", 1), "count")
        if not 1 <= count <= 20:
            raise ProposalError("count must be 1–20.")
        reps = None if s.get("reps") is None else _int(s.get("reps"), "reps")
        if reps is not None and not 1 <= reps <= 100:
            raise ProposalError("reps must be 1–100.")
        set_type = str(s.get("type") or "working")
        if set_type not in SET_TYPES:
            raise ProposalError(f"type must be one of {', '.join(SET_TYPES)}.")
        kind = value = unit = ref = None
        if s.get("load") is not None:
            kind, value, unit, ref = _load(s.get("load"))
        rest = None if s.get("rest_seconds") is None else _int(s.get("rest_seconds"), "rest_seconds")
        if rest is not None and not 0 <= rest <= 1800:
            raise ProposalError("rest_seconds must be 0–1800.")
        out.append(PlanSet(
            count=count, reps=reps, set_type=set_type, load_kind=kind, load_value=value, load_unit=unit,
            max_ref=ref, rpe=None if s.get("rpe") is None else _rpe(s.get("rpe")), rest=rest,
            notes=(str(s.get("notes")).strip() or None) if s.get("notes") else None,
        ))
    return out


def _load(raw: Any) -> tuple[str, float, str | None, str | None]:
    """`(loadKind, loadValue, loadUnit, loadMaxRef)`, as the plan stores them."""
    if not isinstance(raw, dict) or raw.get("kind") not in LOAD_KINDS:
        raise ProposalError(f"load.kind must be one of {', '.join(LOAD_KINDS)}.")
    if raw["kind"] == "absolute":
        unit = str(raw.get("unit") or "lb")
        if unit not in ("lb", "kg"):
            raise ProposalError("load.unit must be lb or kg.")
        weight = _number(raw.get("weight"), "load.weight", 0.0, 1500.0)
        return "absolute", weight, unit, None
    percent = _check_percent(_number(raw.get("percent"), "load.percent", -1e9, 1e9))
    return "percentOf", _round_percent(percent / 100), None, raw["kind"].removeprefix("percent_of_")


def _goals(raw: Any, catalog: _Catalog, maxes: Maxes) -> tuple[list[tuple[int, float, str, str]], list[str]]:
    if not raw:
        return [], []
    if not isinstance(raw, list):
        raise ProposalError("goal_maxes must be a list.")
    entries, lines = [], []
    for item in raw:
        if not isinstance(item, dict):
            raise ProposalError("each goal max must be an object.")
        row = catalog.row(_int(item.get("exercise_id"), "goal_maxes.exercise_id"))
        if not row["sourceSlug"]:
            raise ProposalError(f"{row['name']} isn't a catalog lift, so it can't carry a goal max in a proposal.")
        unit = str(item.get("unit") or "lb")
        if unit not in ("lb", "kg"):
            raise ProposalError("goal_maxes.unit must be lb or kg.")
        weight = _number(item.get("weight"), "goal_maxes.weight", 1.0, 1500.0)
        before = maxes.goal.get(int(row["id"]))
        was = f"{_num(before[0])} {before[1]}" if before else "none"
        lines.append(f"{row['name']}: {was} → {_num(weight)} {unit}")
        entries.append((int(row["id"]), weight, unit, row["sourceSlug"]))
    return entries, lines


# ── Writing the program file ─────────────────────────────────────────────────


def _program(name: str, draft: Draft, block: Block, goals: list[tuple[int, float, str, str]],
             catalog: _Catalog) -> dict[str, Any]:
    """The draft in `Block1.json`'s language — what `ProgramLoader` reads."""
    slots: dict[str, dict[str, Any]] = {}

    def entry(e: PlanExercise) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if e.open_choice:
            key = "slot-" + re.sub(r"[^a-z0-9]+", "-", e.name.lower()).strip("-")
            slots.setdefault(key, {"key": key, "name": e.name, "muscleGroup": e.muscle_group,
                                   "suggestions": e.suggestions})
            out["openChoice"] = key
        elif e.slug:
            out["exercise"] = e.slug
        else:
            # A lift the lifter's own database made (an imported name), with
            # no catalog slug. The phone loading this is the phone this id
            # came from.
            out["exerciseId"] = e.exercise_id
        if e.variant:
            out["variant"] = e.variant
        if e.rpe is not None:
            out["rpe"] = e.rpe
        if e.notes:
            out["notes"] = e.notes
        out["sets"] = [_set_entry(s) for s in e.sets]
        return out

    days = [{
        "week": d.week, "dayOfWeek": d.day, "label": d.label or f"Week {d.week} day {d.day}",
        "exercises": [[entry(e) for e in group] for group in d.groups],
    } for d in draft.days]
    program: dict[str, Any] = {
        "name": name,
        "weeks": draft.weeks,
        "goalMaxes": [{"weight": w, "unit": u, "exercises": [slug]} for _, w, u, slug in goals],
        "openChoiceExercises": list(slots.values()),
        "days": days,
    }
    if block.rest_defaults:
        program["defaultRestTimes"] = dict(block.rest_defaults)
    return program


def _set_entry(s: PlanSet) -> dict[str, Any]:
    out: dict[str, Any] = {"count": s.count}
    if s.reps is not None:
        out["reps"] = s.reps
    out["type"] = s.set_type
    if s.load_kind == "absolute" and s.load_value is not None:
        out["load"] = {"kind": "absolute", "value": s.load_value, "unit": s.load_unit or "lb"}
    elif s.load_kind == "percentOf" and s.load_value is not None:
        kind = "percentOfAchieved" if s.max_ref == "achieved" else "percentOfGoal"
        out["load"] = {"kind": kind, "value": s.load_value}
    if s.rpe is not None:
        out["rpe"] = s.rpe
    if s.rest is not None:
        out["restTime"] = s.rest
    if s.notes:
        out["notes"] = s.notes
    return out


# ── What the lifter reviews ──────────────────────────────────────────────────


def _summary(draft: Draft, block: Block, first: int, last: int, maxes: Maxes, goal_changes: list[str],
             report_count: int) -> list[str]:
    days_per_week = round(len(draft.days) / max(draft.weeks, 1))
    sets = sum(s.count for d in draft.days for g in d.groups for e in g for s in e.sets)
    span = f"week {first}" if first == last else f"weeks {first}–{last}"
    lines = [
        f"{draft.weeks} weeks · about {days_per_week} days a week · {sets} sets",
        f"From {span} of {block.name or 'your block'}"
        + (f", with {report_count} change{'s' if report_count != 1 else ''}" if report_count else ", unchanged"),
    ]
    # Main lifts: the ones carrying the most loaded sets, by top set each week.
    loaded: dict[tuple[int, str], int] = {}
    names: dict[tuple[int, str], str] = {}
    for d in draft.days:
        for g in d.groups:
            for e in g:
                n = sum(s.count for s in e.sets if s.load_kind and s.set_type != "warmup")
                if n:
                    key = (e.exercise_id, e.name)
                    loaded[key] = loaded.get(key, 0) + n
                    names.setdefault(key, _short(e.name))
    for key in sorted(loaded, key=lambda k: -loaded[k])[:5]:
        cells = []
        for week in range(1, draft.weeks + 1):
            best: tuple[float, str] | None = None
            for d in draft.days:
                if d.week != week:
                    continue
                for g in d.groups:
                    for e in g:
                        if (e.exercise_id, e.name) != key:
                            continue
                        for s in e.sets:
                            if s.set_type == "warmup" or not s.load_kind:
                                continue
                            weight = _resolved(s, e.exercise_id, maxes)
                            rank = weight[0] if weight else (s.load_value or 0) * 1000
                            if best is None or rank > best[0]:
                                best = (rank, _cell(s, weight))
            cells.append(f"W{week} {best[1]}" if best else f"W{week} —")
        lines.append(f"{names[key]}: " + " · ".join(cells))
    if goal_changes:
        lines.append("Goal maxes change: " + "; ".join(goal_changes))
    return lines


def _resolved(s: PlanSet, exercise_id: int, maxes: Maxes) -> tuple[float, str] | None:
    if s.load_kind == "absolute" and s.load_value is not None:
        return s.load_value, s.load_unit or "lb"
    if s.load_kind == "percentOf" and s.load_value is not None:
        return maxes.resolve(exercise_id, s.load_value, s.max_ref)
    return None


def _cell(s: PlanSet, weight: tuple[float, str] | None) -> str:
    shape = f"{s.count}×{s.reps if s.reps is not None else '?'}"
    if weight:
        return f"{shape} {_num(weight[0])}"
    return f"{shape} {_num((s.load_value or 0) * 100)}%"


def _short(name: str) -> str:
    """"Barbell Bench Press - Medium Grip" → "Barbell Bench Press"."""
    return name.split(" - ")[0]


# ── Validation helpers ───────────────────────────────────────────────────────


def _text(value: Any, name: str, limit: int) -> str:
    text = str(value or "").strip()
    if not text:
        raise ProposalError(f"{name} is required.")
    if len(text) > limit:
        raise ProposalError(f"{name} must be at most {limit} characters.")
    return text


def _int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ProposalError(f"{name} must be a whole number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ProposalError(f"{name} must be a whole number.") from None
    if number != int(number):
        raise ProposalError(f"{name} must be a whole number.")
    return int(number)


def _number(value: Any, name: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ProposalError(f"{name} must be a number.") from None
    if not math.isfinite(number) or not low <= number <= high:
        raise ProposalError(f"{name} must be between {_num(low)} and {_num(high)}.")
    return number


def _rpe(value: Any) -> float:
    rpe = _number(value, "rpe", 1.0, 10.0)
    if rpe * 2 != int(rpe * 2):
        raise ProposalError("rpe goes in half steps (7, 7.5, 8 …).")
    return rpe


def _check_percent(percent: float) -> float:
    if not PERCENT_RANGE[0] <= percent <= PERCENT_RANGE[1]:
        raise ProposalError(f"a percentage must be {_num(PERCENT_RANGE[0])}–{_num(PERCENT_RANGE[1])}% "
                            f"(got {_num(round(percent, 2))}%).")
    return percent


def _round_percent(fraction: float) -> float:
    """To the nearest half percent — the resolution a program is written in."""
    return math.floor(fraction * 200 + 0.5) / 200


def _round_plate(weight: float, unit: str | None) -> float:
    increment = 2.5 if unit == "kg" else 5.0
    return math.floor(weight / increment + 0.5) * increment


def _week_range(weeks: Any, total: int) -> tuple[int, int]:
    if weeks is None:
        return 1, total
    if not isinstance(weeks, list) or len(weeks) != 2:
        raise ProposalError("weeks must be [first, last].")
    first, last = _int(weeks[0], "weeks"), _int(weeks[1], "weeks")
    if first < 1 or last < first or last > total:
        raise ProposalError(f"weeks must fall within 1–{total} (the block as it stands).")
    return first, last


def _day_set(days: Any) -> set[int] | None:
    if days is None:
        return None
    if not isinstance(days, list) or not days:
        raise ProposalError("days must be a list of 1–7.")
    out = {_int(d, "days") for d in days}
    if not out <= set(range(1, 8)):
        raise ProposalError("days must be 1–7.")
    return out


def _required_days(change: dict[str, Any]) -> set[int]:
    days = _day_set(change.get("days"))
    if days is None:
        raise ProposalError("needs days.")
    return days


def _num(value: float) -> str:
    return str(int(value)) if float(value) == int(value) else f"{value:g}"
