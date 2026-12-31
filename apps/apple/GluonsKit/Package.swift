// swift-tools-version: 6.0
import PackageDescription

// Everything the iPhone and Mac app knows that is not a screen. It has no third-party dependencies,
// and `swift test` covers it on a Mac without a simulator.
let package = Package(
    name: "GluonsKit",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "GluonsKit", targets: ["GluonsKit"])],
    targets: [
        .target(name: "GluonsKit"),
        .testTarget(name: "GluonsKitTests", dependencies: ["GluonsKit"]),
    ]
)
