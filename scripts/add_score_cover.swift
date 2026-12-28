import AppKit
import CoreText
import PDFKit

struct CoverError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

func drawTitle(_ title: String, on context: CGContext, page: CGRect) throws {
    let paragraph = NSMutableParagraphStyle()
    paragraph.alignment = .center
    let width = page.width * 0.78
    let maxHeight = page.height * 0.24
    let top = page.height * 0.74

    for size in stride(from: 56, through: 20, by: -2) {
        let text = NSAttributedString(string: title, attributes: [
            .font: NSFont.systemFont(ofSize: CGFloat(size), weight: .semibold),
            .foregroundColor: NSColor(white: 0.14, alpha: 1),
            .paragraphStyle: paragraph,
        ])
        let setter = CTFramesetterCreateWithAttributedString(text)
        let measured = CTFramesetterSuggestFrameSizeWithConstraints(
            setter, CFRange(), nil, CGSize(width: width, height: maxHeight), nil
        )
        let height = min(ceil(measured.height) + 4, maxHeight)
        let frame = CTFramesetterCreateFrame(setter, CFRange(), CGPath(
            rect: CGRect(x: (page.width - width) / 2, y: top - height, width: width, height: height),
            transform: nil
        ), nil)
        guard CTFrameGetVisibleStringRange(frame).length == text.length else { continue }
        context.textMatrix = .identity
        CTFrameDraw(frame, context)
        return
    }
    throw CoverError(message: "The title does not fit on the cover at a readable size.")
}

func drawCreditAndDate(on context: CGContext, page: CGRect) {
    let date = DateFormatter()
    date.locale = Locale(identifier: "en_US")
    date.timeZone = TimeZone(identifier: "America/New_York")
    date.dateStyle = .long

    let lines = [("Brown Found Sound", CGFloat(17)), (date.string(from: Date()), CGFloat(12))]
    let creditBaseline = page.height * 0.40
    for (index, entry) in lines.enumerated() {
        let (text, size) = entry
        let line = CTLineCreateWithAttributedString(NSAttributedString(string: text, attributes: [
            .font: NSFont.systemFont(ofSize: size),
            .foregroundColor: NSColor(white: 0.14, alpha: 1),
        ]))
        let width = CTLineGetTypographicBounds(line, nil, nil, nil)
        context.textPosition = CGPoint(x: page.midX - width / 2, y: creditBaseline - CGFloat(index) * 23)
        CTLineDraw(line, context)
    }
}

func drawCopyrightFooter(on context: CGContext, page: CGRect) {
    let calendar = Calendar(identifier: .gregorian)
    let timeZone = TimeZone(identifier: "America/New_York") ?? .current
    let year = calendar.dateComponents(in: timeZone, from: Date()).year ?? 2026
    let holder = ProcessInfo.processInfo.environment["BFS_COPYRIGHT_HOLDER"] ?? "Brown Found Sound"
    let notice = "© \(year) \(holder) • Free for non-commercial use • Commercial rights reserved"
    let line = CTLineCreateWithAttributedString(NSAttributedString(string: notice, attributes: [
        .font: NSFont.systemFont(ofSize: 9.5),
        .foregroundColor: NSColor(white: 0.35, alpha: 1),
    ]))
    let width = CTLineGetTypographicBounds(line, nil, nil, nil)
    context.textPosition = CGPoint(x: page.midX - width / 2, y: 36)
    CTLineDraw(line, context)
}

func makeCover(title: String, size: CGSize) throws -> PDFDocument {
    let data = NSMutableData()
    var page = CGRect(origin: .zero, size: size)
    guard let consumer = CGDataConsumer(data: data),
          let context = CGContext(consumer: consumer, mediaBox: &page, nil) else {
        throw CoverError(message: "Could not create the cover PDF.")
    }
    context.beginPDFPage(nil)
    try drawTitle(title, on: context, page: page)
    drawCreditAndDate(on: context, page: page)
    drawCopyrightFooter(on: context, page: page)
    context.endPDFPage()
    context.closePDF()

    guard let cover = PDFDocument(data: data as Data) else {
        throw CoverError(message: "Could not open the generated cover.")
    }
    return cover
}

func addCover(arguments: [String]) throws {
    guard arguments.count == 3 else {
        throw CoverError(message: "Usage: swift scripts/add_score_cover.swift TITLE SCORE.pdf OUTPUT.pdf")
    }
    let title = arguments[0].trimmingCharacters(in: .whitespacesAndNewlines)
    let input = URL(fileURLWithPath: arguments[1])
    let output = URL(fileURLWithPath: arguments[2])
    guard !title.isEmpty else {
        throw CoverError(message: "Provide the score title.")
    }
    guard input.resolvingSymlinksInPath() != output.resolvingSymlinksInPath() else {
        throw CoverError(message: "Use a fresh notation-only PDF and a separate output path.")
    }
    guard let score = PDFDocument(url: input), !score.isLocked,
          let firstMusicPage = score.page(at: 0) else {
        throw CoverError(message: "Could not open a readable score PDF at \(input.path).")
    }

    let cover = try makeCover(title: title, size: firstMusicPage.bounds(for: .mediaBox).size)
    guard let coverPage = cover.page(at: 0) else {
        throw CoverError(message: "The generated cover has no page.")
    }
    score.insert(coverPage, at: 0)
    guard let result = score.dataRepresentation() else {
        throw CoverError(message: "Could not assemble the covered score.")
    }
    try result.write(to: output, options: .atomic)
}

do {
    try addCover(arguments: Array(CommandLine.arguments.dropFirst()))
} catch {
    fputs("\(error.localizedDescription)\n", stderr)
    exit(EXIT_FAILURE)
}
