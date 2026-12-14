import Foundation

/// A training block the coach proposed, for the lifter to accept or not
/// (Roadmap 2.3, "drafts").
///
/// **The coach still changes nothing.** This is a complete program in the
/// app's own language — the shape of `Resources/Block1.json` — carried beside
/// a reply. It becomes a block only when the lifter taps Accept, and then
/// through `ProgramLoader`, the same path the bundled program takes. The
/// proposal and the decision are two events with the lifter's tap between
/// them, which is Core Tenets §1 as a mechanism rather than a rule.
///
/// `summary` is computed by the server from the program itself (each main
/// lift's top set, week by week, at the weight it resolves to), so what the
/// lifter reads can't disagree with what Accept would load.
public struct CoachProposal: Codable, Hashable, Sendable {
    public enum State: Hashable, Sendable {
        case pending
        /// Loaded as this block. The block's id is the proposal's own, so
        /// accepting twice replaces rather than duplicates.
        case accepted(blockID: UUID)
        case dismissed
    }

    /// A UUID, minted by the server. Becomes the block's id on acceptance.
    public var id: String
    public var name: String
    /// The coach's two or three sentences on what changed and why.
    public var rationale: String
    /// Lines to show, top to bottom.
    public var summary: [String]
    public var sourceBlockID: String?
    public var fromWeek: Int?
    public var throughWeek: Int?
    /// `yyyy-MM-dd`, the coach's suggestion. The lifter picks the real one.
    public var startDate: String?
    /// The program, as JSON text in `ProgramLoader`'s language.
    public var program: String
    /// Kept beside the proposal on disk, not inside it: deciding writes a
    /// column, never the program.
    public var state: State = .pending

    enum CodingKeys: String, CodingKey {
        case id, name, rationale, summary, sourceBlockID, fromWeek, throughWeek, startDate, program
    }

    public init(
        id: String, name: String, rationale: String, summary: [String],
        sourceBlockID: String? = nil, fromWeek: Int? = nil, throughWeek: Int? = nil,
        startDate: String? = nil, program: String, state: State = .pending
    ) {
        self.id = id
        self.name = name
        self.rationale = rationale
        self.summary = summary
        self.sourceBlockID = sourceBlockID
        self.fromWeek = fromWeek
        self.throughWeek = throughWeek
        self.startDate = startDate
        self.program = program
        self.state = state
    }

    /// The id the block will have. `nil` only for a malformed id, which the
    /// phone refuses to load rather than inventing one.
    public var blockID: UUID? { UUID(uuidString: id) }

    /// The coach's suggested start as a day in `calendar`, if it gave one.
    public func suggestedStart(calendar: Calendar = .current) -> Date? {
        guard let startDate else { return nil }
        let parts = startDate.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return nil }
        return calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2]))
    }
}
