package media.bams.firetv

import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.os.Process
import android.util.Log
import org.json.JSONObject

/**
 * Notices when the app has stopped answering and starts it over. Seen on the owner's Fire TV: back in the app it
 * showed the last episode with its controls, no key did anything (Back included), and leaving and reopening changed
 * nothing until the device was unplugged. Every key goes main thread -> the page's script, so either of the two had
 * stopped; which one, and where, is kept for Settings -> About ([last]), since nobody can attach a debugger then.
 *
 * A thread of its own asks the main thread to answer every [STEP] ms, and (while the app is in front) the main thread
 * asks the page. [MAIN_MISSES] / [PAGE_MISSES] unanswered rounds in a row mean it's stuck: the process is killed and,
 * when the app is in front, started again (not twice within [AGAIN_MS]: an app that hangs at every start must not
 * loop). Rounds are counted, not clock time, so a process that was frozen or asleep isn't taken for a stuck one.
 */
class Watchdog(context: Context, private val askPage: (answered: () -> Unit) -> Unit) {
    private val app = context.applicationContext
    private val prefs = app.getSharedPreferences("watchdog", Context.MODE_PRIVATE)
    private val main = Handler(Looper.getMainLooper())

    /** The activity is started (in front, or under a pop-up): only then is the page asked, and the app restarted. */
    @Volatile var front = false

    @Volatile private var beats = 0     // rounds the main thread answered
    @Volatile private var asked = 0     // rounds it passed on to the page
    @Volatile private var answered = 0  // answers from the page
    @Volatile private var running = true

    private val beat = Runnable {
        beats++
        if (front) {
            asked++
            askPage { answered++ }
        }
    }

    private val thread = Thread({
        var mainMisses = 0
        var pageMisses = 0
        while (running) {
            val (b, q, a) = Triple(beats, asked, answered)
            main.post(beat)
            try {
                Thread.sleep(STEP)
            } catch (e: InterruptedException) {
                break
            }
            if (!running) break
            mainMisses = if (beats == b) mainMisses + 1 else 0
            pageMisses = when {
                !front || answered != a -> 0
                asked != q -> pageMisses + 1  // asked this round, and still nothing from the page
                else -> pageMisses            // not asked (the main thread is the one that's stuck)
            }
            if (mainMisses >= MAIN_MISSES) stuck("app", Looper.getMainLooper().thread.stackTrace)
            else if (pageMisses >= PAGE_MISSES) stuck("page", null)
        }
    }, "bams-watchdog").apply { isDaemon = true }

    fun start() = thread.start()

    /** The activity is going away for good (not for a restart of ours). */
    fun stop() {
        running = false
        thread.interrupt()
    }

    private fun stuck(what: String, stack: Array<StackTraceElement>?) {
        val where = stack?.take(STACK_LINES)?.joinToString("\n") { it.toString() } ?: ""
        Log.e(TAG, "the $what stopped answering, starting over\n$where")
        val now = System.currentTimeMillis()
        val again = now - prefs.getLong("at", 0) < AGAIN_MS
        prefs.edit().putLong("at", now).putString("what", what).putString("where", where).commit()
        if (front && !again) {
            try {
                app.startActivity(Intent(app, MainActivity::class.java)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK))
            } catch (e: Exception) {
                Log.w(TAG, "couldn't start again: $e")
            }
        }
        Process.killProcess(Process.myPid())
    }

    /** The last time this happened, for the page (firetv.ts `FireInfo.restarted`); null if it never did. */
    fun last(): JSONObject? {
        val at = prefs.getLong("at", 0)
        if (at == 0L) return null
        return JSONObject().put("at", at).put("what", prefs.getString("what", "")).put("where", prefs.getString("where", ""))
    }

    private companion object {
        const val TAG = "BAMS"
        const val STEP = 5_000L
        const val MAIN_MISSES = 4   // 20 s: nothing the app does on the main thread takes anywhere near that
        const val PAGE_MISSES = 6   // 30 s: the page's start on a slow stick is a few seconds
        const val AGAIN_MS = 120_000L
        const val STACK_LINES = 14
    }
}
