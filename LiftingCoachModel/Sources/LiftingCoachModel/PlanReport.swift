import Foundation

/// A block written out for reading, critiquing and sending to someone — the
/// document behind Plan's "Share as PDF".
///
/// **For analysis, not for logging.** It states what the plan prescribes and
/// nothing the lifter is meant to fill in: the block's shape, the maxes its
/// percentages resolve against, each main lift's progression week by week,
/// working sets by muscle group, and then every day in full. The owner's call
/// (2026-12-16): the reader is someone judging the program.
///
/// **It says what the planner says.** Weights come from the same resolver the
/// Plan screen uses (passed in, so a percentage reads identically here and on
/// screen), sets are the planner's `setGroups`, and a percentage that can't
/// resolve is shown as written rather than guessed (Core Tenets §10).
///
/// Produced as HTML — the app paginates it into a PDF with the system's print
/// renderer. Pure and in this package so its content is tested without a
/// device, and so its layout can be checked in any browser.
public struct PlanReport {
    public typealias Resolve = (LoadPrescription, Exercise) -> Measurement<UnitMass>?

    public var block: WorkoutBlock
    public var calendar: Calendar
    /// A prescription as the weight the planner shows for it, or `nil`.
    public var resolve: Resolve
    /// The lifter's goal and achieved max for a lift, as the planner reads them.
    public var maxes: (Exercise) -> (goal: Measurement<UnitMass>?, achieved: Measurement<UnitMass>?)
    /// What was logged on a programmed day, if anything (`BlockCompletion`).
    public var log: (Date) -> BlockCompletion.DayLog?
    public var generated: Date

    public init(
        block: WorkoutBlock,
        calendar: Calendar = .current,
        generated: Date = Date(),
        resolve: @escaping Resolve,
        maxes: @escaping (Exercise) -> (goal: Measurement<UnitMass>?, achieved: Measurement<UnitMass>?) = { _ in (nil, nil) },
        log: @escaping (Date) -> BlockCompletion.DayLog? = { _ in nil }
    ) {
        self.block = block
        self.calendar = calendar
        self.generated = generated
        self.resolve = resolve
        self.maxes = maxes
        self.log = log
    }

    // MARK: - Analysis

    /// One main lift's progression: its top set in each programmed week.
    public struct Progression: Hashable, Sendable {
        public struct Cell: Hashable, Sendable {
            /// "4×4"
            public var shape: String
            /// "370 lb", or the prescription as written when it can't resolve.
            public var load: String
            /// "75% goal" when the load is a percentage, else `nil`.
            public var written: String?
            /// Working sets of this lift that week.
            public var sets: Int
        }

        public var exerciseID: Int
        public var name: String
        /// Keyed by week index; a week without the lift has no cell.
        public var weeks: [Int: Cell]
    }

    /// The lifts carrying the most loaded working sets — the ones a reader
    /// follows week to week — at most `limit` of them.
    ///
    /// By catalog lift, not by the plan's wording: heavy paused bench and
    /// back-off bench are one lift's progression, and its top set each week is
    /// the heavier of the two. Open slots are left out; "a triceps exercise"
    /// has no progression to follow.
    public func progressions(limit: Int = 6) -> [Progression] {
        var loadedSets: [Int: Int] = [:]
        var names: [Int: String] = [:]
        for (_, exercise) in allExercises() where !exercise.exercise.isOpenChoice {
            let n = (exercise.sets ?? []).filter { $0.load != nil && $0.type != .warmup }.reduce(0) { $0 + $1.count }
            guard n > 0 else { continue }
            loadedSets[exercise.exercise.id, default: 0] += n
            names[exercise.exercise.id] = exercise.exercise.name
        }
        let chosen = loadedSets.sorted { $0.value != $1.value ? $0.value > $1.value : names[$0.key]! < names[$1.key]! }
            .prefix(limit).map(\.key)

        return chosen.map { id in
            var cells: [Int: Progression.Cell] = [:]
            for week in weeks {
                var best: (rank: Double, cell: Progression.Cell)?
                var sets = 0
                for day in week.days {
                    for exercise in exercises(on: day) where exercise.exercise.id == id {
                        sets += (exercise.sets ?? []).filter { $0.type != .warmup }.reduce(0) { $0 + $1.count }
                        for group in exercise.setGroups where group.type != .warmup {
                            guard let load = group.load else { continue }
                            let weight = resolve(load, exercise.exercise)
                            // Resolved weights compare in kilograms; an
                            // unresolved percentage ranks by its percentage,
                            // below anything that resolved.
                            let rank = weight.map { $0.converted(to: .kilograms).value + 10_000 } ?? percent(load)
                            guard best == nil || rank > best!.rank else { continue }
                            best = (rank, .init(
                                shape: shape(group),
                                load: weight.map(Self.weight) ?? Self.written(load),
                                written: weight == nil ? nil : writtenPercent(load),
                                sets: 0
                            ))
                        }
                    }
                }
                if var cell = best?.cell {
                    cell.sets = sets
                    cells[week.index] = cell
                }
            }
            return Progression(exerciseID: id, name: names[id] ?? "", weeks: cells)
        }
    }

    /// Prescribed working sets (not warmups) per week, by the catalog's
    /// primary muscle group — the volume picture a critique starts from.
    /// A compound lift counts once, toward its primary group.
    public func muscleVolume() -> [(group: String, weeks: [Int: Int])] {
        var table: [String: [Int: Int]] = [:]
        for week in weeks {
            for day in week.days {
                for exercise in exercises(on: day) {
                    let n = (exercise.sets ?? []).filter { $0.type != .warmup }.reduce(0) { $0 + $1.count }
                    guard n > 0 else { continue }
                    let group = exercise.exercise.muscleGroup.isEmpty ? "Other" : exercise.exercise.muscleGroup.capitalized
                    table[group, default: [:]][week.index, default: 0] += n
                }
            }
        }
        return table
            .map { (group: $0.key, weeks: $0.value) }
            .sorted { lhs, rhs in
                let l = lhs.weeks.values.reduce(0, +), r = rhs.weeks.values.reduce(0, +)
                return l != r ? l > r : lhs.group < rhs.group
            }
    }

    // MARK: - The document

    public func html() -> String {
        var out = """
        <!doctype html>
        <html><head><meta charset="utf-8"><title>\(e(title))</title>
        <style>\(Self.css)</style></head><body>
        """
        out += header()
        out += maxesSection()
        out += progressionSection()
        out += volumeSection()
        for week in weeks {
            out += weekSection(week)
        }
        out += "</body></html>\n"
        return out
    }

    /// The block's name, or a stand-in that still says which block.
    public var title: String {
        if let name = block.notes, !name.isEmpty { return name }
        return block.startDate.map { "Block starting \(Self.long($0, calendar))" } ?? "Training block"
    }

    private func header() -> String {
        let days = weeks.flatMap(\.days)
        let sets = days.reduce(0) { total, day in total + program(on: day).reduce(0) { $0 + $1.plannedSetCount } }
        let trained = days.filter { log($0) != nil }.count
        var facts: [(String, String)] = []
        if let start = block.startDate {
            var dates = Self.long(start, calendar)
            if let end = block.endDate { dates += " – \(Self.long(end, calendar))" }
            facts.append(("Dates", dates))
        }
        var length = "\(weeks.count) programmed weeks"
        if let planned = block.plannedWeeks(calendar: calendar), planned != weeks.count {
            length += " (planned \(planned))"
        }
        facts.append(("Length", length))
        facts.append(("Programmed", "\(days.count) days · \(sets) sets"))
        if trained > 0 { facts.append(("Trained so far", "\(trained) of \(days.count) days")) }
        if let rests = block.defaultRestTimes, !rests.isEmpty {
            let text = SetType.allCases.compactMap { type in rests[type].map { "\(type.rawValue) \(Self.clock($0))" } }
            facts.append(("Default rest", text.joined(separator: " · ")))
        }
        return """
        <header><div class="kicker">Training block</div><h1>\(e(title))</h1>
        <table class="facts">\(facts.map { "<tr><th>\(e($0.0))</th><td>\(e($0.1))</td></tr>" }.joined())</table>
        <p class="meta">Exported \(e(Self.long(generated, calendar))) from Lifting Coach. Weights are resolved against the maxes below as they stood on that day; RPE is exertion (1–10), not reps in reserve.</p>
        </header>
        """
    }

    private func maxesSection() -> String {
        var rows: [String] = []
        var seen = Set<Int>()
        for (_, exercise) in allExercises() where !exercise.exercise.isOpenChoice {
            let references = Set((exercise.sets ?? []).compactMap { set -> String? in
                if case .percentOf(_, let reference)? = set.load { return reference.rawValue }
                return nil
            })
            guard !references.isEmpty, seen.insert(exercise.exercise.id).inserted else { continue }
            let max = maxes(exercise.exercise)
            rows.append("""
            <tr><td>\(e(exercise.exercise.name))</td><td class="n">\(max.goal.map { e(Self.weight($0)) } ?? "—")</td>\
            <td class="n">\(max.achieved.map { e(Self.weight($0)) } ?? "—")</td></tr>
            """)
        }
        guard !rows.isEmpty else { return "" }
        return """
        <section class="summary"><h2>Maxes the percentages use</h2>
        <table class="grid"><thead><tr><th>Lift</th><th class="n">Goal</th><th class="n">Achieved (latest)</th></tr></thead>
        <tbody>\(rows.joined())</tbody></table>
        <p class="note">Goal: the target the block is written against. Achieved: the heaviest set actually logged, most recent. Never substituted for each other.</p>
        </section>
        """
    }

    private func progressionSection() -> String {
        let lifts = progressions()
        guard !lifts.isEmpty else { return "" }
        let head = "<tr><th>Week</th>" + lifts.map { "<th>\(e(Self.short($0.name)))</th>" }.joined() + "</tr>"
        let body = weeks.map { week in
            "<tr><th>\(week.index)</th>" + lifts.map { lift in
                guard let cell = lift.weeks[week.index] else { return "<td class=\"empty\">—</td>" }
                let sub = [cell.written, "\(cell.sets) sets"].compactMap { $0 }.joined(separator: " · ")
                return "<td><b>\(e(cell.shape))</b> \(e(cell.load))<div class=\"sub\">\(e(sub))</div></td>"
            }.joined() + "</tr>"
        }.joined()
        return """
        <section class="summary"><h2>Main lifts, week by week</h2>
        <table class="grid prog"><thead>\(head)</thead><tbody>\(body)</tbody></table>
        <p class="note">Each cell is that week's heaviest prescribed working set, and the lift's working sets that week.</p>
        </section>
        """
    }

    private func volumeSection() -> String {
        let table = muscleVolume()
        guard !table.isEmpty else { return "" }
        let head = "<tr><th>Muscle group</th>" + weeks.map { "<th class=\"n\">W\($0.index)</th>" }.joined() + "<th class=\"n\">Total</th></tr>"
        let body = table.map { row in
            "<tr><td>\(e(row.group))</td>" + weeks.map { week in
                row.weeks[week.index].map { "<td class=\"n\">\($0)</td>" } ?? "<td class=\"n empty\">·</td>"
            }.joined() + "<td class=\"n\"><b>\(row.weeks.values.reduce(0, +))</b></td></tr>"
        }.joined()
        let totals = "<tr class=\"total\"><td>All</td>" + weeks.map { week in
            "<td class=\"n\">\(table.reduce(0) { $0 + ($1.weeks[week.index] ?? 0) })</td>"
        }.joined() + "<td class=\"n\">\(table.reduce(0) { $0 + $1.weeks.values.reduce(0, +) })</td></tr>"
        return """
        <section class="summary"><h2>Working sets by muscle group</h2>
        <table class="grid vol"><thead>\(head)</thead><tbody>\(body)\(totals)</tbody></table>
        <p class="note">Prescribed sets excluding warmups, counted toward each exercise's primary muscle group in the catalog (an open slot, toward the group its coach named).</p>
        </section>
        """
    }

    private func weekSection(_ week: WorkoutBlock.ProgrammedWeek) -> String {
        let sets = week.days.reduce(0) { total, day in total + program(on: day).reduce(0) { $0 + $1.plannedSetCount } }
        var range = ""
        if let start = week.days.first, let end = week.days.last {
            range = start == end ? Self.short(start, calendar) : "\(Self.short(start, calendar)) – \(Self.short(end, calendar))"
        }
        var out = "<section class=\"week\"><h2>Week \(week.index) <span class=\"dim\">\(e(range)) · \(week.days.count) days · \(sets) sets</span></h2>"
        for day in week.days {
            for workout in program(on: day) {
                out += daySection(workout, day: day)
            }
        }
        return out + "</section>"
    }

    private func daySection(_ workout: PlannedWorkout, day: Date) -> String {
        var badges: [String] = []
        if workout.skippedAt != nil { badges.append("<span class=\"badge\">skipped</span>") }
        if let log = log(day) { badges.append("<span class=\"badge done\">trained · \(log.loggedSets)/\(log.plannedSets) sets logged</span>") }
        var rows: [String] = []
        for (groupIndex, group) in (workout.exercises ?? []).enumerated() {
            for (position, exercise) in group.enumerated() {
                let number = group.count > 1 ? "\(groupIndex + 1)\(Character(UnicodeScalar(97 + position)!))" : "\(groupIndex + 1)"
                rows.append(exerciseRow(exercise, number: number))
            }
        }
        let label = workout.notes.map { " — \(e($0))" } ?? ""
        return """
        <div class="day"><h3>\(e(Self.short(day, calendar, weekday: true)))\(label) \(badges.joined(separator: " "))</h3>
        \(rows.isEmpty ? "<p class=\"note\">Nothing programmed.</p>" : "<table class=\"grid day\"><tbody>\(rows.joined())</tbody></table>")</div>
        """
    }

    private func exerciseRow(_ exercise: PlannedExercise, number: String) -> String {
        var name = "<b>\(e(exercise.displayName))</b>"
        if exercise.exercise.isOpenChoice {
            let suggestions = exercise.exercise.suggestions ?? []
            name += "<div class=\"sub\">lifter's choice — \(e(exercise.exercise.muscleGroup))\(suggestions.isEmpty ? "" : ": " + e(suggestions.joined(separator: ", ")))</div>"
        } else if exercise.displayName != exercise.exercise.name {
            name += "<div class=\"sub\">\(e(exercise.exercise.name))</div>"
        }
        let lines = exercise.setGroups.map { prescription($0, exercise: exercise.exercise) }
        var details = lines.joined(separator: "<br>")
        let rests = Set((exercise.sets ?? []).map(\.restTime))
        if rests.count == 1, let rest = rests.first ?? nil {
            details += "<div class=\"sub\">rest \(Self.clock(rest))</div>"
        }
        var notes = [exercise.notes].compactMap { $0 }.filter { !$0.isEmpty }
        notes += (exercise.sets ?? []).compactMap(\.notes).filter { !$0.isEmpty }
        return """
        <tr><td class="num">\(number)</td><td class="name">\(name)</td><td class="rx">\(details)</td>\
        <td class="notes">\(notes.map { e($0) }.joined(separator: "<br>"))</td></tr>
        """
    }

    /// "4×5 · 72.5% goal → 360 lb · @7", as the planner reads it, plus the
    /// set type where it isn't the ordinary working set.
    private func prescription(_ group: PlannedExercise.SetGroup, exercise: Exercise) -> String {
        var parts = ["<b>\(e(shape(group)))</b>"]
        if let load = group.load {
            if let weight = resolve(load, exercise) {
                if case .percentOf = load {
                    parts.append("\(e(writtenPercent(load) ?? "")) → \(e(Self.weight(weight)))")
                } else {
                    parts.append(e(Self.weight(weight)))
                }
            } else {
                parts.append(e(Self.written(load)) + (Self.isPercent(load) ? " <span class=\"dim\">(no max recorded)</span>" : ""))
            }
        }
        if let effort = group.effort { parts.append("@\(Self.number(Double(effort.rpe)))") }
        if let type = group.type, type != .working { parts.append("<span class=\"badge\">\(type.rawValue)</span>") }
        return parts.joined(separator: " · ")
    }

    // MARK: - Plumbing

    private var weeks: [WorkoutBlock.ProgrammedWeek] { block.programmedWeeks(calendar: calendar) }

    private func program(on day: Date) -> [PlannedWorkout] { block.program(on: day, calendar: calendar) }

    private func exercises(on day: Date) -> [PlannedExercise] {
        program(on: day).flatMap { ($0.exercises ?? []).flatMap { $0 } }
    }

    private func allExercises() -> [(Date, PlannedExercise)] {
        weeks.flatMap(\.days).flatMap { day in exercises(on: day).map { (day, $0) } }
    }

    private func shape(_ group: PlannedExercise.SetGroup) -> String {
        group.reps.map { "\(group.count)×\($0)" } ?? "\(group.count)×"
    }

    private func percent(_ load: LoadPrescription) -> Double {
        if case .percentOf(let p, _) = load { return p * 100 }
        return 0
    }

    private func writtenPercent(_ load: LoadPrescription) -> String? {
        guard case .percentOf(let p, let reference) = load else { return nil }
        return "\(Self.number(p * 100))% \(reference.rawValue)"
    }

    private static func isPercent(_ load: LoadPrescription) -> Bool {
        if case .percentOf = load { return true }
        return false
    }

    /// The prescription exactly as written, for a load that didn't resolve.
    static func written(_ load: LoadPrescription) -> String {
        switch load {
        case .absolute(let absolute): return Self.weight(absolute)
        case .percentOf(let p, let reference): return "\(number(p * 100))% \(reference.rawValue)"
        }
    }

    /// "157.5 lb" — two decimals at most, trailing zeros dropped.
    static func weight(_ weight: Measurement<UnitMass>) -> String {
        "\(number(weight.value)) \(weight.unit.symbol)"
    }

    static func number(_ value: Double) -> String {
        let rounded = (value * 100).rounded() / 100
        if rounded == rounded.rounded() { return String(Int(rounded)) }
        var text = String(format: "%.2f", rounded)
        while text.hasSuffix("0") { text.removeLast() }
        return text
    }

    static func clock(_ seconds: Int) -> String {
        String(format: "%d:%02d", seconds / 60, seconds % 60)
    }

    /// "Barbell Bench Press - Medium Grip" → "Barbell Bench Press", for a
    /// column header.
    static func short(_ name: String) -> String {
        name.components(separatedBy: " - ").first ?? name
    }

    private static func formatter(_ format: String, _ calendar: Calendar) -> DateFormatter {
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = format
        return formatter
    }

    static func long(_ date: Date, _ calendar: Calendar) -> String {
        formatter("EEE d MMM yyyy", calendar).string(from: date)
    }

    static func short(_ date: Date, _ calendar: Calendar, weekday: Bool = false) -> String {
        formatter(weekday ? "EEE d MMM" : "d MMM", calendar).string(from: date)
    }

    private func e(_ text: String) -> String { Self.escape(text) }

    static func escape(_ text: String) -> String {
        text.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    /// Print styles: black on white, small type, tables that don't split a day
    /// across pages, and each week starting a page.
    static let css = """
    @page { size: letter; margin: 0.5in; }
    * { box-sizing: border-box; }
    body { font-family: -apple-system, "Helvetica Neue", Helvetica, Arial, sans-serif; font-size: 9pt; color: #111; margin: 0; line-height: 1.35; }
    h1 { font-size: 18pt; margin: 2pt 0 8pt; }
    h2 { font-size: 12pt; margin: 14pt 0 6pt; padding-bottom: 3pt; border-bottom: 1.5pt solid #111; }
    h3 { font-size: 10pt; margin: 10pt 0 4pt; }
    .kicker { font-size: 8pt; letter-spacing: 1.5pt; text-transform: uppercase; color: #555; }
    .dim { color: #666; font-weight: normal; font-size: 9pt; }
    .meta, .note { color: #555; font-size: 8pt; margin: 4pt 0; }
    table { border-collapse: collapse; width: 100%; }
    .facts { width: auto; margin-bottom: 4pt; }
    .facts th { text-align: left; font-weight: 600; color: #555; padding: 1pt 12pt 1pt 0; white-space: nowrap; }
    .facts td { padding: 1pt 0; }
    .grid th, .grid td { border: 0.5pt solid #bbb; padding: 3pt 4pt; vertical-align: top; text-align: left; }
    .grid thead th { background: #eee; font-weight: 600; }
    .grid tbody th { background: #f6f6f6; font-weight: 600; text-align: center; }
    .grid .n { text-align: right; white-space: nowrap; }
    .grid .empty { color: #aaa; text-align: center; }
    .grid tr.total td { font-weight: 600; background: #f6f6f6; }
    .prog td { white-space: nowrap; }
    .vol td, .vol th { padding: 2pt 3pt; }
    .sub { color: #555; font-size: 8pt; }
    .day { break-inside: avoid; page-break-inside: avoid; }
    section.summary { break-inside: avoid; page-break-inside: avoid; }
    .grid.day { table-layout: fixed; }
    .grid.day td.num { width: 4%; color: #555; text-align: right; }
    .grid.day td.name { width: 31%; }
    .grid.day td.rx { width: 35%; }
    .grid.day td.notes { width: 30%; color: #333; font-size: 8pt; }
    .badge { display: inline-block; font-size: 7pt; font-weight: 600; text-transform: uppercase; letter-spacing: 0.5pt; border: 0.5pt solid #888; border-radius: 2pt; padding: 0 3pt; color: #444; vertical-align: 1pt; }
    .badge.done { border-color: #2a7; color: #175; }
    section.week { break-before: page; page-break-before: always; }
    section.week h2 { margin-top: 0; }
    """
}
