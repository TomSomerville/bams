package media.bams.phone

import android.annotation.SuppressLint
import android.content.Context
import android.content.SharedPreferences
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.ClipDrawable
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.LayerDrawable
import android.graphics.drawable.RippleDrawable
import android.os.Build
import android.text.TextUtils
import android.text.format.DateFormat
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.TextView
import androidx.annotation.OptIn
import androidx.core.graphics.PathParser
import androidx.media3.common.C
import androidx.media3.common.MimeTypes
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import java.util.Date
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * The video player's controls (PlayerActivity), looking and working like the web player's (web/src/pages/Player.tsx,
 * styles.css `.player-*`): title and picture format, timeline with the time left and when it will be done, skip
 * 10/30 s, next, mute, sleep mode, subtitles, sound and speed. No Quality menu: the phone plays the original file.
 */
@OptIn(UnstableApi::class)
@SuppressLint("ViewConstructor", "SetTextI18n")
class PlayerControls(context: Context, private val player: ExoPlayer, private val host: Host) : FrameLayout(context) {
    /** What the controls need from the activity, which knows the queue. */
    interface Host {
        fun back()
        fun next(watched: Boolean)
        fun previous()
        fun hasNext(): Boolean
        fun hasPrevious(): Boolean
        fun toggleSleep()
        fun sleep(): Int?
        /** The controls came or went; [height]: how much of the bottom they cover (subtitles move above it). */
        fun covers(height: Int)
    }

    private val prefs: SharedPreferences = context.getSharedPreferences("player", Context.MODE_PRIVATE)

    private val topBar = row().apply {
        background = GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM, intArrayOf(0xCC000000.toInt(), 0))
    }
    private val bottomBar = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        background = GradientDrawable(GradientDrawable.Orientation.BOTTOM_TOP, intArrayOf(0xD9000000.toInt(), 0))
    }
    private val title = text(19f, bold = true).apply { maxLines = 1; ellipsize = TextUtils.TruncateAt.END }
    private val sub = text(13f, MUTED).apply { maxLines = 1; ellipsize = TextUtils.TruncateAt.END }
    private val note = text(13f)
    private val noteAction = text(13f, CYAN, bold = true)
    private val noteBox = row().apply { visibility = View.GONE }
    private val chip = text(12f, MUTED, bold = true)
    private val elapsed = text(14f, bold = true)
    private val remaining = text(14f, bold = true)
    private val seek = SeekBar(context)
    private val play = icon("pause", "Pause", 28) { toggle() }
    private val previous = icon("skipBack", "Previous", 22) { host.previous() }
    private val next = icon("skipForward", "Next", 22) { host.next(false) }
    private val mute = icon("volume", "Mute", 24) { setMuted(player.volume > 0f) }
    private val sleep = icon("sleep", "Sleep mode", 24) { host.toggleSleep() }
    private val sleepCount = text(12f, CYAN, bold = true)
    private val sleepBox = row()
    private val subs = pill("subtitles", "Subtitles") { openMenu(it, ::subtitleMenu) }
    private val sound = pill("volume", "Sound") { openMenu(it, ::soundMenu) }
    private val speed = pill(null, "Speed") { openMenu(it, ::speedMenu) }
    private val speedText = text(13f, bold = true)
    private val center = ImageView(context)
    private val upNext = row()
    private val upNextText = text(14f)
    private val message = LinearLayout(context)
    private val messageText = text(17f)
    private val messageNext = button("Next episode", true) { host.next(true) }
    private val menu = ScrollView(context)
    private val menuList = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }

    private var shown = true
    private var scrubbing = false
    private var upNextHidden = false
    private var openPill: View? = null
    private val hide = Runnable { if (player.isPlaying && !scrubbing && !menuOpen) show(false) }
    private val hideNote = Runnable { noteBox.visibility = View.GONE }
    private val tick = object : Runnable {
        override fun run() {
            time()
            postDelayed(this, 500)
        }
    }

    val menuOpen get() = menu.visibility == View.VISIBLE

    init {
        setOnClickListener {
            when {
                menuOpen -> closeMenu()
                else -> show(!shown)
            }
        }

        center.apply {
            setImageDrawable(Icon("play", dp(40)))
            contentDescription = "Play"
            scaleType = ImageView.ScaleType.CENTER
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(0x80000000.toInt()); setStroke(dp(2), Color.WHITE) }
            setOnClickListener { toggle() }
            visibility = View.GONE
        }
        addView(center, LayoutParams(dp(76), dp(76), Gravity.CENTER))

        message.apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(0xBF000000.toInt())
            isClickable = true
            visibility = View.GONE
            addView(messageText.apply { gravity = Gravity.CENTER; setPadding(dp(40), 0, dp(40), dp(16)) })
            addView(row().apply {
                gravity = Gravity.CENTER
                addView(messageNext, margin(right = 10))
                addView(button("Back", false) { host.back() })
            })
        }
        addView(message, LayoutParams(MATCH_PARENT, MATCH_PARENT))

        // the top bar
        noteAction.setPadding(dp(10), dp(8), dp(4), dp(8))
        noteBox.apply {
            background = round(0xB3000000.toInt(), 18f)
            setPadding(dp(14), 0, dp(14), 0)
            minimumHeight = dp(34)
            addView(note)
            addView(noteAction)
        }
        chip.apply {
            background = round(0x80000000.toInt(), 18f, 0x1FFFFFFF)
            setPadding(dp(12), dp(6), dp(12), dp(6))
            visibility = View.GONE
        }
        topBar.addView(icon("back", "Back", 28) { host.back() }, margin(right = 6))
        topBar.addView(LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            addView(title)
            addView(sub)
        }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
        topBar.addView(noteBox, margin(left = 12))
        topBar.addView(chip, margin(left = 12))
        addView(topBar, LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.TOP))

        // the bottom bar
        bottomBar.addView(row().apply {
            addView(elapsed)
            addView(View(context), LinearLayout.LayoutParams(0, 1, 1f))
            addView(remaining)
        })
        seek.apply {
            contentDescription = "Seek"
            max = 1000
            progressDrawable = timeline()
            thumb = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(Color.WHITE); setSize(dp(15), dp(15)) }
            splitTrack = false
            setPadding(dp(8), dp(10), dp(8), dp(10))
            thumbOffset = dp(7)
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(bar: SeekBar, value: Int, user: Boolean) {
                    if (user) { times(value.toLong()); if (!scrubbing) seekTo(value.toLong()) }
                }
                override fun onStartTrackingTouch(bar: SeekBar) { scrubbing = true }
                override fun onStopTrackingTouch(bar: SeekBar) {
                    scrubbing = false
                    seekTo(bar.progress.toLong())
                }
            })
        }
        bottomBar.addView(seek, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        sleepBox.apply {
            background = ripple(round(0, 20f))
            contentDescription = "Sleep mode"
            setOnClickListener { host.toggleSleep(); wake() }
            sleep.isClickable = false
            sleep.background = null
            sleep.importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
            sleepCount.setPadding(0, 0, dp(10), 0)
            sleepCount.visibility = View.GONE
            addView(sleep)
            addView(sleepCount)
        }
        speed.addView(speedText)
        bottomBar.addView(row().apply {
            addView(play)
            addView(previous)
            addView(skip(-SKIP_BACK))
            addView(skip(SKIP_FORWARD))
            addView(next)
            addView(mute)
            addView(sleepBox)
            addView(View(context), LinearLayout.LayoutParams(0, 1, 1f))
            addView(subs, margin(left = 10))
            addView(sound, margin(left = 10))
            addView(speed, margin(left = 10))
        })
        addView(bottomBar, LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.BOTTOM))

        // the next episode, during the credits
        upNext.apply {
            background = round(0xE60C0C14.toInt(), 12f, BORDER)
            setPadding(dp(16), dp(10), dp(10), dp(10))
            visibility = View.GONE
            addView(upNextText, margin(right = 14))
            addView(button("Play now", true) { host.next(true) }, margin(right = 8))
            addView(button("Hide", false) { upNextHidden = true; upNext.visibility = View.GONE })
        }
        addView(upNext, LayoutParams(WRAP_CONTENT, WRAP_CONTENT, Gravity.BOTTOM or Gravity.END))

        menu.apply {
            background = round(0xF50C0C14.toInt(), 12f, BORDER)
            setPadding(dp(6), dp(6), dp(6), dp(6))
            isClickable = true
            visibility = View.GONE
            addView(menuList)
        }
        addView(menu, LayoutParams(dp(270), WRAP_CONTENT, Gravity.BOTTOM or Gravity.END))

        pad(0, 0)
        setOnApplyWindowInsetsListener { _, insets ->
            // a camera hole or notch at the side; the bars' backgrounds still reach the edge
            if (Build.VERSION.SDK_INT >= 28) insets.displayCutout.let { pad(it?.safeInsetLeft ?: 0, it?.safeInsetRight ?: 0) }
            insets
        }
        prefs.getString(SUB_LANG, null)?.let { lang ->
            player.trackSelectionParameters = player.trackSelectionParameters.buildUpon()
                .setTrackTypeDisabled(C.TRACK_TYPE_TEXT, lang == OFF)
                .apply { if (lang != OFF) setPreferredTextLanguage(lang) }.build()
        }
        prefs.getString(AUDIO_LANG, null)?.let { lang ->
            player.trackSelectionParameters = player.trackSelectionParameters.buildUpon().setPreferredAudioLanguage(lang).build()
        }
        player.addListener(object : Player.Listener {
            override fun onEvents(p: Player, events: Player.Events) = refresh()
        })
        refresh()
        post(tick)
    }

    private fun pad(l: Int, r: Int) {
        topBar.setPadding(l + dp(14), dp(12), r + dp(20), dp(26))
        bottomBar.setPadding(l + dp(20), dp(30), r + dp(20), dp(10))
        (upNext.layoutParams as LayoutParams).setMargins(0, 0, r + dp(20), dp(112))
        (menu.layoutParams as LayoutParams).setMargins(0, dp(12), r + dp(20), dp(66))
        requestLayout()
    }

    override fun onDetachedFromWindow() {
        removeCallbacks(tick); removeCallbacks(hide); removeCallbacks(hideNote)
        super.onDetachedFromWindow()
    }

    // ---- what the activity tells the controls ----

    /** Another video of the queue. */
    fun video(name: String, second: String?) {
        title.text = name
        sub.text = second.orEmpty()
        sub.visibility = if (second.isNullOrEmpty()) View.GONE else View.VISIBLE
        upNextHidden = false
        noteBox.visibility = View.GONE
        messageBox(null)
        closeMenu()
        refresh()
        wake()
    }

    /** A short note at the top, with something to press if [action]. */
    fun note(text: String, action: String? = null, press: () -> Unit = {}) {
        note.text = text
        noteAction.text = action.orEmpty()
        noteAction.visibility = if (action == null) View.GONE else View.VISIBLE
        noteAction.setOnClickListener { noteBox.visibility = View.GONE; press() }
        noteBox.visibility = View.VISIBLE
        removeCallbacks(hideNote)
        postDelayed(hideNote, if (action == null) 6000 else 8000)
        wake()
    }

    /** A message over the picture (sleep mode stopped, can't play); null takes it away. */
    fun messageBox(text: String?) {
        message.visibility = if (text == null) View.GONE else View.VISIBLE
        messageText.text = text.orEmpty()
        messageNext.visibility = if (host.hasNext()) View.VISIBLE else View.GONE
        refresh()
    }

    /** Show the controls for a while. */
    fun wake() = show(true)

    fun closeMenu() {
        menu.visibility = View.GONE
        openPill = null
        wake()
    }

    /** Keyboards, headphones and remotes. */
    fun key(code: Int): Boolean {
        when (code) {
            KeyEvent.KEYCODE_SPACE, KeyEvent.KEYCODE_K, KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_HEADSETHOOK -> toggle()
            KeyEvent.KEYCODE_MEDIA_PLAY -> if (!player.isPlaying) toggle()
            KeyEvent.KEYCODE_MEDIA_PAUSE, KeyEvent.KEYCODE_MEDIA_STOP -> player.pause()
            KeyEvent.KEYCODE_MEDIA_NEXT -> if (host.hasNext()) host.next(false)
            KeyEvent.KEYCODE_MEDIA_PREVIOUS -> if (host.hasPrevious()) host.previous()
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> skipBy(SKIP_FORWARD)
            KeyEvent.KEYCODE_MEDIA_REWIND -> skipBy(-SKIP_BACK)
            KeyEvent.KEYCODE_M -> setMuted(player.volume > 0f)
            else -> return false
        }
        wake()
        return true
    }

    // ---- showing what the player does ----

    private fun show(on: Boolean) {
        shown = on
        host.covers(if (on) dp(84) else 0)
        for (v in listOf(topBar, bottomBar)) {
            v.animate().cancel()
            if (on) v.visibility = View.VISIBLE
            v.animate().alpha(if (on) 1f else 0f).setDuration(200).withEndAction { if (!shown) v.visibility = View.INVISIBLE }
        }
        removeCallbacks(hide)
        if (on) postDelayed(hide, 3500)
    }

    fun refresh() {
        val playing = player.playWhenReady && player.playbackState != Player.STATE_ENDED
        val over = message.visibility == View.VISIBLE
        play.setImageDrawable(Icon(if (playing) "pause" else "play", dp(28)))
        play.contentDescription = if (playing) "Pause" else "Play"
        center.visibility = if (playing || over) View.GONE else View.VISIBLE
        if (!playing && !shown) show(true)
        if (player.isPlaying && shown) { removeCallbacks(hide); postDelayed(hide, 3500) }
        next.visibility = if (host.hasNext()) View.VISIBLE else View.GONE
        previous.visibility = if (host.hasPrevious()) View.VISIBLE else View.GONE
        mute.alpha = if (player.volume > 0f) 1f else 0.45f
        mute.contentDescription = if (player.volume > 0f) "Mute" else "Unmute"
        val n = host.sleep()
        sleep.setImageDrawable(Icon("sleep", dp(24), if (n == null) Color.WHITE else CYAN))
        sleepBox.background = ripple(round(if (n == null) 0 else 0x2900C8FF, 20f))
        sleepBox.contentDescription = when (n) {
            null -> "Sleep mode"
            0 -> "Sleep mode on: stops after this one"
            else -> "Sleep mode on: stops after this one and $n more"
        }
        sleepCount.text = "+$n"
        sleepCount.visibility = if (n == null || n == 0) View.GONE else View.VISIBLE
        subs.visibility = if (tracks(C.TRACK_TYPE_TEXT).isEmpty()) View.GONE else View.VISIBLE
        sound.visibility = if (tracks(C.TRACK_TYPE_AUDIO).size < 2) View.GONE else View.VISIBLE
        speedText.text = "${number(player.playbackParameters.speed)}x"
        val f = player.videoFormat
        chip.text = listOfNotNull(codec(f?.sampleMimeType), f?.let { resolution(it.width, it.height) }).joinToString(" · ")
        chip.visibility = if (chip.text.isEmpty()) View.GONE else View.VISIBLE
        time()
    }

    private fun length() = player.duration.let { if (it == C.TIME_UNSET || it < 0) 0L else it }

    private fun time() {
        val total = length()
        val at = player.currentPosition
        if (!scrubbing) {
            seek.max = total.coerceIn(1, Int.MAX_VALUE.toLong()).toInt()
            seek.keyProgressIncrement = 10_000
            seek.progress = if (total > 0) at.toInt() else 0  // the length isn't known yet
            times(at)
        }
        val rest = total - at
        val credits = host.hasNext() && host.sleep() != 0 && total > 4 * CREDITS && rest in 1..CREDITS
            && !upNextHidden && message.visibility != View.VISIBLE
        upNext.visibility = if (credits) View.VISIBLE else View.GONE
        if (credits) upNextText.text = "Next in ${(rest / 1000 / player.playbackParameters.speed).roundToInt()}…"
    }

    private fun times(at: Long) {
        val total = length()
        elapsed.text = clock(at)
        if (total == 0L) { remaining.text = ""; return }
        val rest = (total - at).coerceAtLeast(0)
        val done = Date(System.currentTimeMillis() + (rest / player.playbackParameters.speed).toLong())
        remaining.text = "-${clock(rest)} (${DateFormat.getTimeFormat(context).format(done)})"
    }

    // ---- what the buttons do ----

    private fun toggle() {
        if (player.isPlaying || (player.playWhenReady && player.playbackState == Player.STATE_BUFFERING)) player.pause()
        else {
            if (player.playbackState == Player.STATE_IDLE) player.prepare()
            if (player.playbackState == Player.STATE_ENDED) player.seekTo(0)
            player.play()
        }
    }

    private fun seekTo(at: Long) {
        player.seekTo(at.coerceIn(0, length().coerceAtLeast(0)))
        wake()
    }

    private fun skipBy(seconds: Int) = seekTo(player.currentPosition + seconds * 1000L)

    private fun setMuted(on: Boolean) {
        player.volume = if (on) 0f else 1f
        refresh()
    }

    private class Track(val group: androidx.media3.common.Tracks.Group, val index: Int) {
        val format get() = group.getTrackFormat(index)
        val on get() = group.isTrackSelected(index)
        val playable get() = group.isTrackSupported(index)
    }

    private fun tracks(type: Int) = player.currentTracks.groups.filter { it.type == type }
        .flatMap { g -> (0 until g.length).map { Track(g, it) } }

    private fun pick(type: Int, t: Track?) {
        player.trackSelectionParameters = player.trackSelectionParameters.buildUpon()
            .clearOverridesOfType(type)
            .setTrackTypeDisabled(type, t == null)
            .apply {
                if (t != null) setOverrideForType(TrackSelectionOverride(t.group.mediaTrackGroup, t.index))
                // the next episode goes on in the same language
                if (type == C.TRACK_TYPE_TEXT) setPreferredTextLanguage(t?.format?.language)
                else setPreferredAudioLanguage(t?.format?.language)
            }.build()
        val key = if (type == C.TRACK_TYPE_TEXT) SUB_LANG else AUDIO_LANG
        prefs.edit().putString(key, if (t == null) OFF else t.format.language).apply()
        closeMenu()
    }

    // ---- menus ----

    private fun openMenu(from: View, fill: () -> Unit) {
        if (openPill === from) return closeMenu()
        openPill = from
        menuList.removeAllViews()
        heading(from.contentDescription.toString())
        fill()
        menu.scrollTo(0, 0)
        menu.visibility = View.VISIBLE
        wake()
    }

    private fun subtitleMenu() {
        val all = tracks(C.TRACK_TYPE_TEXT)
        choice("Off", all.none { it.on }) { pick(C.TRACK_TYPE_TEXT, null) }
        all.forEachIndexed { i, t -> choice(name(t, "Subtitles ${i + 1}"), t.on, if (t.playable) null else "can't show") { pick(C.TRACK_TYPE_TEXT, t) } }
    }

    private fun soundMenu() = tracks(C.TRACK_TYPE_AUDIO).forEachIndexed { i, t ->
        val channels = when (t.format.channelCount) { 1 -> "mono"; 2 -> "stereo"; 6 -> "5.1"; 8 -> "7.1"; else -> null }
        val label = listOfNotNull(name(t, "Track ${i + 1}"), codec(t.format.sampleMimeType), channels).joinToString(" · ")
        choice(label, t.on, if (t.playable) null else "can't play") { pick(C.TRACK_TYPE_AUDIO, t) }
    }

    private fun speedMenu() {
        val now = player.playbackParameters.speed
        val ends = text(13f, MUTED).apply { text = "${number(now)}x"; gravity = Gravity.CENTER }
        menuList.addView(SeekBar(context).apply {
            contentDescription = "Playback speed"
            max = ((SPEED_MAX - SPEED_MIN) / 0.05f).roundToInt()
            progress = ((now - SPEED_MIN) / 0.05f).roundToInt()
            progressTintList = ColorStateList.valueOf(CYAN)
            thumbTintList = ColorStateList.valueOf(Color.WHITE)
            setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                override fun onProgressChanged(bar: SeekBar, value: Int, user: Boolean) {
                    if (!user) return
                    val r = ((SPEED_MIN + value * 0.05f) * 100).roundToInt() / 100f
                    player.setPlaybackSpeed(r)
                    ends.text = "${number(r)}x"
                }
                override fun onStartTrackingTouch(bar: SeekBar) {}
                override fun onStopTrackingTouch(bar: SeekBar) {}
            })
        }, LinearLayout.LayoutParams(MATCH_PARENT, dp(36)))
        menuList.addView(ends)
        for (r in listOf(0.5f, 1f, 1.25f, 1.5f, 2f))
            choice(if (r == 1f) "Normal" else "${number(r)}x", abs(now - r) < 0.01f) { player.setPlaybackSpeed(r); closeMenu() }
    }

    private fun heading(t: String) = menuList.addView(text(12f, MUTED, bold = true).apply {
        text = t
        setPadding(dp(12), dp(6), dp(12), dp(6))
    })

    /** [no]: why it can't be picked. */
    private fun choice(label: String, on: Boolean, no: String? = null, press: () -> Unit) = menuList.addView(text(14f, if (on) CYAN else Color.WHITE, bold = true).apply {
        text = if (no == null) label else "$label ($no)"
        isSelected = on
        minimumHeight = dp(42)
        gravity = Gravity.CENTER_VERTICAL
        setPadding(dp(12), dp(6), dp(12), dp(6))
        background = ripple(round(0, 8f))
        if (no == null) setOnClickListener { press() } else alpha = 0.45f
    }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))

    private fun name(t: Track, otherwise: String): String {
        val language = t.format.language?.takeIf { it != "und" }?.let { Locale.forLanguageTag(it).displayLanguage }?.ifEmpty { null }
        val label = t.format.label?.takeIf { it.isNotBlank() && it != "Subtitles" }
        return listOfNotNull(language, label?.takeIf { !it.equals(language, true) && !it.equals(t.format.language, true) })
            .joinToString(" · ").ifEmpty { otherwise }
    }

    // ---- building blocks ----

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun row() = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }

    private fun margin(left: Int = 0, right: Int = 0) = LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { setMargins(dp(left), 0, dp(right), 0) }

    private fun text(sp: Float, color: Int = Color.WHITE, bold: Boolean = false) = TextView(context).apply {
        setTextColor(color)
        textSize = sp
        if (bold) typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        fontFeatureSettings = "tnum"
    }

    private fun round(color: Int, radius: Float, border: Int = 0) = GradientDrawable().apply {
        setColor(color)
        cornerRadius = dp(radius.toInt()).toFloat()
        if (border != 0) setStroke(dp(1), border)
    }

    private fun ripple(of: GradientDrawable) = RippleDrawable(ColorStateList.valueOf(0x40FFFFFF), of, round(Color.WHITE, 20f))

    private fun icon(name: String, label: String, size: Int, press: () -> Unit) = ImageView(context).apply {
        setImageDrawable(Icon(name, dp(size)))
        contentDescription = label
        scaleType = ImageView.ScaleType.CENTER
        background = ripple(round(0, 24f))
        minimumWidth = dp(46)
        minimumHeight = dp(46)
        setOnClickListener { press(); wake() }
    }

    private fun skip(seconds: Int) = row().apply {
        val number = text(12f, bold = true).apply { text = abs(seconds).toString() }
        val arrow = ImageView(context).apply { setImageDrawable(Icon(if (seconds < 0) "chevronLeft" else "chevronRight", dp(24))) }
        if (seconds < 0) { addView(arrow); addView(number) } else { addView(number); addView(arrow) }
        contentDescription = if (seconds < 0) "Back ${-seconds} seconds" else "Forward $seconds seconds"
        background = ripple(round(0, 20f))
        gravity = Gravity.CENTER
        minimumWidth = dp(54)
        minimumHeight = dp(46)
        setOnClickListener { skipBy(seconds) }
    }

    private fun pill(icon: String?, label: String, press: (View) -> Unit) = row().apply {
        if (icon != null) addView(ImageView(context).apply { setImageDrawable(Icon(icon, dp(20))) })
        contentDescription = label
        background = ripple(round(0x1AFFFFFF, 18f, 0x40FFFFFF))
        gravity = Gravity.CENTER
        minimumWidth = dp(48)
        minimumHeight = dp(36)
        setPadding(dp(12), 0, dp(12), 0)
        setOnClickListener { press(this) }
    }

    private fun button(label: String, primary: Boolean, press: () -> Unit) = text(14f, if (primary) BG else Color.WHITE, bold = true).apply {
        text = label
        gravity = Gravity.CENTER
        minHeight = dp(40)
        setPadding(dp(16), 0, dp(16), 0)
        background = ripple(if (primary) round(TEXT, 20f) else round(0, 20f, 0x59FFFFFF))
        setOnClickListener { press() }
    }

    private fun timeline(): Drawable {
        val done = GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT, intArrayOf(CYAN, VIOLET, ORANGE)).apply { cornerRadius = dp(3).toFloat() }
        return LayerDrawable(arrayOf(round(0x40FFFFFF, 3f), ClipDrawable(done, Gravity.START, ClipDrawable.HORIZONTAL))).apply {
            setId(0, android.R.id.background)
            setId(1, android.R.id.progress)
            for (i in 0..1) { setLayerHeight(i, dp(5)); setLayerGravity(i, Gravity.CENTER_VERTICAL or Gravity.FILL_HORIZONTAL) }
        }
    }

    /** The web UI's line icons (web/src/components/Icon.tsx: the same 24 x 24 paths). */
    private class Icon(private val name: String, private val size: Int, color: Int = Color.WHITE) : Drawable() {
        private val solid = name == "play"
        private val lines: Path = PathParser.createPathFromPathData(PATHS.getValue(name))
        private val filled: Path? = FILLS[name]?.let { PathParser.createPathFromPathData(it) }
        private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            this.color = color
            style = if (solid) Paint.Style.FILL else Paint.Style.STROKE
            strokeWidth = 2f
            strokeCap = Paint.Cap.ROUND
            strokeJoin = Paint.Join.ROUND
        }
        private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = color }

        override fun getIntrinsicWidth() = size
        override fun getIntrinsicHeight() = size
        override fun draw(canvas: Canvas) {
            val to = RectF(bounds)
            canvas.save()
            canvas.translate(to.left, to.top)
            canvas.scale(to.width() / 24f, to.height() / 24f)
            canvas.drawPath(lines, stroke)
            filled?.let { canvas.drawPath(it, fill) }
            canvas.restore()
        }
        override fun setAlpha(alpha: Int) { stroke.alpha = alpha; fill.alpha = alpha }
        override fun setColorFilter(filter: ColorFilter?) { stroke.colorFilter = filter; fill.colorFilter = filter }
        @Deprecated("Deprecated in Java")
        override fun getOpacity() = PixelFormat.TRANSLUCENT
    }

    companion object {
        // the web player's numbers (Player.tsx)
        const val SKIP_BACK = 10
        const val SKIP_FORWARD = 30
        private const val CREDITS = 30_000L
        private const val SPEED_MIN = 0.1f
        private const val SPEED_MAX = 3f

        // what was picked last, for the next video ("" = no subtitles)
        private const val SUB_LANG = "subLang"
        private const val AUDIO_LANG = "audioLang"
        private const val OFF = ""

        // styles.css :root
        private const val BG = 0xFF0F1216.toInt()
        private const val TEXT = 0xFFECEEF3.toInt()
        private const val MUTED = 0xFF98A0AD.toInt()
        private const val BORDER = 0xFF272D38.toInt()
        private const val CYAN = 0xFF5EC8EF.toInt()
        private const val VIOLET = 0xFF844CBD.toInt()
        private const val ORANGE = 0xFFF78737.toInt()

        private val PATHS = mapOf(
            "back" to "M15 18l-6-6 6-6",
            "chevronLeft" to "M15 18l-6-6 6-6",
            "chevronRight" to "M9 18l6-6-6-6",
            "play" to "M7 4l13 8-13 8z",
            "pause" to "M7 4h4v16H7zM14 4h4v16h-4z",
            "skipBack" to "M19 20L9 12l10-8zM5 19V5",
            "skipForward" to "M5 4l10 8-10 8zM19 5v14",
            "volume" to "M11 5L6 9H3v6h3l5 4zM15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13",
            "subtitles" to "M3 5h18v14H3zM7 13h4M13 13h4M7 16h10",
            "sleep" to "M3 9v11M3 17h18v3M9 17v-4h9a3 3 0 0 1 3 3v1M6 15.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z",
        )
        private val FILLS = mapOf(
            "sleep" to "M14 1l1.1 2.4 2.4 1.1-2.4 1.1L14 8l-1.1-2.4-2.4-1.1 2.4-1.1zM20 5.5l.7 1.3 1.3.7-1.3.7-.7 1.3-.7-1.3-1.3-.7 1.3-.7z",
        )

        fun clock(ms: Long): String {
            val s = ms / 1000
            return if (s >= 3600) String.format(Locale.US, "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60)
            else String.format(Locale.US, "%d:%02d", s / 60, s % 60)
        }

        private fun number(v: Float) = String.format(Locale.US, "%.2f", v).trimEnd('0').trimEnd('.')

        private fun codec(mime: String?) = when (mime) {
            null -> null
            MimeTypes.VIDEO_H264 -> "H.264"
            MimeTypes.VIDEO_H265 -> "HEVC"
            MimeTypes.VIDEO_DOLBY_VISION -> "Dolby Vision"
            MimeTypes.VIDEO_AV1 -> "AV1"
            MimeTypes.VIDEO_VP9 -> "VP9"
            MimeTypes.VIDEO_VP8 -> "VP8"
            MimeTypes.VIDEO_MP4V -> "MPEG-4"
            MimeTypes.AUDIO_AAC -> "AAC"
            MimeTypes.AUDIO_AC3 -> "AC3"
            MimeTypes.AUDIO_E_AC3, MimeTypes.AUDIO_E_AC3_JOC -> "EAC3"
            MimeTypes.AUDIO_MPEG -> "MP3"
            MimeTypes.AUDIO_TRUEHD -> "TrueHD"
            else -> mime.substringAfter('/').removePrefix("vnd.").removePrefix("x-").uppercase()
        }

        private fun resolution(w: Int, h: Int) = when {
            w <= 0 || h <= 0 -> null
            w >= 3200 || h >= 1800 -> "4K"
            w >= 1800 || h >= 1000 -> "1080p"
            w >= 1200 || h >= 700 -> "720p"
            else -> "${h}p"
        }
    }
}
