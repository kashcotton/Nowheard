// swift-tools-version: 5.9
import PackageDescription

let package = Package(name: "AirScrobble", platforms: [.macOS(.v14)], targets: [
    .executableTarget(name: "AirScrobble"),
    .testTarget(name: "AirScrobbleTests", dependencies: ["AirScrobble"])
])
