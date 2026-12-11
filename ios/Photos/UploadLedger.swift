import Foundation
import Combine
import SQLite3

struct BackupItem: Codable, Identifiable {
    let id: String
    var fingerprint: String
    var capturedAt: String
    var mediaType: String
    var state: String = "pending"
    var error: String?
    var resources: [UploadResource] = []
    var session: UploadSession?
}
struct LedgerData: Codable {
    var deviceID: String = UUID().uuidString
    var items: [String: BackupItem] = [:]
    var lastContact: Date?
}
private struct LedgerMeta: Codable {
    var deviceID: String
    var lastContact: Date?
}
@MainActor final class UploadLedger: ObservableObject {
    @Published private(set) var data = LedgerData()
    let directory: URL
    private var database: OpaquePointer?
    private let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

    init(directory: URL? = nil) throws {
        let base = directory ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Photos", isDirectory: true)
        self.directory = base
        try FileManager.default.createDirectory(at: base, withIntermediateDirectories: true)
        var values = URLResourceValues(); values.isExcludedFromBackup = true
        var mutableBase = base; try mutableBase.setResourceValues(values)
        let legacy = base.appendingPathComponent("ledger.json")
        let databaseFile = base.appendingPathComponent("ledger.sqlite")
        // Never silently discard a corrupt ledger. Retain legacy state during migration.
        let legacyData = !FileManager.default.fileExists(atPath: databaseFile.path) && FileManager.default.fileExists(atPath: legacy.path)
            ? try JSONDecoder().decode(LedgerData.self, from: Data(contentsOf: legacy)) : nil
        guard sqlite3_open_v2(databaseFile.path, &database, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX, nil) == SQLITE_OK else {
            throw PhotoError.message("Cannot open upload ledger")
        }
        sqlite3_busy_timeout(database, 1000)
        try execute("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY,json TEXT NOT NULL); CREATE TABLE IF NOT EXISTS metadata(id INTEGER PRIMARY KEY CHECK(id=1),json TEXT NOT NULL);")
        if let json = try read("SELECT json FROM metadata WHERE id=1").first {
            let meta = try JSONDecoder().decode(LedgerMeta.self, from: Data(json.utf8))
            data.deviceID = meta.deviceID; data.lastContact = meta.lastContact
        }
        for json in try read("SELECT json FROM items") {
            let item = try JSONDecoder().decode(BackupItem.self, from: Data(json.utf8))
            data.items[item.id] = item
        }
        if let legacyData {
            data = legacyData
            try merge(Array(legacyData.items.values))
            try FileManager.default.moveItem(at: legacy, to: base.appendingPathComponent("ledger.migrated.json"))
        }
        try persist()
        #if os(iOS)
        for suffix in ["", "-wal", "-shm"] {
            let path = databaseFile.path + suffix
            if FileManager.default.fileExists(atPath: path) {
                try FileManager.default.setAttributes([.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication], ofItemAtPath: path)
            }
        }
        #endif
    }
    deinit { sqlite3_close(database) }
    func save(_ item: BackupItem) throws {
        try write(item)
        data.items[item.id] = item
    }
    func merge(_ items: [BackupItem]) throws {
        guard !items.isEmpty else { return }
        try execute("BEGIN IMMEDIATE")
        do {
            for item in items { try write(item) }
            try execute("COMMIT")
        } catch { try? execute("ROLLBACK"); throw error }
        for item in items { data.items[item.id] = item }
    }
    func contact() throws { data.lastContact = Date(); try persist() }
    func persist() throws {
        let json = String(decoding: try JSONEncoder().encode(LedgerMeta(deviceID: data.deviceID, lastContact: data.lastContact)), as: UTF8.self)
        try bound("INSERT OR REPLACE INTO metadata(id,json) VALUES(1,?)", values: [json])
    }
    private func write(_ item: BackupItem) throws {
        let json = String(decoding: try JSONEncoder().encode(item), as: UTF8.self)
        try bound("INSERT OR REPLACE INTO items(id,json) VALUES(?,?)", values: [item.id, json])
    }
    private func execute(_ sql: String) throws {
        guard sqlite3_exec(database, sql, nil, nil, nil) == SQLITE_OK else { throw failure() }
    }
    private func bound(_ sql: String, values: [String]) throws {
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(database, sql, -1, &statement, nil) == SQLITE_OK else { throw failure() }
        defer { sqlite3_finalize(statement) }
        for (index, value) in values.enumerated() {
            let result = value.withCString { sqlite3_bind_text(statement, Int32(index + 1), $0, -1, transient) }
            guard result == SQLITE_OK else { throw failure() }
        }
        guard sqlite3_step(statement) == SQLITE_DONE else { throw failure() }
    }
    private func read(_ sql: String) throws -> [String] {
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(database, sql, -1, &statement, nil) == SQLITE_OK else { throw failure() }
        defer { sqlite3_finalize(statement) }
        var values: [String] = []
        while true {
            let result = sqlite3_step(statement)
            if result == SQLITE_DONE { return values }
            guard result == SQLITE_ROW, let text = sqlite3_column_text(statement, 0) else { throw failure() }
            values.append(String(cString: text))
        }
    }
    private func failure() -> PhotoError {
        PhotoError.message("Upload ledger: \(String(cString: sqlite3_errmsg(database)))")
    }
}
