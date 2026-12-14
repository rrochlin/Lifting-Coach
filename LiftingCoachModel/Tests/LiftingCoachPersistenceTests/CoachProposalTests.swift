import Foundation
import Testing
import LiftingCoachModel
@testable import LiftingCoachPersistence

private let calendar: Calendar = {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "UTC")!
    return calendar
}()

private func day(_ year: Int, _ month: Int, _ dayOfMonth: Int) -> Date {
    calendar.date(from: DateComponents(year: year, month: month, day: dayOfMonth))!
}

/// What the server's proposal builder writes, checked in by its own test
/// (`server/tests/test_proposals.py::test_the_phone_contract_fixture_is_current`):
/// weeks 6–12 of the bundled program, squat scaled, the hack squat swapped for
/// an imported lift named by id, and the back-off bench as a percentage of
/// the achieved max. Loading it here is what pins the two sides together.
private let serverProposal: Data = {
    let url = URL(fileURLWithPath: #filePath)
        .resolvingSymlinksInPath()
        .deletingLastPathComponent()  // LiftingCoachPersistenceTests
        .deletingLastPathComponent()  // Tests
        .deletingLastPathComponent()  // LiftingCoachModel
        .deletingLastPathComponent()  // repo
        .appendingPathComponent("server/tests/fixtures/proposed-program.json")
    // A missing file reads as empty, which fails the tests that load it
    // with a decoding error rather than crashing the whole suite.
    return (try? Data(contentsOf: url)) ?? Data()
}()

/// The lift the server fixture names by `exerciseId` — an imported name with
/// no catalog slug, as `scripts/` creates.
private let importedLift = Exercise(id: 950, name: "Belt Squat (Strong)", muscleGroup: "Quadriceps")

@Suite("Coach proposals")
struct CoachProposalTests {
    private func database() throws -> (AppDatabase, User) {
        let database = try AppDatabase.inMemory()
        try CatalogImporter(database).importCatalog(try CatalogImporter.bundledCatalog)
        try ExerciseStore(database).save(importedLift)
        let user = try UserStore(database, calendar: calendar).localUser()
        return (database, user)
    }

    // MARK: Loading what the server proposes

    @Test("The server's proposed program loads whole, under the id it's given")
    func loadsServerProposal() throws {
        let (database, user) = try database()
        let id = UUID()
        let result = try ProgramLoader(database, calendar: calendar)
            .load(serverProposal, for: user.id, startDate: day(2026, 12, 21), blockID: id)

        #expect(result.block.id == id)
        let block = try #require(try PlanStore(database, calendar: calendar).fetchBlock(id: id))
        #expect(block.startDate == day(2026, 12, 21))
        #expect(block.programmedWeeks(calendar: calendar).count == 7)

        let exercises = (block.program ?? [:]).values.flatMap { $0 }
            .flatMap { $0.exercises ?? [] }.flatMap { $0 }
        // Named by id, and resolved to that row.
        #expect(exercises.contains { $0.exercise.id == importedLift.id })
        #expect(!exercises.contains { $0.exercise.sourceSlug == "Hack_Squat" })
        // A percentage of the achieved max survives as one.
        let backOff = exercises.filter { ($0.variant ?? "").localizedCaseInsensitiveContains("back-off") }
        #expect(!backOff.isEmpty)
        #expect(backOff.allSatisfy { exercise in
            (exercise.sets ?? []).allSatisfy {
                if case .percentOf(0.8, of: .achieved) = $0.load { return true }
                return false
            }
        })
        // Goals were not part of the proposal, so none were touched.
        #expect(result.goalMaxCount == 0)
    }

    @Test("Loading under the same id twice replaces rather than duplicates")
    func idempotentLoad() throws {
        let (database, user) = try database()
        let id = UUID()
        let loader = ProgramLoader(database, calendar: calendar)
        try loader.load(serverProposal, for: user.id, startDate: day(2026, 12, 21), blockID: id)
        try loader.load(serverProposal, for: user.id, startDate: day(2026, 12, 21), blockID: id)
        let plan = try PlanStore(database, calendar: calendar).fetchPlan(userId: user.id)
        #expect((plan.blocks ?? []).filter { $0.id == id }.count == 1)
    }

    @Test("Block rest defaults load")
    func restDefaults() throws {
        let (database, user) = try database()
        let json = """
        {"name": "B", "weeks": 1, "goalMaxes": [], "openChoiceExercises": [],
         "defaultRestTimes": {"working": 210, "warmup": 45},
         "days": [{"week": 1, "dayOfWeek": 1, "label": "Week 1 Mon",
                   "exercises": [[{"exercise": "Barbell_Squat", "sets": [{"count": 3, "reps": 5}]}]]}]}
        """
        let result = try ProgramLoader(database, calendar: calendar)
            .load(Data(json.utf8), for: user.id, startDate: day(2026, 12, 21))
        let block = try #require(try PlanStore(database, calendar: calendar).fetchBlock(id: result.block.id))
        #expect(block.defaultRestTimes == [.working: 210, .warmup: 45])
    }

    @Test("A program the phone can't load whole is refused, not approximated")
    func refusesWhatItCantLoad() throws {
        let (database, user) = try database()
        let loader = ProgramLoader(database, calendar: calendar)
        func program(_ entry: String) -> Data {
            Data("""
            {"name": "B", "weeks": 1, "goalMaxes": [], "openChoiceExercises": [],
             "days": [{"week": 1, "dayOfWeek": 1, "label": "x", "exercises": [[\(entry)]]}]}
            """.utf8)
        }
        #expect(throws: ProgramLoader.LoadError.unknownExerciseID(4242)) {
            try loader.load(program(#"{"exerciseId": 4242, "sets": [{"reps": 5}]}"#), for: user.id, startDate: day(2026, 12, 21))
        }
        #expect(throws: ProgramLoader.LoadError.unknownLoadKind("percentOfTheoretical")) {
            try loader.load(program(#"{"exercise": "Barbell_Squat", "sets": [{"reps": 5, "load": {"kind": "percentOfTheoretical", "value": 0.8}}]}"#),
                            for: user.id, startDate: day(2026, 12, 21))
        }
        #expect(try PlanStore(database, calendar: calendar).fetchPlan(userId: user.id).blocks?.isEmpty ?? true)
    }

    // MARK: Carried on a reply, decided by the lifter

    private func deliverProposal(to store: CoachStore, id: UUID = UUID()) throws -> (CoachMessage, CoachProposal) {
        let question = try store.addPending("Redo my block from week 6?", at: day(2026, 12, 14))
        let proposal = CoachProposal(
            id: id.uuidString, name: "Block 2", rationale: "Picking up at week 6, squat lighter.",
            summary: ["7 weeks · about 6 days a week · 412 sets", "Barbell Squat: W1 4×4 335 · W2 4×4 340"],
            sourceBlockID: "block-1", fromWeek: 6, throughWeek: 12, startDate: "2026-12-21",
            program: String(decoding: serverProposal, as: UTF8.self)
        )
        try store.deliver(
            reply: CoachMessage(id: "\(question.id)-reply", role: .coach, text: "Here's a block.",
                                createdAt: day(2026, 12, 14), inReplyTo: question.id, proposal: proposal),
            answering: question.id
        )
        let reply = try #require(try store.all().first { $0.role == .coach })
        return (reply, proposal)
    }

    @Test("A proposal arrives pending, whole, on its reply")
    func storedWithReply() throws {
        let (database, _) = try database()
        let store = CoachStore(database)
        let (reply, proposal) = try deliverProposal(to: store)
        #expect(reply.proposal == proposal)
        #expect(reply.proposal?.state == .pending)
        #expect(reply.proposal?.suggestedStart(calendar: calendar) == day(2026, 12, 21))
    }

    @Test("Accepting loads the block under the proposal's id and records it, once")
    func accepts() throws {
        let (database, user) = try database()
        let store = CoachStore(database)
        let id = UUID()
        let (reply, _) = try deliverProposal(to: store, id: id)

        let block = try store.acceptProposal(on: reply.id, for: user.id, startDate: day(2026, 12, 28), calendar: calendar)
        #expect(block == id)
        #expect(try store.all().first { $0.id == reply.id }?.proposal?.state == .accepted(blockID: id))
        let loaded = try #require(try PlanStore(database, calendar: calendar).fetchBlock(id: id))
        #expect(loaded.startDate == day(2026, 12, 28))
        #expect(loaded.notes == "Block 2")

        // A second tap returns the same block and makes no other.
        #expect(try store.acceptProposal(on: reply.id, for: user.id, startDate: day(2027, 1, 4), calendar: calendar) == id)
        let blocks = try PlanStore(database, calendar: calendar).fetchPlan(userId: user.id).blocks ?? []
        #expect(blocks.count == 1)
        #expect(blocks.first?.startDate == day(2026, 12, 28))
    }

    @Test("Dismissing changes nothing but the proposal, and can be undone")
    func dismisses() throws {
        let (database, user) = try database()
        let store = CoachStore(database)
        let (reply, _) = try deliverProposal(to: store)
        try store.setProposalState(.dismissed, on: reply.id)
        #expect(try store.all().first { $0.id == reply.id }?.proposal?.state == .dismissed)
        #expect(try PlanStore(database, calendar: calendar).fetchPlan(userId: user.id).blocks?.isEmpty ?? true)
        try store.setProposalState(.pending, on: reply.id)
        #expect(try store.all().first { $0.id == reply.id }?.proposal?.state == .pending)
    }

    @Test("A re-delivered reply keeps the lifter's decision")
    func redeliveryKeepsDecision() throws {
        let (database, user) = try database()
        let store = CoachStore(database)
        let (reply, proposal) = try deliverProposal(to: store)
        let block = try store.acceptProposal(on: reply.id, for: user.id, startDate: day(2026, 12, 21), calendar: calendar)
        try store.deliver(
            reply: CoachMessage(id: reply.id, role: .coach, text: reply.text, createdAt: reply.createdAt,
                                inReplyTo: reply.inReplyTo, proposal: proposal),
            answering: try #require(reply.inReplyTo)
        )
        #expect(try store.all().first { $0.id == reply.id }?.proposal?.state == .accepted(blockID: block))
    }

    @Test("A proposal that won't load leaves nothing recorded")
    func failedAcceptRecordsNothing() throws {
        let (database, user) = try database()
        let store = CoachStore(database)
        let question = try store.addPending("?", at: day(2026, 12, 14))
        let broken = CoachProposal(id: UUID().uuidString, name: "B", rationale: "r", summary: [],
                                   program: #"{"name": "B", "weeks": 1, "goalMaxes": [], "openChoiceExercises": [], "days": [{"week": 1, "dayOfWeek": 1, "label": "x", "exercises": [[{"exercise": "Not_A_Lift", "sets": [{"reps": 1}]}]]}]}"#)
        try store.deliver(reply: CoachMessage(id: "\(question.id)-reply", role: .coach, text: "t", createdAt: Date(),
                                              inReplyTo: question.id, proposal: broken),
                          answering: question.id)
        #expect(throws: ProgramLoader.LoadError.unknownExercise("Not_A_Lift")) {
            try store.acceptProposal(on: "\(question.id)-reply", for: user.id, startDate: day(2026, 12, 21), calendar: calendar)
        }
        #expect(try store.all().first { $0.role == .coach }?.proposal?.state == .pending)
    }
}
