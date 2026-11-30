import CryptoKit
import UIKit

/**
 The app updates itself from the GitHub releases, as the Android app does (android/…/Updater.kt): the newest release
 with a `BAMS-iOS-<v>.ipa` (not every release has one), checked against the SHA-256 GitHub lists for it, then handed to
 TrollStore (Open in…), which installs it over this app and keeps its data. The app downloads and checks the file
 itself: TrollStore's install link would download its own, unchecked copy.

 TrollStore replaces the app but leaves it running, so the app closes itself once the file is handed over: the person
 opens it again when TrollStore has installed it.

 Offered once a day when the app opens; the bundled Servers page has a button (phone/pages.tsx AppUpdate). Test builds
 (GitHub Actions without a release, marked by a `test-build` file in the app) never offer one by themselves, as
 Android's debug builds don't; their button also finds pre-releases, so an update can be tried without a real release.
 */
enum Updater {
    struct Release {
        let version: String
        let url: URL
        let sha256: String
        let size: Int
        var json: [String: Any] { ["version": version, "size": size] }
    }

    static let releases = URL(string: "https://api.github.com/repos/TomSomerville/bams/releases?per_page=50")!

    static var testBuild: Bool { Bundle.main.url(forResource: "test-build", withExtension: nil) != nil }

    /** The newest release with an IPA, if it's newer than this app. */
    static func check() async throws -> Release? {
        var req = URLRequest(url: releases, timeoutInterval: 20)
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        let data: Data, resp: URLResponse
        do { (data, resp) = try await Http.session.data(for: req) } catch {
            throw HttpError(status: 0, message: "Can't reach GitHub right now.")
        }
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200, let list = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]] else {
            throw HttpError(status: code, message: "GitHub didn't answer (HTTP \(code)). Try again later.")
        }
        var best: Release?
        for r in list {
            if r["draft"] as? Bool == true { continue }
            if r["prerelease"] as? Bool == true && !testBuild { continue }
            for a in r["assets"] as? [[String: Any]] ?? [] {
                guard let name = a["name"] as? String, let v = version(of: name),
                      let digest = a["digest"] as? String, digest.hasPrefix("sha256:"),  // nothing to check it against: not offered
                      let u = (a["browser_download_url"] as? String).flatMap(URL.init(string:)) else { continue }
                if best == nil || newer(v, than: best!.version) {
                    best = Release(version: v, url: u, sha256: String(digest.dropFirst(7)), size: a["size"] as? Int ?? 0)
                }
            }
        }
        guard let b = best, newer(b.version, than: App.version) else { return nil }
        return b
    }

    /** Download [r] and check it against GitHub's SHA-256: the file to hand to TrollStore. */
    static func download(_ r: Release) async throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("update", isDirectory: true)
        try? FileManager.default.removeItem(at: dir)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let (tmp, resp): (URL, URLResponse)
        do { (tmp, resp) = try await Http.session.download(from: r.url) } catch {
            throw HttpError(status: 0, message: "Can't reach GitHub right now.")
        }
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else { throw HttpError(status: code, message: "The download failed (HTTP \(code)). Try again later.") }
        let digest = SHA256.hash(data: try Data(contentsOf: tmp, options: .mappedIfSafe))
        let hex = digest.map { String(format: "%02x", $0) }.joined()
        guard hex == r.sha256.lowercased() else { throw HttpError(status: 0, message: "The download was damaged. Try again.") }
        let ipa = dir.appendingPathComponent("BAMS-iOS-\(r.version).ipa")
        try FileManager.default.moveItem(at: tmp, to: ipa)
        return ipa
    }

    /** "0.2.10" from "BAMS-iOS-0.2.10.ipa". */
    static func version(of name: String) -> String? {
        guard name.hasPrefix("BAMS-iOS-"), name.hasSuffix(".ipa") else { return nil }
        let v = String(name.dropFirst(9).dropLast(4))
        return v.range(of: "^\\d+(\\.\\d+)*$", options: .regularExpression) != nil ? v : nil
    }

    /** "0.2.10" is newer than "0.2.9". */
    static func newer(_ a: String, than b: String) -> Bool {
        let x = a.split(separator: ".").map { Int($0) ?? 0 }, y = b.split(separator: ".").map { Int($0) ?? 0 }
        for i in 0..<max(x.count, y.count) {
            let d = (i < x.count ? x[i] : 0) - (i < y.count ? y[i] : 0)
            if d != 0 { return d > 0 }
        }
        return false
    }
}
