package media.bams.firetv

import android.content.Context
import android.os.Process
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/**
 * The app's own log, kept on the device so a freeze can be looked into afterwards without anyone pressing anything:
 * what the app did (started, went to the background, came back), every remote key and what the page answered, the
 * player's starts and errors, and the watchdog's findings. Read it over adb (firetv/README.md, "The app's log"):
 * the app's external files folder, `bams-tv.log` (and `bams-tv.log.1`, the one before; [MAX] bytes each).
 *
 * Never put addresses, tickets, titles or file names in it: only what happened.
 */
object Diag {
    private const val TAG = "BAMS"
    private const val MAX = 256 * 1024L

    private val lock = Any()
    private var file: File? = null
    private val stamp = SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS", Locale.US)  // used under [lock] only
    private val io = Executors.newSingleThreadExecutor { r -> Thread(r, "bams-diag").apply { isDaemon = true } }

    fun open(context: Context) {
        synchronized(lock) {
            if (file != null) return
            val dir = try {
                context.getExternalFilesDir(null)  // readable over adb; no permission needed for the app's own folder
            } catch (e: Exception) {
                null
            } ?: context.filesDir
            file = File(dir, "bams-tv.log")
        }
    }

    /** Add a line (written on a thread of its own: never holds up the caller). */
    fun log(message: String) {
        Log.i(TAG, message)
        val at = System.currentTimeMillis()
        io.execute { write(at, message) }
    }

    /** Add a line before returning: for the last words of a process about to be killed. */
    fun now(message: String) {
        Log.e(TAG, message)
        write(System.currentTimeMillis(), message)
    }

    private fun write(at: Long, message: String) {
        synchronized(lock) {
            val f = file ?: return
            try {
                if (f.length() > MAX) {
                    val old = File(f.path + ".1")
                    old.delete()
                    f.renameTo(old)
                }
                f.appendText("${stamp.format(Date(at))} ${Process.myPid()} $message\n")
            } catch (e: Exception) {
                // a full or missing disk: the log is a help, never a reason to fail
            }
        }
    }
}
