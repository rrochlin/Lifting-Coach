import LiftingCoachModel
import LiftingCoachPersistence
import SwiftUI

/// A block the coach proposed, under the reply that proposed it.
///
/// **Nothing has changed until the lifter says so** (Core Tenets §1), and the
/// card is built to say that: it reads as a proposal, its one forward action
/// opens a review rather than applying anything, and once decided it says
/// which way it went. What it shows is the server's summary, computed from
/// the program itself — each main lift's top set, week by week, at the weight
/// it resolves to — so it can't promise something Accept wouldn't load.
struct ProposalCard: View {
    let proposal: CoachProposal
    let onReview: () -> Void
    let onDismiss: () -> Void
    let onRestore: () -> Void
    let onOpen: (UUID) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Image(systemName: "calendar.badge.plus")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Theme.signal)
                Text("PROPOSED BLOCK")
                    .font(Theme.label).tracking(1.1)
                    .foregroundStyle(Theme.signal)
            }
            Text(proposal.name)
                .font(Theme.heading)
                .foregroundStyle(Theme.ink)
                .fixedSize(horizontal: false, vertical: true)
            ProposalSummary(lines: proposal.summary)
            actions
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.panel)
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.signal.opacity(0.35), lineWidth: 1))
        .padding(.trailing, 24)
    }

    @ViewBuilder
    private var actions: some View {
        switch proposal.state {
        case .pending:
            HStack(spacing: 10) {
                Button(action: onReview) {
                    Text("REVIEW & ADD TO PLAN")
                        .font(Theme.label).tracking(1.1)
                        .foregroundStyle(Theme.void)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 40)
                        .background(Theme.signal)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                }
                .buttonStyle(.plain)
                Button(action: onDismiss) {
                    Text("DISMISS")
                        .font(Theme.label).tracking(1.1)
                        .foregroundStyle(Theme.inkMuted)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 40)
                        .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(Theme.fieldEdge, lineWidth: 1))
                }
                .buttonStyle(.plain)
            }
        case .accepted(let block):
            HStack(spacing: 10) {
                Label("IN YOUR PLAN", systemImage: "checkmark.circle.fill")
                    .font(Theme.label).tracking(1.1)
                    .foregroundStyle(Theme.signal)
                Spacer()
                Button("OPEN") { onOpen(block) }
                    .font(Theme.label).tracking(1.1)
                    .foregroundStyle(Theme.signal)
                    .buttonStyle(.plain)
                    .frame(minHeight: 40)
            }
        case .dismissed:
            HStack(spacing: 10) {
                Text("DISMISSED")
                    .font(Theme.label).tracking(1.1)
                    .foregroundStyle(Theme.inkMuted)
                Spacer()
                Button("UNDO", action: onRestore)
                    .font(Theme.label).tracking(1.1)
                    .foregroundStyle(Theme.signal)
                    .buttonStyle(.plain)
                    .frame(minHeight: 40)
            }
        }
    }
}

/// The server's summary lines: the shape of the block first, then one line
/// per main lift — `Barbell Squat: W1 4×4 335 · W2 4×4 340 · …` — drawn as
/// the lift's name over its weeks, which wrap.
struct ProposalSummary: View {
    let lines: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                if let split = Self.lift(line) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(split.name)
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(Theme.ink)
                        Text(split.weeks)
                            .font(.system(size: 13, design: .monospaced))
                            .foregroundStyle(Theme.inkMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                } else {
                    Text(line)
                        .font(Theme.caption)
                        .foregroundStyle(Theme.inkMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    /// A lift line is `Name: W1 … · W2 …`; anything else is prose.
    static func lift(_ line: String) -> (name: String, weeks: String)? {
        guard let colon = line.range(of: ": W1 ") else { return nil }
        let name = String(line[..<colon.lowerBound])
        let weeks = "W1 " + line[colon.upperBound...]
        return (name, weeks.replacingOccurrences(of: " · ", with: "  ·  "))
    }
}

/// Reviewing a proposal before it becomes a block: what it programs, when it
/// starts, and the one button that adds it.
struct ProposalReviewSheet: View {
    let proposal: CoachProposal
    /// Throws when the program can't be loaded whole; nothing is written then.
    let onAccept: (Date) throws -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var start: Date
    @State private var failure: String?

    init(proposal: CoachProposal, onAccept: @escaping (Date) throws -> Void) {
        self.proposal = proposal
        self.onAccept = onAccept
        // The coach's suggestion, unless it's already gone by.
        let today = Calendar.current.startOfDay(for: Date())
        let suggested = proposal.suggestedStart().map { max($0, today) } ?? today
        _start = State(initialValue: suggested)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text(proposal.name)
                        .font(Theme.title)
                        .foregroundStyle(Theme.ink)
                        .fixedSize(horizontal: false, vertical: true)
                    if !proposal.rationale.isEmpty {
                        Text(proposal.rationale)
                            .font(Theme.body)
                            .foregroundStyle(Theme.ink)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    SectionLabel(text: "What it programs")
                    ProposalSummary(lines: proposal.summary)
                    SectionLabel(text: "Starts")
                    DatePicker("Week 1, day 1", selection: $start, displayedComponents: .date)
                        .foregroundStyle(Theme.ink)
                        .tint(Theme.signal)
                    Text("This adds a new block to your plan, starting on this date. Your current block and everything you've logged stay exactly as they are, and you can edit any day of the new block in Plan afterwards.")
                        .font(Theme.caption)
                        .foregroundStyle(Theme.inkMuted)
                        .fixedSize(horizontal: false, vertical: true)
                    if let failure {
                        Text(failure)
                            .font(Theme.caption)
                            .foregroundStyle(Theme.alert)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(16)
            }
            .background(Theme.void)
            .navigationTitle("Proposed block")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Add to Plan") {
                        do {
                            try onAccept(start)
                        } catch {
                            failure = Self.describe(error)
                        }
                    }
                    .fontWeight(.semibold)
                }
            }
        }
    }

    /// Said plainly, and with what to do next. Nothing was written either way.
    static func describe(_ error: Error) -> String {
        let detail: String = switch error {
        case ProgramLoader.LoadError.unknownExercise(let slug):
            "it names an exercise this phone's catalog doesn't have (\(slug))"
        case ProgramLoader.LoadError.unknownExerciseID(let id):
            "it names an exercise this phone doesn't have (#\(id))"
        case ProgramLoader.LoadError.unknownLoadKind(let kind):
            "it uses a kind of load this version of the app can't read (\(kind))"
        default:
            "\(error)"
        }
        return "Couldn't add this block: \(detail). Nothing was changed — ask the coach to rebuild it."
    }
}
