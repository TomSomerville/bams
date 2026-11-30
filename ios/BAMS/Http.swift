import Foundation

/** A server's refusal or an unreachable server, with a message for the person. */
struct HttpError: LocalizedError {
    let status: Int
    let message: String
    var errorDescription: String? { message }
}

/** Talking to a BAMS server from the app itself (the page talks to it on its own). */
enum Http {
    static let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.httpAdditionalHeaders = ["User-Agent": App.userAgent]
        return URLSession(configuration: c)
    }()

    /** `/api/hello` at [base]: {app, version, name, id} if a BAMS server answers there quickly, else nil. */
    static func hello(_ base: String, timeout: TimeInterval = 3) async -> [String: Any]? {
        guard let url = URL(string: base + "/api/hello") else { return nil }
        let r = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        do {
            let (data, resp) = try await session.data(for: r)
            guard (resp as? HTTPURLResponse)?.statusCode == 200,
                  let o = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  o["app"] as? String == "bams" else { return nil }
            return o
        } catch {
            App.log("hello \(base): \(error.localizedDescription)")
            return nil
        }
    }
}
