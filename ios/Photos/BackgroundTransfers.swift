import Foundation

final class BackgroundTransfers: NSObject, URLSessionTaskDelegate, URLSessionDataDelegate {
    static let shared = BackgroundTransfers()
    static let identifier = "family.huckaby.photos.uploads"
    private var continuations: [Int: CheckedContinuation<Void, Error>] = [:]
    private let lock = NSLock()
    var eventsFinished: (() -> Void)?
    var transferFinished: (() -> Void)?
    lazy var session: URLSession = {
        let config = URLSessionConfiguration.background(withIdentifier: Self.identifier)
        config.sessionSendsLaunchEvents = true
        config.isDiscretionary = false
        config.httpMaximumConnectionsPerHost = 1
        return URLSession(configuration: config, delegate: self, delegateQueue: nil)
    }()
    func hasActiveTasks() async -> Bool { !(await session.allTasks).isEmpty }
    func upload(request: URLRequest, file: URL) async throws {
        try await withCheckedThrowingContinuation { continuation in
            let task = session.uploadTask(with: request, fromFile: file)
            task.taskDescription = file.path
            lock.lock(); continuations[task.taskIdentifier] = continuation; lock.unlock()
            task.resume()
        }
    }
    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        lock.lock(); let continuation = continuations.removeValue(forKey: task.taskIdentifier); lock.unlock()
        let status = (task.response as? HTTPURLResponse)?.statusCode ?? 0
        if let error { continuation?.resume(throwing: error) }
        else if !(200..<300).contains(status) { continuation?.resume(throwing: PhotoError.message("Upload returned \(status); will reconcile before retry")) }
        else { continuation?.resume() }
        if let path = task.taskDescription { try? FileManager.default.removeItem(atPath: path) }
        transferFinished?()
    }
    func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        DispatchQueue.main.async { self.eventsFinished?(); self.eventsFinished = nil }
    }
}
