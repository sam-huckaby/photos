// swift-tools-version: 5.9
import PackageDescription
let package = Package(
    name: "PhotosCore",
    platforms: [.macOS(.v13)],
    products: [.library(name: "PhotosCore", targets: ["PhotosCore"])],
    targets: [
        .target(name: "PhotosCore", path: "Photos",
                exclude: ["BackupEngine.swift", "BackgroundTransfers.swift", "PhotosApp.swift", "Info.plist"],
                sources: ["PhotoAPI.swift", "UploadLedger.swift"]),
        .testTarget(name: "PhotosCoreTests", dependencies: ["PhotosCore"], path: "Tests"),
    ]
)
