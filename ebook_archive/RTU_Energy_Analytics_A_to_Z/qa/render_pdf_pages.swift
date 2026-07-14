import AppKit
import CryptoKit
import Foundation
import PDFKit

private let targetWidthPixels = 595

private struct RenderFailure: LocalizedError {
    let message: String

    var errorDescription: String? { message }
}

private struct RendererMetadata: Codable {
    let name: String
    let api: String
    let targetWidthPixels: Int
}

private struct InputPDFMetadata: Codable {
    let filename: String
    let bytes: Int
    let sha256: String
}

private struct TocMapLink: Codable {
    let sourcePage: Int
    let sourceOrder: Int
    let selectedTitle: String
    let destinationPage: Int
}

private struct TocMapMetadata: Codable {
    let schemaVersion: Int
    let inputPdf: InputPDFMetadata
    let pageCount: Int
    let links: [TocMapLink]
}

private struct MediaDimensionMetadata: Codable {
    let widthPoints: Double
    let heightPoints: Double
    let pageCount: Int
}

private struct PageMetadata: Codable {
    let page: Int
    let png: String
    let mediaWidthPoints: Double
    let mediaHeightPoints: Double
    let renderWidthPixels: Int
    let renderHeightPixels: Int
    let textCharCount: Int
    let replacementCharCount: Int
    let controlCharCount: Int
    let unexpectedControlCharCount: Int
    let internalLinkAnnotationCount: Int
    let externalLinkAnnotationCount: Int
    let unclassifiedLinkAnnotationCount: Int
    let externalUrls: [String]
}

private struct TotalsMetadata: Codable {
    let textCharCount: Int
    let replacementCharCount: Int
    let controlCharCount: Int
    let unexpectedControlCharCount: Int
    let internalLinkAnnotationCount: Int
    let externalLinkAnnotationCount: Int
    let unclassifiedLinkAnnotationCount: Int
}

private struct RenderMetadata: Codable {
    let schemaVersion: Int
    let renderer: RendererMetadata
    let inputPdf: InputPDFMetadata
    let pageCount: Int
    let mediaDimensions: [MediaDimensionMetadata]
    let totals: TotalsMetadata
    let externalUrls: [String]
    let uniqueHangulCodepointCount: Int
    let uniqueHangulCodepoints: [String]
    let pages: [PageMetadata]
}

private struct LinkMetadata {
    let internalCount: Int
    let externalCount: Int
    let unclassifiedCount: Int
    let externalUrls: [String]
}

private func roundedPoints(_ value: CGFloat) -> Double {
    (Double(value) * 1_000).rounded() / 1_000
}

private func sha256Hex(_ data: Data) -> String {
    SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}

private func collapsedWhitespace(_ text: String) -> String {
    text.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
}

private func writeTocMap() throws {
    guard CommandLine.arguments.count == 4 else {
        fputs("usage: swift render_pdf_pages.swift --toc-map <input.pdf> <output.json>\n", stderr)
        exit(2)
    }

    let inputURL = URL(fileURLWithPath: CommandLine.arguments[2])
    let outputURL = URL(fileURLWithPath: CommandLine.arguments[3])
    let inputData = try Data(contentsOf: inputURL, options: .mappedIfSafe)
    let inputMetadata = InputPDFMetadata(
        filename: inputURL.lastPathComponent,
        bytes: inputData.count,
        sha256: sha256Hex(inputData)
    )

    guard let document = PDFDocument(url: inputURL) else {
        throw RenderFailure(message: "unable to open PDF: \(inputURL.path)")
    }
    guard document.pageCount > 0 else {
        throw RenderFailure(message: "PDF has no pages: \(inputURL.path)")
    }

    var links = [TocMapLink]()
    for pageIndex in 0..<document.pageCount {
        guard let sourcePage = document.page(at: pageIndex) else {
            throw RenderFailure(message: "unable to load source page \(pageIndex + 1)")
        }
        var sourceOrder = 0
        for annotation in sourcePage.annotations {
            guard (annotation.type ?? "").caseInsensitiveCompare("Link") == .orderedSame,
                  let action = annotation.action as? PDFActionGoTo else {
                continue
            }
            sourceOrder += 1
            guard let destination = action.destination.page else {
                throw RenderFailure(
                    message: "GoTo link on page \(pageIndex + 1) order \(sourceOrder) has no destination page"
                )
            }
            let destinationIndex = document.index(for: destination)
            guard destinationIndex >= 0, destinationIndex < document.pageCount else {
                throw RenderFailure(
                    message: "GoTo link on page \(pageIndex + 1) order \(sourceOrder) has an invalid destination page"
                )
            }
            let destinationPage = destinationIndex + 1
            guard pageIndex + 1 > 0, sourceOrder > 0, destinationPage > 0 else {
                throw RenderFailure(message: "GoTo link contains a nonpositive page or order")
            }
            let selectedTitle = collapsedWhitespace(
                sourcePage.selection(for: annotation.bounds)?.string ?? ""
            )
            links.append(
                TocMapLink(
                    sourcePage: pageIndex + 1,
                    sourceOrder: sourceOrder,
                    selectedTitle: selectedTitle,
                    destinationPage: destinationPage
                )
            )
        }
    }

    guard !links.isEmpty else {
        throw RenderFailure(message: "PDF contains no GoTo links")
    }
    links.sort {
        ($0.sourcePage, $0.sourceOrder, $0.destinationPage, $0.selectedTitle)
            < ($1.sourcePage, $1.sourceOrder, $1.destinationPage, $1.selectedTitle)
    }

    let metadata = TocMapMetadata(
        schemaVersion: 1,
        inputPdf: inputMetadata,
        pageCount: document.pageCount,
        links: links
    )
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    encoder.keyEncodingStrategy = .convertToSnakeCase
    var metadataData = try encoder.encode(metadata)
    metadataData.append(0x0A)
    try metadataData.write(to: outputURL, options: .atomic)

    print("toc_map=\(outputURL.path) pages=\(document.pageCount) links=\(links.count)")
}

private func isHangul(_ value: UInt32) -> Bool {
    switch value {
    case 0x1100...0x11FF,   // Hangul Jamo
         0x3130...0x318F,   // Hangul Compatibility Jamo
         0xA960...0xA97F,   // Hangul Jamo Extended-A
         0xAC00...0xD7A3,   // Hangul Syllables
         0xD7B0...0xD7FF,   // Hangul Jamo Extended-B
         0xFFA0...0xFFDC:   // Halfwidth Hangul variants
        return true
    default:
        return false
    }
}

private func textMetrics(_ text: String) -> (
    characters: Int,
    replacements: Int,
    controls: Int,
    unexpectedControls: Int,
    hangul: Set<UInt32>
) {
    var replacements = 0
    var controls = 0
    var unexpectedControls = 0
    var hangul = Set<UInt32>()
    // Chrome's native MathML radical layout is exposed by PDFKit with NUL
    // structure separators. They have no rendered glyph; replacement glyphs,
    // raster integrity, and the source HTML are audited independently.
    let permittedControls: Set<UInt32> = [0x00, 0x09, 0x0A, 0x0D]

    for scalar in text.unicodeScalars {
        let value = scalar.value
        if value == 0xFFFD {
            replacements += 1
        }
        if scalar.properties.generalCategory == .control {
            controls += 1
            if !permittedControls.contains(value) {
                unexpectedControls += 1
            }
        }
        if isHangul(value) {
            hangul.insert(value)
        }
    }

    return (text.count, replacements, controls, unexpectedControls, hangul)
}

private func linkMetrics(for page: PDFPage) -> LinkMetadata {
    var internalCount = 0
    var externalCount = 0
    var unclassifiedCount = 0
    var externalUrls = Set<String>()

    for annotation in page.annotations {
        guard (annotation.type ?? "").caseInsensitiveCompare("Link") == .orderedSame else {
            continue
        }

        if let urlAction = annotation.action as? PDFActionURL,
           let url = urlAction.url {
            externalCount += 1
            externalUrls.insert(url.absoluteString)
        } else if annotation.action is PDFActionGoTo
                    || annotation.value(forAnnotationKey: .destination) != nil {
            internalCount += 1
        } else {
            unclassifiedCount += 1
        }
    }

    return LinkMetadata(
        internalCount: internalCount,
        externalCount: externalCount,
        unclassifiedCount: unclassifiedCount,
        externalUrls: externalUrls.sorted()
    )
}

private func render() throws {
    guard CommandLine.arguments.count == 3 else {
        fputs("usage: swift render_pdf_pages.swift <input.pdf> <output-dir>\n", stderr)
        exit(2)
    }

    let inputURL = URL(fileURLWithPath: CommandLine.arguments[1])
    let outputURL = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
    try FileManager.default.createDirectory(at: outputURL, withIntermediateDirectories: true)

    // A failed render must not leave metadata from an older successful run behind.
    let metadataURL = outputURL.appendingPathComponent("render_metadata.json")
    if FileManager.default.fileExists(atPath: metadataURL.path) {
        try FileManager.default.removeItem(at: metadataURL)
    }
    for existingURL in try FileManager.default.contentsOfDirectory(
        at: outputURL,
        includingPropertiesForKeys: nil
    ) where existingURL.lastPathComponent.hasPrefix("page-")
              && existingURL.pathExtension.lowercased() == "png" {
        try FileManager.default.removeItem(at: existingURL)
    }

    let inputData = try Data(contentsOf: inputURL, options: .mappedIfSafe)
    let inputMetadata = InputPDFMetadata(
        filename: inputURL.lastPathComponent,
        bytes: inputData.count,
        sha256: sha256Hex(inputData)
    )

    guard let document = PDFDocument(url: inputURL) else {
        throw RenderFailure(message: "unable to open PDF: \(inputURL.path)")
    }
    guard document.pageCount > 0 else {
        throw RenderFailure(message: "PDF has no pages: \(inputURL.path)")
    }

    var pages = [PageMetadata]()
    var globalExternalUrls = Set<String>()
    var globalHangul = Set<UInt32>()

    print("pages=\(document.pageCount) renderer=PDFKit target_width_pixels=\(targetWidthPixels)")

    for index in 0..<document.pageCount {
        let pageNumber = index + 1
        guard let page = document.page(at: index) else {
            throw RenderFailure(message: "unable to load page \(pageNumber)")
        }

        let bounds = page.bounds(for: .mediaBox)
        guard bounds.width.isFinite, bounds.height.isFinite,
              bounds.width > 0, bounds.height > 0 else {
            throw RenderFailure(message: "invalid media box on page \(pageNumber): \(bounds)")
        }

        let targetWidth = CGFloat(targetWidthPixels)
        let targetHeight = targetWidth * bounds.height / bounds.width
        guard targetHeight.isFinite, targetHeight > 0 else {
            throw RenderFailure(message: "invalid render dimensions on page \(pageNumber)")
        }

        let renderHeightPixels = Int(targetHeight.rounded())
        guard renderHeightPixels > 0 else {
            throw RenderFailure(message: "zero-height render on page \(pageNumber)")
        }

        let thumbnail = page.thumbnail(
            of: NSSize(width: targetWidth, height: targetHeight),
            for: .mediaBox
        )
        guard thumbnail.size.width > 0, thumbnail.size.height > 0 else {
            throw RenderFailure(message: "PDFKit returned an empty thumbnail for page \(pageNumber)")
        }

        guard let bitmap = NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: targetWidthPixels,
            pixelsHigh: renderHeightPixels,
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .deviceRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        ), let context = NSGraphicsContext(bitmapImageRep: bitmap) else {
            throw RenderFailure(message: "unable to allocate bitmap for page \(pageNumber)")
        }
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        context.imageInterpolation = .high
        NSColor.white.setFill()
        NSRect(x: 0, y: 0, width: targetWidth, height: targetHeight).fill()
        thumbnail.draw(
            in: NSRect(x: 0, y: 0, width: targetWidth, height: targetHeight),
            from: .zero,
            operation: .sourceOver,
            fraction: 1.0
        )
        context.flushGraphics()
        NSGraphicsContext.restoreGraphicsState()

        guard let png = bitmap.representation(using: .png, properties: [:]),
              !png.isEmpty else {
            throw RenderFailure(message: "unable to encode page \(pageNumber) as PNG")
        }

        let filename = String(format: "page-%03d.png", pageNumber)
        let pageURL = outputURL.appendingPathComponent(filename)
        try png.write(to: pageURL, options: .atomic)
        let attributes = try FileManager.default.attributesOfItem(atPath: pageURL.path)
        guard let fileSize = attributes[.size] as? NSNumber, fileSize.intValue > 0 else {
            throw RenderFailure(message: "empty PNG written for page \(pageNumber): \(pageURL.path)")
        }

        let text = page.string ?? ""
        let textStats = textMetrics(text)
        let links = linkMetrics(for: page)
        globalHangul.formUnion(textStats.hangul)
        globalExternalUrls.formUnion(links.externalUrls)

        let pageMetadata = PageMetadata(
            page: pageNumber,
            png: filename,
            mediaWidthPoints: roundedPoints(bounds.width),
            mediaHeightPoints: roundedPoints(bounds.height),
            renderWidthPixels: targetWidthPixels,
            renderHeightPixels: renderHeightPixels,
            textCharCount: textStats.characters,
            replacementCharCount: textStats.replacements,
            controlCharCount: textStats.controls,
            unexpectedControlCharCount: textStats.unexpectedControls,
            internalLinkAnnotationCount: links.internalCount,
            externalLinkAnnotationCount: links.externalCount,
            unclassifiedLinkAnnotationCount: links.unclassifiedCount,
            externalUrls: links.externalUrls
        )
        pages.append(pageMetadata)

        print(
            "page=\(pageNumber) width=\(pageMetadata.mediaWidthPoints) "
            + "height=\(pageMetadata.mediaHeightPoints) text_chars=\(textStats.characters) "
            + "replacement_chars=\(textStats.replacements) "
            + "unexpected_controls=\(textStats.unexpectedControls) "
            + "links_internal=\(links.internalCount) links_external=\(links.externalCount)"
        )
    }

    var dimensionCounts = [String: Int]()
    for page in pages {
        let key = "\(page.mediaWidthPoints)x\(page.mediaHeightPoints)"
        dimensionCounts[key, default: 0] += 1
    }
    let mediaDimensions = dimensionCounts.map { key, count -> MediaDimensionMetadata in
        let values = key.split(separator: "x", maxSplits: 1).compactMap { Double($0) }
        return MediaDimensionMetadata(
            widthPoints: values[0],
            heightPoints: values[1],
            pageCount: count
        )
    }.sorted {
        ($0.widthPoints, $0.heightPoints) < ($1.widthPoints, $1.heightPoints)
    }

    let totals = TotalsMetadata(
        textCharCount: pages.reduce(0) { $0 + $1.textCharCount },
        replacementCharCount: pages.reduce(0) { $0 + $1.replacementCharCount },
        controlCharCount: pages.reduce(0) { $0 + $1.controlCharCount },
        unexpectedControlCharCount: pages.reduce(0) { $0 + $1.unexpectedControlCharCount },
        internalLinkAnnotationCount: pages.reduce(0) { $0 + $1.internalLinkAnnotationCount },
        externalLinkAnnotationCount: pages.reduce(0) { $0 + $1.externalLinkAnnotationCount },
        unclassifiedLinkAnnotationCount: pages.reduce(0) { $0 + $1.unclassifiedLinkAnnotationCount }
    )
    let hangulCodepoints = globalHangul.sorted().map { String(format: "U+%04X", $0) }
    let metadata = RenderMetadata(
        schemaVersion: 1,
        renderer: RendererMetadata(
            name: "PDFKit",
            api: "PDFPage.thumbnail(mediaBox)",
            targetWidthPixels: targetWidthPixels
        ),
        inputPdf: inputMetadata,
        pageCount: document.pageCount,
        mediaDimensions: mediaDimensions,
        totals: totals,
        externalUrls: globalExternalUrls.sorted(),
        uniqueHangulCodepointCount: hangulCodepoints.count,
        uniqueHangulCodepoints: hangulCodepoints,
        pages: pages
    )

    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
    encoder.keyEncodingStrategy = .convertToSnakeCase
    var metadataData = try encoder.encode(metadata)
    metadataData.append(0x0A)
    try metadataData.write(to: metadataURL, options: .atomic)

    print(
        "metadata=\(metadataURL.path) pages=\(pages.count) "
        + "hangul_codepoints=\(hangulCodepoints.count) "
        + "internal_links=\(totals.internalLinkAnnotationCount) "
        + "external_links=\(totals.externalLinkAnnotationCount)"
    )
}

let tocMapMode = CommandLine.arguments.dropFirst().first == "--toc-map"
do {
    if tocMapMode {
        try writeTocMap()
    } else {
        try render()
    }
} catch {
    let operation = tocMapMode ? "toc-map" : "render"
    fputs("\(operation) failed: \(error.localizedDescription)\n", stderr)
    exit(1)
}
