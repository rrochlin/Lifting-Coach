import LiftingCoachModel
import UIKit

/// A block as a PDF, for critique: `PlanReport`'s document, paginated by the
/// system print renderer onto US Letter with a page footer.
///
/// The content lives in `PlanReport` (model package, tested, and viewable in
/// any browser); this only lays it onto pages. WebKit does the layout, so the
/// report's print CSS — a week per page, a day never split — is what decides
/// where pages break.
@MainActor
enum PlanPDF {
    /// Writes the PDF to the temporary directory, named for the block, and
    /// returns where. The system reclaims the directory; the copy that matters
    /// is wherever the lifter sends it.
    static func write(_ report: PlanReport) throws -> URL {
        let formatter = UIMarkupTextPrintFormatter(markupText: report.html())
        formatter.perPageContentInsets = .zero
        let renderer = PageRenderer(title: report.title)
        renderer.addPrintFormatter(formatter, startingAtPageAt: 0)

        let data = UIGraphicsPDFRenderer(bounds: PageRenderer.paper).pdfData { context in
            // Counted inside the PDF context: the renderer lays the
            // document out when asked, and wants a context to do it in.
            let pages = renderer.numberOfPages
            renderer.prepare(forDrawingPages: NSRange(location: 0, length: pages))
            for index in 0..<pages {
                context.beginPage()
                renderer.drawPage(at: index, in: context.pdfContextBounds)
            }
        }

        let url = FileManager.default.temporaryDirectory.appendingPathComponent(filename(report.title))
        try data.write(to: url, options: .atomic)
        return url
    }

    /// The block's name as a file name: "Block 1 — Deadlift-Led Strength.pdf".
    static func filename(_ title: String) -> String {
        let cleaned = title
            .components(separatedBy: CharacterSet(charactersIn: "/\\:?*\"<>|"))
            .joined(separator: "-")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return String((cleaned.isEmpty ? "Training block" : cleaned).prefix(80)) + ".pdf"
    }
}

/// US Letter, half-inch margins, and "Block name · page 3 of 23" at the foot
/// of each page — a printed program gets shuffled.
private final class PageRenderer: UIPrintPageRenderer {
    static let paper = CGRect(x: 0, y: 0, width: 612, height: 792)

    private let title: String

    init(title: String) {
        self.title = title
        super.init()
        footerHeight = 22
    }

    override var paperRect: CGRect { Self.paper }
    override var printableRect: CGRect { Self.paper.insetBy(dx: 36, dy: 36) }

    override func drawFooterForPage(at pageIndex: Int, in footerRect: CGRect) {
        let text = "\(title) · page \(pageIndex + 1) of \(numberOfPages)" as NSString
        let attributes: [NSAttributedString.Key: Any] = [
            .font: UIFont.systemFont(ofSize: 8),
            .foregroundColor: UIColor.darkGray,
        ]
        let size = text.size(withAttributes: attributes)
        text.draw(
            at: CGPoint(x: footerRect.midX - size.width / 2, y: footerRect.maxY - size.height),
            withAttributes: attributes
        )
    }
}
