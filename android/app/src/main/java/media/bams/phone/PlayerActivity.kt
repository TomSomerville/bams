package media.bams.phone

import android.app.Activity
import android.app.PictureInPictureParams
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Rational
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.Toast
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.Tracks
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Plays downloaded movies and episodes, and Local Files' videos, from the phone's storage, with ExoPlayer: the original file as it is (Android's
 * own decoders; a sound track the phone can't decode is passed over for one it can). Subtitles downloaded with the
 * file are offered too. Where you stop is kept (Progress) and sent to the server later. Episodes play on into the
 * next downloaded one. The controls are BAMS's own (PlayerControls); sleep mode counts here, as in the web player:
 * this episode and SLEEP_MORE more, then playback stops and the screen may go dark.
 */
@OptIn(UnstableApi::class)
class PlayerActivity : Activity(), PlayerControls.Host {
    private lateinit var player: ExoPlayer
    private lateinit var view: PlayerView
    private lateinit var controls: PlayerControls
    private lateinit var queue: JSONArray
    /** Sleep mode: how many more videos may start after this one (null = off, 0 = stop after this one). */
    private var sleep: Int? = null
    private val ticker = Handler(Looper.getMainLooper())
    private val app get() = application as App

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        queue = JSONArray(intent.getStringExtra(QUEUE) ?: "[]")
        val start = intent.getIntExtra(INDEX, 0)

        player = ExoPlayer.Builder(this).setHandleAudioBecomingNoisy(true).build()
        view = PlayerView(this).apply {
            player = this@PlayerActivity.player
            useController = false
            setShutterBackgroundColor(Color.BLACK)
            keepScreenOn = true
        }
        controls = PlayerControls(this, player, this)
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        root.addView(view, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        root.addView(controls, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(root)
        immersive()

        val items = (0 until queue.length()).map { item(queue.getJSONObject(it)) }
        val from = resumeAt(queue.getJSONObject(start))
        player.setMediaItems(items, start, from)
        player.addListener(object : Player.Listener {
            override fun onMediaItemTransition(mediaItem: MediaItem?, reason: Int) {
                showTitle()
                if (reason == Player.MEDIA_ITEM_TRANSITION_REASON_AUTO) {
                    // the one before ended: watched
                    val prev = player.previousMediaItemIndex
                    if (prev != C.INDEX_UNSET) finished(queue.getJSONObject(prev))
                    countDown()
                }
            }

            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_ENDED) {
                    finished(queue.getJSONObject(player.currentMediaItemIndex))
                    if (sleep == null) finish() else fellAsleep()
                }
            }

            override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                if (!playWhenReady && reason == Player.PLAY_WHEN_READY_CHANGE_REASON_END_OF_MEDIA_ITEM) {
                    finished(queue.getJSONObject(player.currentMediaItemIndex))
                    fellAsleep()
                }
            }

            override fun onIsPlayingChanged(isPlaying: Boolean) {
                if (isPlaying) awake()
            }

            // Local Files' own videos can have any sound: say why it's silent (downloads warn before downloading)
            override fun onTracksChanged(tracks: Tracks) {
                if (tracks.containsType(C.TRACK_TYPE_AUDIO) && !tracks.isTypeSupported(C.TRACK_TYPE_AUDIO))
                    Toast.makeText(this@PlayerActivity, "This phone can't play this video's sound format.", Toast.LENGTH_LONG).show()
            }

            override fun onPlayerError(error: PlaybackException) {
                controls.messageBox("Can't play this on this phone: ${error.errorCodeName.removePrefix("ERROR_CODE_").lowercase().replace('_', ' ')}")
            }
        })
        player.prepare()
        player.play()
        showTitle()
        if (from > 0) controls.note("Resumed from ${PlayerControls.clock(from)}", "Start over") { player.seekTo(0) }
        ticker.postDelayed(object : Runnable {
            override fun run() {
                if (player.isPlaying) save()
                ticker.postDelayed(this, 10_000)
            }
        }, 10_000)
    }

    private fun showTitle() {
        val q = queue.optJSONObject(player.currentMediaItemIndex) ?: return
        controls.video(q.str("title").orEmpty(), q.str("sub"))
    }

    // ---- the controls' buttons (PlayerControls.Host) ----

    override fun back() = finish()
    override fun hasNext() = player.hasNextMediaItem()
    override fun hasPrevious() = player.hasPreviousMediaItem()
    override fun sleep() = sleep
    override fun covers(height: Int) { view.subtitleView?.animate()?.translationY(-height.toFloat())?.setDuration(200) }

    /** [watched]: from the credits or the end, so this one counts as watched. */
    override fun next(watched: Boolean) {
        if (!player.hasNextMediaItem()) return
        if (watched) finished(queue.getJSONObject(player.currentMediaItemIndex)) else save()
        go(player.nextMediaItemIndex)
        countDown()
    }

    override fun previous() {
        if (!player.hasPreviousMediaItem()) return
        save()
        go(player.previousMediaItemIndex)
    }

    private fun go(index: Int) {
        val at = resumeAt(queue.getJSONObject(index))
        player.seekTo(index, at)
        if (player.playbackState == Player.STATE_IDLE) player.prepare()  // after an error
        player.play()
    }

    override fun toggleSleep() {
        val more = minOf(SLEEP_MORE, player.mediaItemCount - 1 - player.currentMediaItemIndex)
        sleepAfter(if (sleep == null) more else null)
        val one = if (queue.optJSONObject(player.currentMediaItemIndex)?.str("kind") == "movie") "movie" else "episode"
        controls.note(when (sleep) {
            null -> "Sleep mode off"
            0 -> "Sleep mode: stops after this $one"
            else -> "Sleep mode: stops after this $one and $more more"
        })
    }

    private fun sleepAfter(n: Int?) {
        sleep = n
        player.pauseAtEndOfMediaItems = n == 0
        controls.refresh()
    }

    /** On to another video. Going on by hand after sleep mode stopped (or would stop) means someone's awake: off. */
    private fun countDown() = sleepAfter(sleep?.let { if (it > 0) it - 1 else null })

    /** Sleep mode stopped playback: the phone may turn its screen off now. */
    private fun fellAsleep() {
        controls.messageBox("Sleep mode stopped playback here.")
        view.keepScreenOn = false
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    private fun awake() {
        controls.messageBox(null)
        view.keepScreenOn = true
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    override fun onKeyDown(code: Int, event: KeyEvent) = controls.key(code) || super.onKeyDown(code, event)

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        @Suppress("DEPRECATION")
        if (controls.menuOpen) controls.closeMenu() else super.onBackPressed()
    }

    private fun item(q: JSONObject): MediaItem {
        val subs = q.optJSONArray("subs") ?: JSONArray()
        val configs = (0 until subs.length()).map { subs.getJSONObject(it) }.filter { !it.isNull("uri") || File(it.getString("path")).exists() }.map { s ->
            MediaItem.SubtitleConfiguration.Builder(s.str("uri")?.let { Uri.parse(it) } ?: Uri.fromFile(File(s.getString("path"))))
                .setMimeType(when (s.str("ext")) {
                    "srt" -> MimeTypes.APPLICATION_SUBRIP
                    "ass", "ssa" -> MimeTypes.TEXT_SSA
                    else -> MimeTypes.TEXT_VTT
                })
                .setLanguage(s.str("language"))
                .setLabel(s.str("label"))
                .setSelectionFlags(if (s.optBoolean("forced")) C.SELECTION_FLAG_FORCED else 0)
                .build()
        }
        return MediaItem.Builder()
            .setUri(q.str("uri")?.let { Uri.parse(it) } ?: Uri.fromFile(File(q.getString("path"))))
            .setMediaId("${q.getString("sid")}|${q.getInt("id")}")
            .setSubtitleConfigurations(configs)
            .build()
    }

    /** Where to start: where you stopped (on the phone, else as the server had it), unless it was finished. */
    private fun resumeAt(q: JSONObject): Long {
        val p = app.progress.get(q.getString("sid"), q.getInt("id"))
        val pos = p?.optDouble("position") ?: q.optDouble("position", 0.0)
        val dur = p?.optDouble("duration") ?: q.optDouble("duration", 0.0)
        if (pos.isNaN() || pos < 30 || (dur > 0 && pos > dur * 0.95)) return 0
        return (pos * 1000).toLong()
    }

    private fun save() {
        val q = queue.optJSONObject(player.currentMediaItemIndex) ?: return
        val dur = player.duration.takeIf { it != C.TIME_UNSET }?.let { it / 1000.0 }
        app.progress.record(q.getString("sid"), q.getInt("id"), player.currentPosition / 1000.0, dur)
    }

    private fun finished(q: JSONObject) {
        val dur = player.duration.takeIf { it != C.TIME_UNSET }?.let { it / 1000.0 } ?: q.optDouble("duration", 0.0)
        if (dur > 0) app.progress.record(q.getString("sid"), q.getInt("id"), dur, dur)
    }

    private fun immersive() {
        if (Build.VERSION.SDK_INT >= 30) {
            window.insetsController?.let {
                it.hide(WindowInsets.Type.systemBars())
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
        } else {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN)
        }
    }

    // Home while playing: carry on in a small window
    override fun onUserLeaveHint() {
        if (player.isPlaying && Build.VERSION.SDK_INT >= 26) {
            try {
                enterPictureInPictureMode(PictureInPictureParams.Builder().setAspectRatio(Rational(16, 9)).build())
            } catch (e: Exception) { /* not allowed on this phone */ }
        }
    }

    override fun onPictureInPictureModeChanged(isInPictureInPictureMode: Boolean, newConfig: android.content.res.Configuration) {
        super.onPictureInPictureModeChanged(isInPictureInPictureMode, newConfig)
        controls.visibility = if (isInPictureInPictureMode) View.GONE else View.VISIBLE
    }

    // the page coming back shows the new place at once (onStop can come seconds after Back)
    override fun onPause() {
        save()
        app.emit("progress")
        super.onPause()
    }

    override fun onStop() {
        save()
        if (!isInPictureInPictureMode) player.pause()
        super.onStop()
    }

    override fun onDestroy() {
        ticker.removeCallbacksAndMessages(null)
        save()
        player.release()
        app.emit("progress")
        super.onDestroy()
    }

    companion object {
        const val QUEUE = "queue"
        const val INDEX = "index"
        private const val SLEEP_MORE = 2  // as the web player

        /** Play [queue] (each: sid, id, kind, title, sub, path or uri, subs[{path or uri + ext,label,language,forced}], position, duration). */
        fun start(context: Context, queue: JSONArray, index: Int) {
            context.startActivity(Intent(context, PlayerActivity::class.java)
                .putExtra(QUEUE, queue.toString()).putExtra(INDEX, index))
        }
    }
}
