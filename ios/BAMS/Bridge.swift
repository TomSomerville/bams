import WebKit

/**
 The page's way to the app (web/src/android.ts), the same messages as the Android app's (android/…/Bridge.kt): a
 message is {id, type, ...}; the answer is {reply: id, ok, data | error}; events go to the page as {event, data}.

 The page gets `window.bamsApp` from a script injected at document start (android.ts reads it once as it loads), with
 the app's version and `features`. Every page in the web view gets the script, so each message is checked here: only
 the app's own pages (bams-app://app) and its servers' pages, main frame only. Only the app's own pages may change the
 servers.
 */
@MainActor
final class Bridge: NSObject, WKScriptMessageHandler {
    static let name = "bams"
    weak var controller: WebController?

    /** The script that gives the page `window.bamsApp`, and the page's console in the iPad's log. */
    static func scripts() -> [WKUserScript] {
        let features = (try? JSONSerialization.data(withJSONObject: App.features)).flatMap { String(data: $0, encoding: .utf8) } ?? "[]"
        let version = (try? JSONSerialization.data(withJSONObject: [App.version])).flatMap { String(data: $0, encoding: .utf8) } ?? "[\"?\"]"
        let shim = """
        (function () {
          if (window.bamsApp) return;
          var listeners = [];
          window.bamsApp = {
            platform: "ios", version: \(version)[0], features: \(features),
            postMessage: function (m) { window.webkit.messageHandlers.\(name).postMessage(m); },
            addEventListener: function (t, f) { if (t === "message") listeners.push(f); },
            __deliver: function (d) { listeners.forEach(function (f) { try { f({ data: d }); } catch (e) {} }); }
          };
        })();
        """
        let console = """
        (function () {
          var post = function (level, args) {
            try {
              window.webkit.messageHandlers.console.postMessage(level + ": " + Array.prototype.map.call(args, function (a) {
                try { return typeof a === "string" ? a : JSON.stringify(a); } catch (e) { return String(a); }
              }).join(" "));
            } catch (e) {}
          };
          ["warn", "error"].forEach(function (l) {
            var o = console[l]; console[l] = function () { post(l, arguments); o.apply(console, arguments); };
          });
          window.addEventListener("error", function (e) { post("uncaught", [e.message + " at " + e.filename + ":" + e.lineno]); });
          window.addEventListener("unhandledrejection", function (e) { post("unhandled rejection", [String(e.reason)]); });
        })();
        """
        // no pinch zoom, as in the Android app
        let zoom = """
        (function () {
          var m = document.querySelector('meta[name="viewport"]');
          if (!m) { m = document.createElement("meta"); m.name = "viewport"; m.content = "width=device-width, initial-scale=1"; document.head.appendChild(m); }
          if (m.content.indexOf("user-scalable") < 0) m.content += ", maximum-scale=1, user-scalable=no";
        })();
        """
        return [
            WKUserScript(source: shim, injectionTime: .atDocumentStart, forMainFrameOnly: true),
            WKUserScript(source: console, injectionTime: .atDocumentStart, forMainFrameOnly: true),
            WKUserScript(source: zoom, injectionTime: .atDocumentEnd, forMainFrameOnly: true),
        ]
    }

    /** An event for the page (it fires `bams:<name>` on window). */
    func event(_ name: String, _ data: Any? = nil) {
        send(["event": name, "data": data ?? NSNull()])
    }

    private func send(_ o: [String: Any]) {
        guard let web = controller?.web,
              let data = try? JSONSerialization.data(withJSONObject: o),
              let text = String(data: data, encoding: .utf8) else { return }
        web.callAsyncJavaScript("if (window.bamsApp && window.bamsApp.__deliver) window.bamsApp.__deliver(m)",
                                arguments: ["m": text], in: nil, in: .page, completionHandler: nil)
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        if message.name == "console" {
            App.log("page \(message.body)")
            return
        }
        guard message.frameInfo.isMainFrame, let text = message.body as? String,
              let m = (try? JSONSerialization.jsonObject(with: Data(text.utf8))) as? [String: Any] else { return }
        let o = message.frameInfo.securityOrigin
        let origin = Servers.origin("\(o.protocol)://\(o.host)\(o.port > 0 ? ":\(o.port)" : "")")
        let ownPage = o.protocol == AppPages.scheme
        guard ownPage || App.servers.forOrigin(origin) != nil else { return }  // not one of the app's pages: no answer
        let id = m["id"] ?? NSNull()
        let done: (Any?) -> Void = { [weak self] data in self?.send(["reply": id, "ok": true, "data": data ?? NSNull()]) }
        let fail: (String) -> Void = { [weak self] why in self?.send(["reply": id, "ok": false, "error": why]) }
        // work that waits on the network: answered when it's done
        let later: (@escaping @MainActor () async throws -> Any?) -> Void = { work in
            Task { @MainActor in
                do { done(try await work()) } catch { fail(error.localizedDescription) }
            }
        }
        let type = m["type"] as? String ?? ""
        switch type {
        case "hello": done(nil)
        case "info": done(["version": App.version, "platform": "ios"])
        case "openServers": controller?.showApp("servers"); done(nil)
        case "videoFullscreen": controller?.videoFullscreen(m["on"] as? Bool ?? false); done(nil)
        // the app's music player, for music streamed from the page's server(s) (lock screen, screen locked)
        case "musicStream":
            let items = m["items"] as? [[String: Any]] ?? []
            let bad = items.contains { t in
                ["url", "fallback", "art"].contains { k in
                    guard let v = t[k] as? String else { return false }
                    return !v.hasPrefix("http://") && !v.hasPrefix("https://")
                }
            }
            if bad { return fail("Only server addresses can be streamed.") }
            Music.shared.stream(items, at: (m["index"] as? NSNumber)?.intValue ?? 0)
            done(nil)
        case "musicCmd":
            Music.shared.command(m["cmd"] as? String ?? "", (m["value"] as? NSNumber)?.doubleValue,
                                 (m["to"] as? NSNumber)?.intValue)
            done(nil)
        case "musicState": done(Music.shared.state())
        default:
            guard ownPage else { return fail("Not allowed here.") }
            ownPageMessage(type, m, done: done, fail: fail, later: later)
        }
    }

    /** What only the app's own pages may do. */
    private func ownPageMessage(_ type: String, _ m: [String: Any], done: @escaping (Any?) -> Void,
                                fail: @escaping (String) -> Void, later: (@escaping @MainActor () async throws -> Any?) -> Void) {
        let servers = App.servers
        switch type {
        case "current": done(controller?.lost.map { ["lost": $0] })
        case "servers":
            let check = m["check"] as? Bool ?? false
            later {
                var list: [[String: Any]] = []
                for s in servers.shown() {
                    let online = await servers.reach(s.id, fresh: check)
                    list.append(["id": s.id, "name": s.name, "addresses": s.addresses, "online": online.map { $0 as Any } ?? NSNull()])
                }
                return ["servers": list, "last": servers.last.map { $0 as Any } ?? NSNull()]
            }
        case "addServer":
            let address = m["address"] as? String ?? ""
            later { [weak self] in
                let (s, base) = try await servers.add(address)
                self?.controller?.loadServer(s, base)
                return ["id": s.id, "name": s.name]
            }
        case "removeServer":
            servers.remove(m["id"] as? String ?? "")
            done(nil)
        case "removeAddress":
            servers.removeAddress(m["id"] as? String ?? "", m["address"] as? String ?? "")
            done(nil)
        case "openServer":
            let id = m["id"] as? String ?? ""
            later { [weak self] in
                guard let s = servers.get(id) else { throw HttpError(status: 0, message: "That server isn't in the list any more.") }
                guard let base = await servers.reach(s.id, fresh: true) else {
                    throw HttpError(status: 0, message: "Can't reach \(s.name) right now.")
                }
                self?.controller?.loadServer(s, base)
                return nil
            }
        case "updateCheck": later { try await Updater.check()?.json }
        case "updateInstall":
            later { [weak self] in
                guard let r = try await Updater.check() else { throw HttpError(status: 0, message: "This is the newest version.") }
                try await self?.controller?.installUpdate(r)
                return nil
            }
        default: fail("The app doesn't know \"\(type)\".")
        }
    }
}

/** The app's own pages (web/dist-app, bundled as app/), at bams-app://app/…, with the types WebKit needs (module
 *  scripts are refused without a JavaScript type). */
final class AppPages: NSObject, WKURLSchemeHandler {
    static let scheme = "bams-app"
    static let start = "\(scheme)://app/app/index.html"

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        guard let url = task.request.url, let root = Bundle.main.resourceURL?.appendingPathComponent("app") else {
            return task.didFailWithError(URLError(.badURL))
        }
        // /app/<path> -> <bundle>/app/<path>
        var path = url.path
        if path.hasPrefix("/app/") { path.removeFirst(5) }
        if path.isEmpty || path == "/" { path = "index.html" }
        let file = root.appendingPathComponent(path).standardizedFileURL
        guard file.path.hasPrefix(root.standardizedFileURL.path + "/"), let data = try? Data(contentsOf: file) else {
            let r = HTTPURLResponse(url: url, statusCode: 404, httpVersion: "HTTP/1.1", headerFields: [:])!
            task.didReceive(r)
            task.didReceive(Data())
            return task.didFinish()
        }
        let types = ["html": "text/html", "js": "text/javascript", "css": "text/css", "png": "image/png",
                     "svg": "image/svg+xml", "woff2": "font/woff2", "json": "application/json", "ico": "image/x-icon",
                     "jpg": "image/jpeg", "webp": "image/webp"]
        let type = types[file.pathExtension.lowercased()] ?? "application/octet-stream"
        let r = HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1",
                                headerFields: ["Content-Type": type, "Content-Length": "\(data.count)"])!
        task.didReceive(r)
        task.didReceive(data)
        task.didFinish()
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {}
}
