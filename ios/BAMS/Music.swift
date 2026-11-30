import AVFoundation
import MediaPlayer
import UIKit

/**
 The app's music player (Android: Music.kt, MusicService.kt, Streams.kt): Apple's player, so music plays on with the
 screen locked and shows on the lock screen, in Control Center and on headphone/AirPods buttons. The server's page
 hands it the queue (web/src/music.tsx AppMusicProvider → bridge `musicStream`) and drives it (`musicCmd`); it tells
 the page what it's doing (`state`, the bridge's `music` event).

 - The queue is the app's own list: AVQueuePlayer forgets songs once played, and the page compares the whole queue.
   AVQueuePlayer only ever holds the current song and the next (loaded ahead, so songs follow without a gap).
 - A song in a format Apple's player can't play is converted by the server, as a whole file (`/audio?whole=1`): a
   stream without a length is refused (plan step 0). A CUE track is converted as just its stretch (`t`..`end`).
 - A song that turns out not to play goes over to the conversion (`fallback`), from where it was.
 */
final class Music {
    static let shared = Music()

    struct Track {
        let key: String
        var url: URL
        /** the server converts it (a whole file from the song's start) */
        var converted: Bool
        var fallback: URL?
        let title: String?, artist: String?, album: String?
        let art: URL?
        /** a CUE track: seconds into the file (only for the original file; a conversion is cut to the track) */
        let start: Double, end: Double?
        let duration: Double?
    }

    /** the page is told when something changed (and every second while playing) */
    var changed: (() -> Void)?

    private let player = AVQueuePlayer()
    private var list: [Track] = []
    private var index = -1
    private var shuffle = false
    /** the next indexes in shuffled order (when `shuffle` is on) */
    private var order: [Int] = []
    private var error: String?
    private var items: [ObjectIdentifier: Int] = [:]   // AVPlayerItem -> index in `list`
    private var itemStatus: [NSKeyValueObservation] = []
    private var artwork: (URL, MPMediaItemArtwork)?
    /** the cover being fetched (once, not on every tick of the 1-second timer) */
    private var artLoading: URL?
    private var timer: Timer?
    /** paused by an interruption (a call) while playing: resume when it ends, if iOS says so */
    private var wasPlaying = false

    private init() {
        player.actionAtItemEnd = .advance
        let nc = NotificationCenter.default
        nc.addObserver(forName: .AVPlayerItemDidPlayToEndTime, object: nil, queue: .main) { [weak self] n in
            self?.ended(n.object as? AVPlayerItem)
        }
        nc.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] n in
            self?.interrupted(n)
        }
        nc.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] n in
            let why = (n.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt).flatMap { AVAudioSession.RouteChangeReason(rawValue: $0) }
            if why == .oldDeviceUnavailable { self?.pause() }  // headphones out
        }
        itemStatus.append(player.observe(\.timeControlStatus) { [weak self] _, _ in
            DispatchQueue.main.async { self?.update() }
        })
        remoteCommands()
    }

    // MARK: - from the page

    /** The page's queue ([items]: {key, url, transcode, fallback, title, artist, album, art, start, end, duration}),
     *  in play order (the page shuffles), from [at]. */
    func stream(_ items: [[String: Any]], at: Int) {
        func url(_ v: Any?) -> URL? { (v as? String).flatMap(URL.init(string:)) }
        func num(_ v: Any?) -> Double? { (v as? NSNumber)?.doubleValue }
        list = items.compactMap { t in
            guard let key = t["key"] as? String, let u = url(t["url"]) else { return nil }
            let start = num(t["start"]) ?? 0, end = num(t["end"])
            let converted = t["transcode"] as? Bool ?? false
            return Track(key: key, url: converted ? Music.whole(u, start, end) : u, converted: converted,
                         fallback: url(t["fallback"]).map { Music.whole($0, start, end) },
                         title: t["title"] as? String, artist: t["artist"] as? String, album: t["album"] as? String,
                         art: url(t["art"]), start: start, end: end, duration: num(t["duration"]))
        }
        shuffle = false
        order = []
        error = nil
        try? AVAudioSession.sharedInstance().setActive(true)
        play(at: min(max(0, at), list.count - 1))
    }

    func command(_ cmd: String, _ value: Double?, _ to: Int?) {
        switch cmd {
        case "toggle": player.timeControlStatus == .paused ? resume() : pause()
        case "play": resume()
        case "pause": pause()
        case "next": next()
        case "prev": previous()
        case "seek": if let v = value { seek(v) }
        case "jump": if let v = value, list.indices.contains(Int(v)) { play(at: Int(v)) }
        case "move": if let v = value, let to = to { move(Int(v), to) }
        case "remove": if let v = value { remove(Int(v)) }
        case "volume": if let v = value { player.volume = Float(min(1, max(0, v))) }
        case "shuffle": setShuffle(!shuffle)
        case "stop": stop()
        default: break
        }
    }

    /** What the page shows (Android: Music.kt `state`). */
    func state() -> [String: Any] {
        let t = current
        var s: [String: Any] = [
            "ready": true, "playing": player.timeControlStatus != .paused, "index": index,
            "position": position, "shuffle": shuffle, "queue": list.map { $0.key }, "volume": Double(player.volume),
            "error": error.map { $0 as Any } ?? NSNull(),
        ]
        s["duration"] = (duration ?? t?.duration).map { $0 as Any } ?? NSNull()
        return s
    }

    // MARK: - playing

    private var current: Track? { list.indices.contains(index) ? list[index] : nil }

    /** Seconds into the song (a CUE track counts from its own start). */
    private var position: Double {
        guard let t = current, let item = player.currentItem else { return 0 }
        let s = item.currentTime().seconds
        return max(0, (s.isFinite ? s : 0) - (t.converted ? 0 : t.start))
    }

    private var duration: Double? {
        guard let t = current else { return nil }
        if let e = t.end, !t.converted { return e - t.start }
        let d = player.currentItem?.duration.seconds ?? .nan
        return d.isFinite && d > 0 ? d : t.duration
    }

    private func item(for i: Int) -> AVPlayerItem {
        let t = list[i]
        let item = AVPlayerItem(url: t.url)
        if !t.converted, let e = t.end { item.forwardPlaybackEndTime = CMTime(seconds: e, preferredTimescale: 1000) }
        items[ObjectIdentifier(item)] = i
        itemStatus.append(item.observe(\.status) { [weak self] it, _ in
            DispatchQueue.main.async { self?.status(it) }
        })
        return item
    }

    /** Song [i] now, and the one after it loaded ahead. */
    private func play(at i: Int, from: Double = 0) {
        guard list.indices.contains(i) else { return stop() }
        index = i
        error = nil
        player.removeAllItems()
        items = [:]
        itemStatus = Array(itemStatus.prefix(1))  // the player's own observer stays
        let item = self.item(for: i)
        player.insert(item, after: nil)
        let t = list[i]
        let at = from + (t.converted ? 0 : t.start)
        if at > 0 { item.seek(to: CMTime(seconds: at, preferredTimescale: 1000), toleranceBefore: .zero, toleranceAfter: .zero, completionHandler: nil) }
        queueNext()
        player.play()
        update()
    }

    private func nextIndex() -> Int? {
        if shuffle { return order.first }
        return index + 1 < list.count ? index + 1 : nil
    }

    /** The next song loaded behind the current one, so it starts without a gap. */
    private func queueNext() {
        while player.items().count > 1, let last = player.items().last { player.remove(last) }
        guard let n = nextIndex() else { return }
        let item = self.item(for: n)
        let t = list[n]
        if !t.converted, t.start > 0 { item.seek(to: CMTime(seconds: t.start, preferredTimescale: 1000), completionHandler: nil) }
        player.insert(item, after: player.items().last)
    }

    /** A song ended: the queue player moved on to the next by itself. */
    private func ended(_ item: AVPlayerItem?) {
        guard let item = item, let i = items[ObjectIdentifier(item)], i == index else { return }
        if let n = nextIndex() {
            if shuffle { order.removeFirst() }
            index = n
            DispatchQueue.main.async { [weak self] in
                guard let self = self else { return }
                // a song loaded ahead that got no head start (CUE): to its own start
                if let cur = self.player.currentItem, self.items[ObjectIdentifier(cur)] != n { return self.play(at: n) }
                self.queueNext()
                self.update()
            }
        } else {
            index = -1
            player.removeAllItems()
            update()
        }
    }

    private func status(_ item: AVPlayerItem) {
        guard item.status == .failed, let i = items[ObjectIdentifier(item)] else { return }
        App.log("music: \(list[i].title ?? "?") didn't play: \(item.error?.localizedDescription ?? "?")")
        // Apple's player can't play it as it is: the server's conversion, from where it was
        if let f = list[i].fallback, !list[i].converted {
            let pos = i == index ? position : 0
            list[i].url = f
            list[i].converted = true
            list[i].fallback = nil
            if i == index { play(at: i, from: pos) } else { queueNext() }
            return
        }
        if i == index { error = "This track couldn't be played." }
        update()
    }

    private func resume() {
        if player.currentItem == nil, current != nil { return play(at: index) }
        try? AVAudioSession.sharedInstance().setActive(true)
        player.play()
        update()
    }

    func pause() {
        player.pause()
        update()
    }

    private func next() {
        guard let n = nextIndex() else { return }
        if shuffle { order.removeFirst() }
        play(at: n)
    }

    private func previous() {
        if position > 3 || index <= 0 { return seek(0) }
        play(at: index - 1)
    }

    private func seek(_ seconds: Double) {
        guard let t = current else { return }
        let at = max(0, seconds) + (t.converted ? 0 : t.start)
        player.seek(to: CMTime(seconds: at, preferredTimescale: 1000), toleranceBefore: .zero, toleranceAfter: .zero) { [weak self] _ in
            self?.update()
        }
    }

    private func move(_ from: Int, _ to: Int) {
        guard list.indices.contains(from), list.indices.contains(to), from != to else { return }
        let t = list.remove(at: from)
        list.insert(t, at: to)
        if index == from { index = to }
        else if from < index && to >= index { index -= 1 }
        else if from > index && to <= index { index += 1 }
        reindex()
    }

    private func remove(_ i: Int) {
        guard list.indices.contains(i), i != index else { return }
        list.remove(at: i)
        if i < index { index -= 1 }
        order = order.filter { $0 != i }.map { $0 > i ? $0 - 1 : $0 }
        reindex()
    }

    /** The list changed around the current song: what's loaded ahead follows it. */
    private func reindex() {
        if let cur = player.currentItem { items = [ObjectIdentifier(cur): index] }
        queueNext()
        update()
    }

    private func setShuffle(_ on: Bool) {
        shuffle = on
        order = on ? list.indices.filter { $0 != index }.shuffled() : []
        queueNext()
        update()
    }

    private func stop() {
        player.removeAllItems()
        list = []
        index = -1
        order = []
        items = [:]
        error = nil
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        update()
    }

    private func interrupted(_ n: Notification) {
        guard let raw = n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
        if type == .began {
            wasPlaying = player.timeControlStatus != .paused
        } else {
            let opts = (n.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt).map { AVAudioSession.InterruptionOptions(rawValue: $0) }
            // only after a call or Siri: never because the page's own video took the sound
            if wasPlaying, opts?.contains(.shouldResume) == true, !videoPlaying { resume() }
            wasPlaying = false
        }
    }

    /** The web player is showing a video (full screen): music stays paused until someone plays it. */
    var videoPlaying = false {
        didSet { if videoPlaying { pause() } }
    }

    // MARK: - lock screen, Control Center, headphones

    private func update() {
        let playing = player.timeControlStatus != .paused
        if playing && timer == nil {
            timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
                self?.nowPlaying()
                self?.changed?()
            }
        } else if !playing {
            timer?.invalidate()
            timer = nil
        }
        nowPlaying()
        changed?()
    }

    private func nowPlaying() {
        guard let t = current else {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            return
        }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: t.title ?? "",
            MPMediaItemPropertyArtist: t.artist ?? "",
            MPMediaItemPropertyAlbumTitle: t.album ?? "",
            MPNowPlayingInfoPropertyElapsedPlaybackTime: position,
            MPNowPlayingInfoPropertyPlaybackRate: player.timeControlStatus == .playing ? 1.0 : 0.0,
        ]
        if let d = duration { info[MPMediaItemPropertyPlaybackDuration] = d }
        if let a = t.art {
            if let aw = artwork, aw.0 == a { info[MPMediaItemPropertyArtwork] = aw.1 } else if artLoading != a { loadArt(a) }
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    private func loadArt(_ url: URL) {
        artLoading = url
        URLSession.shared.dataTask(with: url) { [weak self] data, _, _ in
            guard let data = data, let image = UIImage(data: data) else { return }
            let art = MPMediaItemArtwork(boundsSize: image.size) { _ in image }
            DispatchQueue.main.async {
                self?.artwork = (url, art)
                self?.nowPlaying()
            }
        }.resume()
    }

    private func remoteCommands() {
        let c = MPRemoteCommandCenter.shared()
        c.playCommand.addTarget { [weak self] _ in self?.resume(); return .success }
        c.pauseCommand.addTarget { [weak self] _ in self?.pause(); return .success }
        c.togglePlayPauseCommand.addTarget { [weak self] _ in self?.command("toggle", nil, nil); return .success }
        c.nextTrackCommand.addTarget { [weak self] _ in self?.next(); return .success }
        c.previousTrackCommand.addTarget { [weak self] _ in self?.previous(); return .success }
        c.changePlaybackPositionCommand.addTarget { [weak self] e in
            guard let e = e as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            self?.seek(e.positionTime)
            return .success
        }
    }

    /** A conversion as Apple's player takes it: the whole file (with a length), just the track's stretch. */
    static func whole(_ url: URL, _ start: Double, _ end: Double?) -> URL {
        guard var c = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return url }
        var q = (c.queryItems ?? []).filter { !["whole", "t", "end"].contains($0.name) }
        q.append(URLQueryItem(name: "whole", value: "1"))
        if start > 0 { q.append(URLQueryItem(name: "t", value: String(format: "%.3f", start))) }
        if let e = end { q.append(URLQueryItem(name: "end", value: String(format: "%.3f", e))) }
        c.queryItems = q
        return c.url ?? url
    }
}
