// Draws every app icon from the shapes in apps/web/public/icon.svg. Run it again if that mark changes:
//   swift apps/apple/scripts/make_icons.swift apps/apple/Gluons/Assets.xcassets
import AppKit

let assets = URL(fileURLWithPath: CommandLine.arguments.dropFirst().first ?? "apps/apple/Gluons/Assets.xcassets")
let green = CGColor(srgbRed: 0x10 / 255, green: 0x23 / 255, blue: 0x1C / 255, alpha: 1)
let mint = CGColor(srgbRed: 0x9C / 255, green: 0xF1 / 255, blue: 0xBD / 255, alpha: 1)
let white = CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 1)

enum Shape { case full, rounded }

func draw(_ pixels: Int, _ shape: Shape, background: CGColor?, mark: CGColor, opaque: Bool) -> Data {
    let alpha = opaque ? CGImageAlphaInfo.noneSkipLast : .premultipliedLast
    let context = CGContext(data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: alpha.rawValue)!
    let side = CGFloat(pixels)
    // A Mac icon carries its own rounded shape and margin. A phone icon fills the square and iOS rounds it.
    let box = shape == .full ? CGRect(x: 0, y: 0, width: side, height: side) : CGRect(x: side * 100 / 1024, y: side * 100 / 1024, width: side * 824 / 1024, height: side * 824 / 1024)
    if let background {
        context.setFillColor(background)
        context.addPath(shape == .full ? CGPath(rect: box, transform: nil) : CGPath(roundedRect: box, cornerWidth: box.width * 0.2237, cornerHeight: box.width * 0.2237, transform: nil))
        context.fillPath()
    }
    // The drawing is 64 units wide with y pointing down.
    context.translateBy(x: box.minX, y: box.maxY)
    context.scaleBy(x: box.width / 64, y: -box.height / 64)
    context.setStrokeColor(mark)
    context.setFillColor(mark)
    context.setLineWidth(3)
    context.addLines(between: [CGPoint(x: 19, y: 22), CGPoint(x: 44, y: 23), CGPoint(x: 35, y: 47), CGPoint(x: 19, y: 22), CGPoint(x: 34, y: 14), CGPoint(x: 44, y: 23)])
    context.strokePath()
    for (x, y, radius) in [(19, 22, 5), (44, 23, 5), (35, 47, 5), (34, 14, 4)] as [(CGFloat, CGFloat, CGFloat)] {
        context.fillEllipse(in: CGRect(x: x - radius, y: y - radius, width: radius * 2, height: radius * 2))
    }
    return NSBitmapImageRep(cgImage: context.makeImage()!).representation(using: .png, properties: [:])!
}

func write(_ folder: String, _ files: [String: Data], _ contents: [String: Any]) throws {
    let place = assets.appendingPathComponent(folder)
    try FileManager.default.createDirectory(at: place, withIntermediateDirectories: true)
    for (name, data) in files { try data.write(to: place.appendingPathComponent(name)) }
    var all = contents
    all["info"] = ["author": "xcode", "version": 1]
    try JSONSerialization.data(withJSONObject: all, options: [.prettyPrinted, .sortedKeys]).write(to: place.appendingPathComponent("Contents.json"))
}

var files = ["ios.png": draw(1024, .full, background: green, mark: mint, opaque: true),
             "ios-dark.png": draw(1024, .full, background: nil, mark: mint, opaque: false),
             "ios-tinted.png": draw(1024, .full, background: nil, mark: white, opaque: false)]
var images: [[String: Any]] = [["filename": "ios.png", "idiom": "universal", "platform": "ios", "size": "1024x1024"]]
for (file, look) in [("ios-dark.png", "dark"), ("ios-tinted.png", "tinted")] {
    images.append(["appearances": [["appearance": "luminosity", "value": look]], "filename": file, "idiom": "universal", "platform": "ios", "size": "1024x1024"])
}
for points in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let name = "mac-\(points)@\(scale)x.png"
        files[name] = draw(points * scale, .rounded, background: green, mark: mint, opaque: false)
        images.append(["filename": name, "idiom": "mac", "scale": "\(scale)x", "size": "\(points)x\(points)"])
    }
}
try write("", [:], [:])
try write("AppIcon.appiconset", files, ["images": images])
try write("Mark.imageset", ["mark.png": draw(432, .full, background: green, mark: mint, opaque: true)], ["images": [["filename": "mark.png", "idiom": "universal"]]])
func colour(_ hex: Int) -> [String: Any] {
    let part = { (shift: Int) in String(format: "0x%02X", hex >> shift & 0xFF) }
    return ["color-space": "srgb", "components": ["alpha": "1.000", "red": part(16), "green": part(8), "blue": part(0)]]
}
try write("AccentColor.colorset", [:], ["colors": [["color": colour(0x1D7A50), "idiom": "universal"],
    ["appearances": [["appearance": "luminosity", "value": "dark"]], "color": colour(0x7BD9A8), "idiom": "universal"]]])
print("Wrote \(files.count + 1) images to \(assets.path)")
