// Draws PrinterLink's app icon (1024x1024 PNG). Run: swift make_icon.swift out.png
import AppKit
import CoreGraphics

let S: CGFloat = 1024
let out = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "icon.png"
let cs = CGColorSpace(name: CGColorSpace.sRGB)!
let ctx = CGContext(data: nil, width: Int(S), height: Int(S), bitsPerComponent: 8, bytesPerRow: 0,
                    space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
func rgb(_ h: UInt32, _ a: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat((h >> 16) & 255) / 255, green: CGFloat((h >> 8) & 255) / 255, blue: CGFloat(h & 255) / 255, alpha: a)
}
func rr(_ r: CGRect, _ rad: CGFloat) -> CGPath { CGPath(roundedRect: r, cornerWidth: rad, cornerHeight: rad, transform: nil) }

// macOS icon grid: 824 pt artwork centred on a 1024 canvas, continuous-corner radius ~185.
let tile = CGRect(x: 100, y: 100, width: 824, height: 824)
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 28, color: rgb(0x000000, 0.35))
ctx.addPath(rr(tile, 185)); ctx.setFillColor(rgb(0x0E5A66)); ctx.fillPath()
ctx.restoreGState()
ctx.saveGState()
ctx.addPath(rr(tile, 185)); ctx.clip()
let bg = CGGradient(colorsSpace: cs, colors: [rgb(0x17A2A8), rgb(0x0C5F73), rgb(0x0A2E45)] as CFArray, locations: [0, 0.55, 1])!
ctx.drawLinearGradient(bg, start: CGPoint(x: 260, y: 924), end: CGPoint(x: 760, y: 100), options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
// soft top highlight
let hi = CGGradient(colorsSpace: cs, colors: [rgb(0xFFFFFF, 0.16), rgb(0xFFFFFF, 0)] as CFArray, locations: [0, 1])!
ctx.drawRadialGradient(hi, startCenter: CGPoint(x: 400, y: 860), startRadius: 0, endCenter: CGPoint(x: 400, y: 860), endRadius: 520, options: [])
ctx.restoreGState()

let white = rgb(0xF7FBFC)
// Printer enclosure: a thick rounded frame.
let frame = CGRect(x: 262, y: 248, width: 500, height: 520)
ctx.setStrokeColor(white); ctx.setLineWidth(40); ctx.setLineJoin(.round)
ctx.addPath(rr(frame, 64)); ctx.strokePath()
// Gantry bar and print head.
ctx.setFillColor(white)
ctx.addPath(rr(CGRect(x: 282, y: 636, width: 460, height: 30), 15)); ctx.fillPath()
ctx.addPath(rr(CGRect(x: 432, y: 584, width: 112, height: 96), 22)); ctx.fillPath()
let nozzle = CGMutablePath()
nozzle.move(to: CGPoint(x: 462, y: 590)); nozzle.addLine(to: CGPoint(x: 514, y: 590))
nozzle.addLine(to: CGPoint(x: 496, y: 548)); nozzle.addLine(to: CGPoint(x: 480, y: 548)); nozzle.closeSubpath()
ctx.addPath(nozzle); ctx.fillPath()
// The print: stacked layers, warm filament colour, top layer being laid down.
let layers: [(CGFloat, CGFloat)] = [(360, 304), (376, 272), (392, 240), (408, 208)]
for (i, (x, w)) in layers.enumerated() {
    let y = 290 + CGFloat(i) * 46
    ctx.setFillColor(rgb(i % 2 == 0 ? 0xFF9F43 : 0xFFB86B))
    ctx.addPath(rr(CGRect(x: x, y: y, width: w, height: 38), 19)); ctx.fillPath()
}
ctx.setFillColor(rgb(0xFFD29A))
ctx.addPath(rr(CGRect(x: 424, y: 474, width: 64, height: 32), 16)); ctx.fillPath()
// Bed.
ctx.setFillColor(white)
ctx.addPath(rr(CGRect(x: 318, y: 262, width: 388, height: 18), 9)); ctx.fillPath()
// Link: two signal arcs at the top right of the frame.
ctx.setStrokeColor(white); ctx.setLineCap(.round); ctx.setLineWidth(30)
for r in [CGFloat(66), 114] {
    ctx.addArc(center: CGPoint(x: 762, y: 768), radius: r, startAngle: .pi * 0.06, endAngle: .pi * 0.44, clockwise: false)
    ctx.strokePath()
}
ctx.setFillColor(rgb(0xFF9F43))
ctx.addEllipse(in: CGRect(x: 740, y: 746, width: 44, height: 44)); ctx.fillPath()

let img = ctx.makeImage()!
let rep = NSBitmapImageRep(cgImage: img)
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
