import Network
import UIKit
import WebKit

/**
 BAMS on the iPad (Android: MainActivity.kt). Online it's the server's own web UI in a WKWebView, the same pages as in a
 browser. With no server in reach it shows the app's own pages (web/src/phone, bundled as app/): the server list with
 a banner that offers to go online when the server answers again.

 Each switch between a server and the app's pages gets a new web view: Android clears the history there, and a
 WKWebView can't, so swiping back would land on a stale page otherwise.
 */
final class WebController: UIViewController, WKNavigationDelegate, WKUIDelegate, UIDocumentInteractionControllerDelegate {
    private(set) var web: WKWebView!
    private let bridge = Bridge()
    private let pages = AppPages()
    private let processPool = WKProcessPool()
    private var topToSafeArea: NSLayoutConstraint?
    private var topToView: NSLayoutConstraint?
    private let network = NWPathMonitor()

    /** the server whose page is showing (nil: the app's own pages) */
    private var current: Servers.Server?
    private var currentBase: String?
    /** name of the server that stopped answering, for the page's note */
    private(set) var lost: String?
    /** the update handed to TrollStore: close when TrollStore comes to the front (Updater) */
    private var handOff: UIDocumentInteractionController?
    private var closeOnBackground = false
    /** the web player asked for full screen (videoFullscreen): no status bar */
    private var videoFull = false

    override var prefersStatusBarHidden: Bool { videoFull }
    override var preferredStatusBarStyle: UIStatusBarStyle { .lightContent }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = UIColor(red: 0x0f / 255, green: 0x12 / 255, blue: 0x16 / 255, alpha: 1)
        bridge.controller = self
        Music.shared.changed = { [weak self] in self?.bridge.event("music", Music.shared.state()) }
        let nc = NotificationCenter.default
        nc.addObserver(self, selector: #selector(background), name: UIApplication.didEnterBackgroundNotification, object: nil)
        nc.addObserver(self, selector: #selector(foreground), name: UIApplication.willEnterForegroundNotification, object: nil)
        // online again (or another network): the app's own page looks for the server
        network.pathUpdateHandler = { [weak self] path in
            guard path.status == .satisfied else { return }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                if self?.current == nil { self?.bridge.event("network") }
            }
        }
        network.start(queue: .main)
        start()
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        offerUpdate()
    }

    // MARK: - updates (Updater)

    /** At most once a day: if there's a newer version, ask. A failed check says nothing. Test builds never ask. */
    private func offerUpdate() {
        let d = UserDefaults.standard
        guard !Updater.testBuild, Date().timeIntervalSince1970 - d.double(forKey: "updateChecked") > 24 * 3600 else { return }
        d.set(Date().timeIntervalSince1970, forKey: "updateChecked")
        Task { @MainActor in
            guard let r = try? await Updater.check() else { return }
            let a = UIAlertController(title: "BAMS for iPad \(r.version)",
                                      message: "A new version of the app is ready. Music stops and BAMS closes while it installs.",
                                      preferredStyle: .alert)
            a.addAction(UIAlertAction(title: "Later", style: .cancel))
            a.addAction(UIAlertAction(title: "Update", style: .default) { [weak self] _ in
                Task { @MainActor in
                    do { try await self?.installUpdate(r) } catch { self?.say(error.localizedDescription) }
                }
            })
            self.present(a, animated: true)
        }
    }

    /** Download [r], check it, and hand it to TrollStore (Open in…). */
    func installUpdate(_ r: Updater.Release) async throws {
        let file = try await Updater.download(r)
        let doc = UIDocumentInteractionController(url: file)
        doc.uti = "com.apple.itunes.ipa"
        doc.delegate = self
        handOff = doc
        let rect = CGRect(x: view.bounds.midX, y: view.bounds.midY, width: 1, height: 1)
        if !doc.presentOpenInMenu(from: rect, in: view, animated: true) {
            handOff = nil
            throw HttpError(status: 0, message: "No app here installs it: is TrollStore installed?")
        }
    }

    func documentInteractionController(_ controller: UIDocumentInteractionController, willBeginSendingToApplication application: String?) {
        App.log("update handed to \(application ?? "?")")
        Music.shared.pause()
        closeOnBackground = true  // TrollStore replaces the app but leaves it running: close, to be opened again
    }

    private func say(_ text: String) {
        let a = UIAlertController(title: nil, message: text, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: "OK", style: .default))
        present(a, animated: true)
    }

    // MARK: - what's showing

    private func start() {
        if App.servers.shown().isEmpty { return showApp("servers") }
        showApp("start")  // "Looking for your server…" while the app tries its addresses
        Task { @MainActor in
            var found = await App.servers.findAny()
            if found == nil {
                // the first request to a home server can fail while iPadOS asks about the local network
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                found = await App.servers.findAny()
            }
            if let f = found { return loadServer(f.0, f.1) }
            let servers = App.servers
            lost = servers.last.flatMap { servers.get($0)?.name } ?? servers.shown().first?.name
            showApp("offline")
        }
    }

    /** Show server [s]'s web UI from [base]. */
    func loadServer(_ s: Servers.Server, _ base: String) {
        let origin = Servers.origin(base)
        current = s
        currentBase = origin
        lost = nil
        App.servers.opened(s.id, origin)
        shareCookies(s, origin) { [weak self] in
            guard let self = self, self.currentBase == origin, let url = URL(string: origin + "/") else { return }
            self.newWebView().load(URLRequest(url: url))
            App.log("showing \(s.name) at \(origin)")
        }
    }

    /** The app's own pages: "start", "servers", "offline". */
    func showApp(_ page: String) {
        current = nil
        currentBase = nil
        newWebView().load(URLRequest(url: URL(string: "\(AppPages.start)#/\(page)")!))
    }

    private func serverLost() {
        lost = current?.name
        if let c = current { App.servers.forget(c.id) }
        showApp("offline")
    }

    private func newWebView() -> WKWebView {
        let config = WKWebViewConfiguration()
        config.processPool = processPool
        config.websiteDataStore = .default()
        config.allowsInlineMediaPlayback = true
        config.mediaTypesRequiringUserActionForPlayback = []
        config.allowsPictureInPictureMediaPlayback = true
        if #available(iOS 15.4, *) { config.preferences.isElementFullscreenEnabled = true }  // older servers' button
        config.applicationNameForUserAgent = App.userAgent
        config.setURLSchemeHandler(pages, forURLScheme: AppPages.scheme)
        for s in Bridge.scripts() { config.userContentController.addUserScript(s) }
        config.userContentController.add(bridge, name: Bridge.name)
        config.userContentController.add(bridge, name: "console")

        if let old = web {
            old.configuration.userContentController.removeAllScriptMessageHandlers()
            old.stopLoading()
            old.removeFromSuperview()
        }
        videoFullscreen(false)
        let w = WKWebView(frame: .zero, configuration: config)
        w.navigationDelegate = self
        w.uiDelegate = self
        w.allowsBackForwardNavigationGestures = true
        w.isOpaque = false
        w.backgroundColor = view.backgroundColor
        w.scrollView.backgroundColor = view.backgroundColor
        w.scrollView.contentInsetAdjustmentBehavior = .never
        w.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(w)
        topToSafeArea = w.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor)
        topToView = w.topAnchor.constraint(equalTo: view.topAnchor)
        NSLayoutConstraint.activate([
            topToSafeArea!,
            w.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            w.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            w.trailingAnchor.constraint(equalTo: view.trailingAnchor),
        ])
        web = w
        return w
    }

    /** A server's sign-in is a cookie per address: signed in at home, it's signed in away too. Copied as Android does
     *  (name and value, with its expiry), without `Secure`: the server sets that on https sign-ins, and the cookie
     *  would then never reach the plain-http home address. */
    private func shareCookies(_ s: Servers.Server, _ base: String, then: @escaping () -> Void) {
        guard let host = URL(string: base)?.host else { return then() }
        let store = WKWebsiteDataStore.default().httpCookieStore
        store.getAllCookies { cookies in
            let hostOf = { (c: HTTPCookie) in c.domain.hasPrefix(".") ? String(c.domain.dropFirst()) : c.domain }
            if cookies.contains(where: { hostOf($0) == host }) { return then() }
            let others = Set(s.addresses.compactMap { URL(string: $0)?.host }).subtracting([host])
            let have = cookies.filter { others.contains(hostOf($0)) }
            guard !have.isEmpty else { return then() }
            let group = DispatchGroup()
            for c in have {
                var p: [HTTPCookiePropertyKey: Any] = [.name: c.name, .value: c.value, .domain: host, .path: "/",
                                                       HTTPCookiePropertyKey("HttpOnly"): "TRUE"]
                if let e = c.expiresDate { p[.expires] = e }
                guard let copy = HTTPCookie(properties: p) else { continue }
                group.enter()
                store.setCookie(copy) { group.leave() }
            }
            group.notify(queue: .main, execute: then)
        }
    }

    /** Full screen for the web player's video (bridge "videoFullscreen"; the page turns it off when the player goes). */
    func videoFullscreen(_ on: Bool) {
        guard on != videoFull else { return }
        videoFull = on
        Music.shared.videoPlaying = on  // the page's video stops the music (Android: audio focus)
        topToSafeArea?.isActive = !on
        topToView?.isActive = on
        setNeedsStatusBarAppearanceUpdate()
        view.layoutIfNeeded()
    }

    // Home or another app: the web player's video pauses (music in the page may play on)
    @objc private func background() {
        if closeOnBackground { exit(0) }
        web?.evaluateJavaScript("document.querySelectorAll('video').forEach(function(v){v.pause()})", completionHandler: nil)
    }

    @objc private func foreground() {
        if current == nil { bridge.event("network") }  // the app's own page looks for the server again
    }

    // MARK: - WKNavigationDelegate, WKUIDelegate

    /** Pages of the app itself and of its servers stay here; IMDb, TMDB, Wikipedia… open in the browser. */
    private func belongsHere(_ url: URL) -> Bool {
        if url.scheme == AppPages.scheme || url.scheme == "about" || url.scheme == "blob" || url.scheme == "data" { return true }
        let origin = Servers.origin(url.absoluteString)
        return origin == currentBase || App.servers.forOrigin(origin) != nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { return decisionHandler(.allow) }
        if belongsHere(url) || navigationAction.targetFrame?.isMainFrame == false { return decisionHandler(.allow) }
        UIApplication.shared.open(url)
        decisionHandler(.cancel)
    }

    // target="_blank": the server's own pages (help pages) here, the rest in the browser
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            if belongsHere(url) { webView.load(navigationAction.request) } else { UIApplication.shared.open(url) }
        }
        return nil
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        videoFullscreen(false)  // a new page: whatever asked for full screen is gone
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        failed(webView, error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        failed(webView, error)
    }

    /** The server's page itself didn't load (gone out of reach): the app's own pages instead. Cancelled loads (a link
     *  clicked during a load, a download refused by policy) aren't that. */
    private func failed(_ webView: WKWebView, _ error: Error) {
        let e = error as NSError
        if e.domain == NSURLErrorDomain && e.code == NSURLErrorCancelled { return }
        if e.domain == "WebKitErrorDomain" && (e.code == 102 || e.code == 204) { return }  // policy change, plug-in handled
        App.log("page didn't load: \(e.domain) \(e.code) \(e.localizedDescription)")
        if webView === web && current != nil { serverLost() }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        App.log("the page's process died, starting over")
        if current != nil { webView.reload() } else { start() }
    }
}
