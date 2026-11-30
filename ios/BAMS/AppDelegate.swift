import AVFoundation
import UIKit

/** The app's long-lived parts (Android: App.kt). */
enum App {
    static let servers = Servers()

    static var version: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?"
    }

    /** What the app can do, for the page (`window.bamsApp.features`, web/src/android.ts): the web player's video
     *  full screen through the app, and music in the app's own player (Music.swift). */
    static let features = ["fullscreen", "music"]

    static var userAgent: String { "BAMS-iOS/\(version)" }

    /** To the iPad's log (read over USB with pymobiledevice3's syslog), prefixed so it's easy to find. */
    static func log(_ s: String) {
        NSLog("BAMS %@", s)
    }
}

@main
class AppDelegate: UIResponder, UIApplicationDelegate {
    var window: UIWindow?

    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .default)
        let w = UIWindow(frame: UIScreen.main.bounds)
        w.rootViewController = WebController()
        w.makeKeyAndVisible()
        window = w
        App.log("started \(App.version), iPadOS \(UIDevice.current.systemVersion)")
        return true
    }
}
