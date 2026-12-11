import XCTest
@testable import PhotosCore

final class LedgerTests: XCTestCase {
    func testRejectsUnsafeServerOrigins() throws {
        XCTAssertEqual(try PhotoAPI.validate("https://photos.huckaby.family").host, "photos.huckaby.family")
        for invalid in ["http://photos.local", "https://secret@photos.local", "https://photos.local/path", "https://photos.local?token=x"] {
            XCTAssertThrowsError(try PhotoAPI.validate(invalid))
        }
    }
    @MainActor func testLedgerSurvivesRestart() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let ledger = try UploadLedger(directory: directory)
        let item = BackupItem(id: "local-photo", fingerprint: "modified-1", capturedAt: "2026-12-01", mediaType: "live")
        try ledger.save(item)
        let reopened = try UploadLedger(directory: directory)
        XCTAssertEqual(reopened.data.items[item.id]?.fingerprint, "modified-1")
        XCTAssertEqual(reopened.data.items[item.id]?.state, "pending")
        XCTAssertEqual(reopened.data.deviceID, ledger.data.deviceID)
    }
    @MainActor func testCorruptLedgerIsNotSilentlyReplaced() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try Data("not JSON".utf8).write(to: directory.appendingPathComponent("ledger.json"))
        XCTAssertThrowsError(try UploadLedger(directory: directory))
    }
}
