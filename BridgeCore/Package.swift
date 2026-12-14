// swift-tools-version: 5.9
// Pure logic for Glasses Bridge: no Meta toolkit, no UIKit, so it builds and
// tests on any Mac with `swift test --package-path BridgeCore`.
import PackageDescription

let package = Package(
    name: "BridgeCore",
    platforms: [.iOS(.v17), .macOS(.v13)],
    products: [
        .library(name: "BridgeCore", targets: ["BridgeCore"]),
    ],
    targets: [
        .target(name: "BridgeCore"),
        .testTarget(name: "BridgeCoreTests", dependencies: ["BridgeCore"]),
    ]
)
