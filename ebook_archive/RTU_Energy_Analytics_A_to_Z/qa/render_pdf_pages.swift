import AppKit
import Foundation
import PDFKit

guard CommandLine.arguments.count == 3 else {
    fputs("usage: swift render_pdf_pages.swift <input.pdf> <output-dir>\n", stderr)
    exit(2)
}

let inputURL = URL(fileURLWithPath: CommandLine.arguments[1])
let outputURL = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
try FileManager.default.createDirectory(at: outputURL, withIntermediateDirectories: true)

guard let document = PDFDocument(url: inputURL) else {
    fputs("unable to open PDF: \(inputURL.path)\n", stderr)
    exit(1)
}

print("pages=\(document.pageCount)")
for index in 0..<document.pageCount {
    guard let page = document.page(at: index) else { continue }
    let bounds = page.bounds(for: .mediaBox)
    let targetWidth: CGFloat = 595
    let targetHeight = targetWidth * bounds.height / bounds.width
    let thumbnail = page.thumbnail(
        of: NSSize(width: targetWidth, height: targetHeight),
        for: .mediaBox
    )
    let flattened = NSImage(size: NSSize(width: targetWidth, height: targetHeight))
    flattened.lockFocus()
    NSColor.white.setFill()
    NSRect(x: 0, y: 0, width: targetWidth, height: targetHeight).fill()
    thumbnail.draw(in: NSRect(x: 0, y: 0, width: targetWidth, height: targetHeight))
    flattened.unlockFocus()
    guard
        let tiff = flattened.tiffRepresentation,
        let bitmap = NSBitmapImageRep(data: tiff),
        let png = bitmap.representation(using: .png, properties: [:])
    else {
        fputs("unable to render page \(index + 1)\n", stderr)
        continue
    }

    let filename = String(format: "page-%03d.png", index + 1)
    try png.write(to: outputURL.appendingPathComponent(filename))
    let textCount = page.string?.count ?? 0
    print("page=\(index + 1) width=\(Int(bounds.width)) height=\(Int(bounds.height)) text_chars=\(textCount)")
}
