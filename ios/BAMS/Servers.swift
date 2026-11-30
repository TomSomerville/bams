import Foundation

/**
 The BAMS servers this iPad knows, each with every address it was reached at (home: 192.168.1.5:8484, away: a
 domain), as on Android (android/…/Servers.kt). A server is known by the id `/api/hello` gives, the same at every
 address. `shown` ones are the app's servers (the web UI is loaded from them).
 */
final class Servers {
    struct Server: Codable {
        var id: String
        var name: String
        var addresses: [String]
        var shown: Bool
        /** bearer token for a server the web UI connected to (not shown by the app); nil = the web view's cookie */
        var token: String?
    }

    private struct Saved: Codable {
        var last: String?
        var servers: [Server]
    }

    static let defaultPort = 8484

    private let file: URL
    private let lock = NSLock()
    private var list: [Server] = []
    /** id of the server last opened (tried first) */
    private(set) var last: String?
    /** id -> (address that answered, when) */
    private var reached: [String: (String?, Date)] = [:]

    init() {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        file = dir.appendingPathComponent("servers.json")
        if let data = try? Data(contentsOf: file), let s = try? JSONDecoder().decode(Saved.self, from: data) {
            list = s.servers
            last = s.last
        }
    }

    private func locked<T>(_ f: () -> T) -> T {
        lock.lock()
        defer { lock.unlock() }
        return f()
    }

    /** Call with the lock held. */
    private func save() {
        if let data = try? JSONEncoder().encode(Saved(last: last, servers: list)) {
            try? data.write(to: file, options: .atomic)
        }
    }

    func all() -> [Server] { locked { list } }
    func shown() -> [Server] { locked { list.filter { $0.shown } } }
    func get(_ id: String) -> Server? { locked { list.first { $0.id == id } } }

    /** Which of the app's servers an address/page origin belongs to. */
    func forOrigin(_ origin: String) -> Server? {
        let o = Servers.origin(origin)
        return locked { list.first { s in s.shown && s.addresses.contains { Servers.origin($0) == o } } }
    }

    /** Connect to what someone typed ("192.168.1.5", "media.example.com", "host:9000", "https://…"): the server that
     *  answers is added (or this address is added to it, when it's one already known). */
    func add(_ typed: String) async throws -> (Server, String) {
        let tried = try Servers.candidates(typed)
        for base in tried {
            guard let h = await Http.hello(base, timeout: 5), let id = h["id"] as? String else { continue }
            let s = remember(id: id, name: h["name"] as? String ?? base, address: base, token: nil, shown: true)
            locked {
                last = s.id
                reached[s.id] = (base, Date())
                save()
            }
            return (s, base)
        }
        throw HttpError(status: 0, message: "No BAMS server answered at \(tried[0]). Check the address, and that this iPad "
            + "is on a network that reaches it.")
    }

    /** A server met through the page (its address, maybe a token): kept, merged with what's known. */
    @discardableResult
    func remember(id: String, name: String, address: String, token: String?, shown: Bool = false) -> Server {
        let base = Servers.origin(address)
        return locked {
            var i = list.firstIndex { $0.id == id }
            if i == nil {
                list.append(Server(id: id, name: name, addresses: [], shown: shown, token: nil))
                i = list.count - 1
            }
            if !name.isEmpty { list[i!].name = name }
            if !list[i!].addresses.contains(base) { list[i!].addresses.append(base) }
            if shown { list[i!].shown = true }
            if let t = token { list[i!].token = t }
            save()
            return list[i!]
        }
    }

    func remove(_ id: String) {
        locked {
            list.removeAll { $0.id == id }
            if last == id { last = nil }
            save()
        }
    }

    func removeAddress(_ id: String, _ address: String) {
        locked {
            if let i = list.firstIndex(where: { $0.id == id }) { list[i].addresses.removeAll { $0 == address } }
            save()
        }
    }

    /** Server [id] was opened at [address]: tried first next time. */
    func opened(_ id: String, _ address: String) {
        let base = Servers.origin(address)
        locked {
            last = id
            reached[id] = (base, Date())
            if let i = list.firstIndex(where: { $0.id == id }) {
                list[i].addresses.removeAll { $0 == base }
                list[i].addresses.insert(base, at: 0)
            }
            save()
        }
    }

    /** An address of server [id] that answers now (the last one that did first), or nil. */
    func reach(_ id: String, fresh: Bool = false) async -> String? {
        guard let s = get(id) else { return nil }
        let known: (String?, Date)? = locked { reached[id] }
        if !fresh, let k = known, Date().timeIntervalSince(k.1) < 20 { return k.0 }
        let first = known?.0
        let order = (first.map { [$0] } ?? []) + s.addresses.filter { $0 != first }
        var hit: String?
        for a in order {
            if let h = await Http.hello(a), h["id"] as? String == id {
                hit = a
                break
            }
        }
        locked { reached[id] = (hit, Date()) }
        return hit
    }

    /** The first of the app's servers that answers (the last opened first), with its address. */
    func findAny() async -> (Server, String)? {
        let order = shown().sorted { a, _ in a.id == last }
        for s in order {
            if let base = await reach(s.id, fresh: true) { return (s, base) }
        }
        return nil
    }

    func forget(_ id: String) {
        locked { _ = reached.removeValue(forKey: id) }
    }

    /** "http://host:port" in lower case, the way addresses are kept and compared. */
    static func origin(_ url: String) -> String {
        guard let u = URLComponents(string: url.trimmingCharacters(in: .whitespaces)), let scheme = u.scheme,
              let host = u.host else { return url.lowercased() }
        let port = u.port.map { ":\($0)" } ?? ""
        return "\(scheme)://\(host)\(port)".lowercased()
    }

    /** Addresses to try for what someone typed, like Android's and the web UI's. */
    static func candidates(_ typed: String) throws -> [String] {
        var a = typed.trimmingCharacters(in: .whitespaces)
        while a.hasSuffix("/") { a.removeLast() }
        if a.hasSuffix("/api") { a.removeLast(4) }
        if a.isEmpty { throw HttpError(status: 0, message: "Type the address of your BAMS server.") }
        if a.range(of: "^https?://", options: [.regularExpression, .caseInsensitive]) != nil { return [origin(a)] }
        if a.range(of: "[\\s/\\\\?#@]", options: .regularExpression) != nil {
            throw HttpError(status: 0, message: "That doesn't look like a server address.")
        }
        if a.range(of: ":\\d+$", options: .regularExpression) != nil { return ["http://\(a)", "https://\(a)"] }
        return ["http://\(a):\(defaultPort)", "https://\(a)", "http://\(a)"]
    }
}
