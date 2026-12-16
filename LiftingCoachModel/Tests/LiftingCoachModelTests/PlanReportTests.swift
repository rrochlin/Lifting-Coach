import Foundation
import Testing
@testable import LiftingCoachModel

private let calendar: Calendar = {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "UTC")!
    return calendar
}()

private func day(_ month: Int, _ dayOfMonth: Int) -> Date {
    calendar.date(from: DateComponents(year: 2026, month: month, day: dayOfMonth))!
}

private let squat = Exercise(id: 1, name: "Barbell Squat", muscleGroup: "quadriceps")
private let bench = Exercise(id: 2, name: "Barbell Bench Press - Medium Grip", muscleGroup: "chest")
private let triceps = Exercise(id: 3, name: "Triceps", muscleGroup: "Triceps", isOpenChoice: true,
                               suggestions: ["Pushdown", "Overhead extension"])

private func lb(_ value: Double) -> Measurement<UnitMass> { Measurement(value: value, unit: .pounds) }

/// Two weeks, Monday and Thursday. Squat ramps 70% → 75% of a 500 lb goal
/// with a warmup in front; bench is a percentage of a goal nobody recorded;
/// triceps is an open slot superset with bench; week 2's Thursday is skipped.
private func block() -> WorkoutBlock {
    func monday(_ percent: Double) -> PlannedWorkout {
        PlannedWorkout(date: nil, exercises: [
            [PlannedExercise(exercise: squat, sets: [
                PlannedSet(count: 2, reps: 5, type: .warmup, load: .absolute(lb(135))),
                PlannedSet(count: 4, reps: 5, type: .working, load: .percentOf(percent, of: .goal), restTime: 180),
            ], effort: EffortTarget(rpe: 7), variant: "Squat — volume", notes: "brace <hard> & breathe")],
        ], notes: "Squat day")
    }
    func thursday(skipped: Bool) -> PlannedWorkout {
        PlannedWorkout(date: nil, exercises: [
            [PlannedExercise(exercise: bench, sets: [PlannedSet(count: 3, reps: 8, type: .working, load: .percentOf(0.7, of: .goal))]),
             PlannedExercise(exercise: triceps, sets: [PlannedSet(count: 3, reps: 12, type: .working)], effort: EffortTarget(rpe: 9))],
        ], notes: "Press day", skippedAt: skipped ? day(9, 17) : nil)
    }
    var program: [Date: [PlannedWorkout]] = [:]
    for (date, workout) in [(day(9, 7), monday(0.7)), (day(9, 10), thursday(skipped: false)),
                            (day(9, 14), monday(0.75)), (day(9, 17), thursday(skipped: true))] {
        var dated = workout
        dated.date = date
        program[date] = [dated]
    }
    return WorkoutBlock(program: program, startDate: day(9, 7), endDate: day(9, 20), notes: "Block <1>",
                        defaultRestTimes: [.working: 180, .warmup: 60])
}

private func report(trained: Set<Date> = [day(9, 7)]) -> PlanReport {
    PlanReport(
        block: block(), calendar: calendar, generated: day(12, 16),
        resolve: { load, exercise in
            load.resolvedWeight { reference in reference == .goal && exercise.id == squat.id ? lb(500) : nil }
        },
        maxes: { exercise in exercise.id == squat.id ? (lb(500), lb(455)) : (nil, nil) },
        log: { trained.contains($0) ? BlockCompletion.DayLog(sessions: 1, loggedSets: 5, plannedSets: 6) : nil }
    )
}

@Suite("Plan report")
struct PlanReportTests {
    @Test("Main lifts show each week's heaviest working set at the planner's weight")
    func progressions() {
        let lifts = report().progressions()
        #expect(lifts.map(\.name) == ["Barbell Squat", "Barbell Bench Press - Medium Grip"])
        let squatWeeks = lifts[0].weeks
        // 70% and 75% of 500, to the plate; warmups never count.
        #expect(squatWeeks[1] == .init(shape: "4×5", load: "350 lb", written: "70% goal", sets: 4))
        #expect(squatWeeks[2] == .init(shape: "4×5", load: "375 lb", written: "75% goal", sets: 4))
        // No goal recorded for bench: the prescription as written, not a guess.
        #expect(lifts[1].weeks[1]?.load == "70% goal")
        #expect(lifts[1].weeks[1]?.written == nil)
    }

    @Test("Open slots have no progression")
    func openSlotsAreNotLifts() {
        #expect(!report().progressions().contains { $0.exerciseID == triceps.id })
    }

    @Test("Volume counts working sets by primary muscle group, warmups excluded")
    func volume() {
        let table = Dictionary(uniqueKeysWithValues: report().muscleVolume().map { ($0.group, $0.weeks) })
        #expect(table["Quadriceps"] == [1: 4, 2: 4])
        #expect(table["Chest"] == [1: 3, 2: 3])
        #expect(table["Triceps"] == [1: 3, 2: 3])
    }

    @Test("The document states the plan: weights, RPE, rest, notes, slots, decisions")
    func html() {
        let html = report().html()
        #expect(html.contains("<h1>Block &lt;1&gt;</h1>"))
        #expect(html.contains("70% goal → 350 lb"))
        #expect(html.contains("<b>2×5</b> · 135 lb · @7 · <span class=\"badge\">warmup</span>"))
        #expect(html.contains("70% goal <span class=\"dim\">(no max recorded)</span>"))
        #expect(html.contains("brace &lt;hard&gt; &amp; breathe"))
        #expect(html.contains("lifter's choice — Triceps: Pushdown, Overhead extension"))
        #expect(html.contains("<td class=\"num\">1a</td>") && html.contains("<td class=\"num\">1b</td>"))
        #expect(html.contains("trained · 5/6 sets logged"))
        #expect(html.contains("<span class=\"badge\">skipped</span>"))
        #expect(html.contains("working 3:00"))
        #expect(html.contains("<td class=\"n\">500 lb</td>") && html.contains("<td class=\"n\">455 lb</td>"))
        #expect(html.contains("Week 2 <span class=\"dim\">14 Sep – 17 Sep · 2 days · 12 sets</span>"))
        // A read-only document: nothing to write in.
        #expect(!html.contains("<input"))
    }

    @Test("Untrained blocks don't claim progress")
    func untrained() {
        let html = report(trained: []).html()
        #expect(!html.contains("Trained so far"))
        #expect(!html.contains("sets logged"))
    }

    @Test("Numbers read like the planner's")
    func numbers() {
        #expect(PlanReport.number(157.5) == "157.5")
        #expect(PlanReport.number(72.5) == "72.5")
        #expect(PlanReport.number(370) == "370")
        #expect(PlanReport.number(78.75) == "78.75")
        #expect(PlanReport.clock(150) == "2:30")
    }
}
