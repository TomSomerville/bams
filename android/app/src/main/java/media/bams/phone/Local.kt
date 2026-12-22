package media.bams.phone

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Local Files: the person's own video and music folders on the phone (or its SD card), picked with Android's folder
 * picker, which gives the app those folders and nothing else. They're only ever read: access is asked for reading, and
 * nothing here writes, renames or deletes in them. What the scan finds is kept in `local.json`, small pictures (a
 * frame of a video, a song's embedded cover) in `local/`, both in the app's own storage.
 *
 * This only says which files there are and what's in their tags; what they are (which show, season, episode, album) is
 * read from their names by the page (web/src/phone/local.ts). A file's id stays the same across scans, and when it's
 * renamed to another folder: the place you stopped (Progress, server id [SID]) hangs on it.
 */
class Local(private val context: Context, private val emit: () -> Unit) {
    private val catalog = File(context.filesDir, "local.json")
    private val pictures = File(context.filesDir, "local")
    private val worker = Executors.newSingleThreadExecutor()
    private val queued = AtomicBoolean(false)

    // all four guarded by `this`
    private var folders = mutableListOf<JSONObject>()        // {id, kind, uri, name, ok}
    private var files = linkedMapOf<Int, JSONObject>()
    private var ids = JSONObject()                            // "<kind>|<authority>|<document id>" -> [id, size]; kept for good
    private var next = 1

    @Volatile private var scanning = false
    @Volatile private var left = 0
    @Volatile private var scanned = 0L

    init {
        try {
            if (catalog.exists()) {
                val o = JSONObject(catalog.readText())
                o.getJSONArray("folders").let { a -> for (i in 0 until a.length()) folders += a.getJSONObject(i) }
                o.getJSONArray("files").let { a -> for (i in 0 until a.length()) a.getJSONObject(i).let { files[it.getInt("id")] = it } }
                ids = o.getJSONObject("ids")
                next = o.getInt("next")
            }
        } catch (e: Exception) {
            Log.w(App.TAG, "local.json: ${e.message}")
        }
    }

    private fun save() {
        val text = synchronized(this) {
            JSONObject().put("folders", JSONArray(folders)).put("files", JSONArray(files.values)).put("ids", ids).put("next", next).toString()
        }
        val tmp = File(catalog.path + ".tmp")
        tmp.writeText(text)
        tmp.renameTo(catalog)
    }

    /** What the pages show: the folders, the files (without their addresses) and whether a scan is on. */
    fun library(): JSONObject = synchronized(this) {
        val list = JSONArray()
        for (f in files.values) list.put(JSONObject().apply { for (k in SHOWN) if (!f.isNull(k)) put(k, f.get(k)) })
        JSONObject().put("folders", JSONArray(folders.map { JSONObject(it.toString()).apply { remove("uri") } }))
            .put("files", list).put("scanning", scanning).put("left", left)
    }

    /** The file [id] as it was scanned (a copy), when its folder is there. */
    fun file(id: Int): JSONObject? = synchronized(this) {
        val f = files[id] ?: return null
        if (folders.none { it.getInt("id") == f.getInt("folder") && it.optBoolean("ok") }) null else JSONObject(f.toString())
    }

    /** A picture the pages (and the music notification) ask for: "t/<name>" one BAMS made, "i/<id>" one in a folder. */
    fun picture(path: String): Uri? {
        val (what, name) = path.split("/").takeIf { it.size == 2 } ?: return null
        return when (what) {
            "t" -> File(pictures, name).takeIf { name.matches(Regex("[0-9a-f]+\\.jpg")) && it.isFile }?.let { Uri.fromFile(it) }
            "i" -> name.toIntOrNull()?.let { file(it) }?.takeIf { it.getString("type") == "image" }?.let { Uri.parse(it.getString("uri")) }
            else -> null
        }
    }

    /** Add the folder [tree] (from Android's picker) to [kind]: "tv", "movies" or "music". */
    fun addFolder(kind: String, tree: Uri) {
        context.contentResolver.takePersistableUriPermission(tree, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        synchronized(this) {
            if (folders.none { it.getString("kind") == kind && it.getString("uri") == tree.toString() }) {
                val id = (folders.maxOfOrNull { it.getInt("id") } ?: 0) + 1
                folders += JSONObject().put("id", id).put("kind", kind).put("uri", tree.toString()).put("name", nameOf(tree)).put("ok", true)
            }
        }
        scan(true)
    }

    /** Stop showing folder [id]. The files stay where they are, and your place in them is remembered. */
    fun removeFolder(id: Int) {
        val gone = synchronized(this) {
            val f = folders.find { it.getInt("id") == id } ?: return
            folders.remove(f)
            files.values.removeAll { it.getInt("folder") == id }
            f.getString("uri").takeIf { u -> folders.none { it.getString("uri") == u } }
        }
        if (gone != null) try {
            context.contentResolver.releasePersistableUriPermission(Uri.parse(gone), Intent.FLAG_GRANT_READ_URI_PERMISSION)
        } catch (e: SecurityException) { /* already gone */ }
        worker.execute { save() }
        emit()
    }

    /** "Movies", "Video/Films", "Movies (SD card)": the folder as a person knows it. */
    private fun nameOf(tree: Uri): String {
        val doc = DocumentsContract.getTreeDocumentId(tree)
        if (tree.authority != "com.android.externalstorage.documents") return doc.substringAfterLast('/').substringAfterLast(':')
        val path = doc.substringAfter(':').ifEmpty { "Everything" }
        return if (doc.startsWith("primary:") || doc.startsWith("home:")) path else "$path (SD card)"
    }

    /** Look through the folders again, in the background; not again within a minute unless [force]. */
    fun scan(force: Boolean) {
        if (!force && System.currentTimeMillis() - scanned < 60_000) return
        if (synchronized(this) { folders.isEmpty() }) return emit()
        if (!queued.compareAndSet(false, true)) return
        worker.execute {
            queued.set(false)
            scanning = true
            emit()
            try {
                list()
                save()
                emit()
                read()
                tidy()
            } catch (e: Exception) {
                Log.w(App.TAG, "local scan", e)
            } finally {
                scanning = false
                left = 0
                scanned = System.currentTimeMillis()
                try { save() } catch (e: Exception) { Log.w(App.TAG, "local.json: ${e.message}") }
                emit()
            }
        }
    }

    private class Found(val doc: String, val uri: Uri, val dir: String, val name: String, val size: Long, val modified: Long) {
        val stem get() = name.substringBeforeLast('.')
        val ext get() = name.substringAfterLast('.', "").lowercase()
    }

    /** Which files there are. Fast: names and sizes only. */
    private fun list() {
        val all = synchronized(this) { folders.map { JSONObject(it.toString()) } }
        val found = mutableListOf<Pair<JSONObject, List<Found>>>()
        for (f in all) {
            val list = try { walk(Uri.parse(f.getString("uri"))) } catch (e: Exception) {
                Log.w(App.TAG, "local folder ${f.getInt("id")}: ${e.message}")
                null  // its SD card is out, or the folder is gone: what was found before stays listed
            }
            synchronized(this) { folders.find { it.getInt("id") == f.getInt("id") }?.put("ok", list != null) }
            if (list != null) found += f to list
        }
        synchronized(this) {
            val seen = mutableSetOf<String>()
            fun key(kind: String, u: Uri, doc: String) = "$kind|${u.authority}|$doc"
            for ((f, list) in found) for (x in list) seen += key(f.getString("kind"), x.uri, x.doc)
            // files that aren't where they were, by kind, name and size: one that turns up elsewhere was moved
            val moved = HashMap<String, String>()
            for (k in ids.keys()) if (k !in seen) {
                moved["${k.substringBefore('|')}|${k.substringAfterLast('/')}|${ids.getJSONArray(k).getLong(1)}"] = k
            }
            val done = mutableSetOf<Int>()
            val out = linkedMapOf<Int, JSONObject>()
            for ((f, list) in found) {
                val folder = f.getInt("id")
                if (folders.none { it.getInt("id") == folder }) continue  // removed meanwhile
                val kind = f.getString("kind")
                val byDir = list.groupBy { it.dir }
                for (x in list) {
                    val type = typeOf(kind, x, byDir.getValue(x.dir)) ?: continue
                    val k = key(kind, x.uri, x.doc)
                    val id = ids.optJSONArray(k)?.getInt(0)
                        ?: moved.remove("$kind|${x.name}|${x.size}")?.let { old -> ids.getJSONArray(old).getInt(0).also { ids.remove(old) } }
                        ?: next++
                    ids.put(k, JSONArray().put(id).put(x.size))
                    if (!done.add(id)) continue  // two folders, one inside the other
                    val before = files[id]
                    val same = before != null && before.getLong("size") == x.size && before.getLong("modified") == x.modified
                    val e = if (same) before!! else JSONObject().put("id", id).put("size", x.size).put("modified", x.modified)
                    e.put("kind", kind).put("folder", folder).put("type", type).put("uri", x.uri.toString())
                        .put("path", if (x.dir.isEmpty()) x.name else "${x.dir}/${x.name}")
                    if (type == "video") e.put("subs", JSONArray(byDir.getValue(x.dir)
                        .filter { it.ext in SUBTITLES && (it.stem == x.stem || it.stem.startsWith(x.stem + ".")) }
                        .map { JSONObject().put("uri", it.uri.toString()).put("ext", it.ext).put("tag", it.stem.removePrefix(x.stem).trim('.')) }))
                    out[id] = e
                }
            }
            val away = folders.filter { !it.optBoolean("ok") }.map { it.getInt("id") }
            for ((id, e) in files) if (e.getInt("folder") in away && id !in out) out[id] = e
            files = out
        }
    }

    /** Every file under [tree], hidden folders left out. Throws when the folder itself can't be read. */
    private fun walk(tree: Uri): List<Found> {
        val out = mutableListOf<Found>()
        val dirs = ArrayDeque(listOf(DocumentsContract.getTreeDocumentId(tree) to ""))
        var top = true
        while (dirs.isNotEmpty()) {
            val (doc, dir) = dirs.removeFirst()
            try {
                val c = context.contentResolver.query(DocumentsContract.buildChildDocumentsUriUsingTree(tree, doc), COLUMNS, null, null, null)
                    ?: throw IllegalStateException("can't be read")
                c.use {
                    while (c.moveToNext()) {
                        val name = c.getString(1) ?: continue
                        if (name.startsWith(".")) continue
                        val id = c.getString(0)
                        if (c.getString(2) == Document.MIME_TYPE_DIR) {
                            if (dir.count { it == '/' } < 12) dirs += id to (if (dir.isEmpty()) name else "$dir/$name")
                        } else out += Found(id, DocumentsContract.buildDocumentUriUsingTree(tree, id), dir, name, c.getLong(3), c.getLong(4))
                    }
                }
            } catch (e: Exception) {
                if (top) throw e
                Log.w(App.TAG, "local subfolder: ${e.message}")
            }
            top = false
        }
        return out.sortedWith(compareBy({ it.dir }, { it.name }))
    }

    private fun typeOf(kind: String, x: Found, beside: List<Found>): String? = when {
        x.ext in PICTURES -> {
            val s = x.stem.lowercase()
            if (s in COVERS || (kind != "music" && beside.any { it.ext in VIDEO && it.stem.lowercase() in listOf(s, s.removeSuffix("-poster"), s.removeSuffix("-thumb")) })) "image"
            else null
        }
        kind == "music" -> if (x.ext in AUDIO) "audio" else null
        else -> if (x.ext in VIDEO) "video" else null
    }

    /** What's inside each new or changed file: length, tags, a picture. Slow, so the pages hear about it as it goes. */
    private fun read() {
        val todo = synchronized(this) { files.values.filter { it.getString("type") != "image" && !it.optBoolean("read") && file(it.getInt("id")) != null }.map { it.getInt("id") } }
        left = todo.size
        var told = System.currentTimeMillis()
        for (id in todo) {
            val f = file(id)
            if (f != null) {
                val got = try { inside(f) } catch (e: Exception) {
                    Log.w(App.TAG, "local file $id: ${e.message}")
                    JSONObject()  // unreadable, or no such format here: its name has to do
                }
                synchronized(this) { files[id]?.let { e -> for (k in got.keys()) e.put(k, got.get(k)); e.put("read", true) } }
            }
            left--
            if (System.currentTimeMillis() - told > 3000) {
                told = System.currentTimeMillis()
                save()
                emit()
            }
        }
    }

    private fun inside(f: JSONObject): JSONObject {
        val out = JSONObject()
        val r = MediaMetadataRetriever()
        try {
            r.setDataSource(context, Uri.parse(f.getString("uri")))
            fun tag(k: Int) = r.extractMetadata(k)?.trim()?.ifEmpty { null }
            fun num(k: Int) = tag(k)?.takeWhile { it.isDigit() }?.toIntOrNull()?.takeIf { it > 0 }  // "3/12"
            val ms = tag(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
            out.put("duration", ms?.let { it / 1000.0 })
            if (f.getString("type") == "audio") {
                out.put("title", tag(MediaMetadataRetriever.METADATA_KEY_TITLE))
                    .put("artist", tag(MediaMetadataRetriever.METADATA_KEY_ARTIST))
                    .put("albumArtist", tag(MediaMetadataRetriever.METADATA_KEY_ALBUMARTIST))
                    .put("album", tag(MediaMetadataRetriever.METADATA_KEY_ALBUM))
                    .put("genre", tag(MediaMetadataRetriever.METADATA_KEY_GENRE))
                    .put("track", num(MediaMetadataRetriever.METADATA_KEY_CD_TRACK_NUMBER))
                    .put("disc", num(MediaMetadataRetriever.METADATA_KEY_DISC_NUMBER))
                    .put("year", num(MediaMetadataRetriever.METADATA_KEY_YEAR) ?: tag(MediaMetadataRetriever.METADATA_KEY_DATE)?.take(4)?.toIntOrNull())
                    .put("mime", tag(MediaMetadataRetriever.METADATA_KEY_MIMETYPE))
                    .put("bitrate", num(MediaMetadataRetriever.METADATA_KEY_BITRATE))
                r.embeddedPicture?.let { out.put("thumb", keep(it, null)) }
            } else {
                // a tenth of the way in: past the logos, before anything is given away
                val at = (ms ?: 0) * 100  // µs
                val frame = if (Build.VERSION.SDK_INT >= 27) r.getScaledFrameAtTime(at, MediaMetadataRetriever.OPTION_CLOSEST_SYNC, 640, 640)
                else r.getFrameAtTime(at, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                frame?.let { out.put("thumb", keep("${f.getInt("id")}|${f.getLong("modified")}|${f.getLong("size")}".toByteArray(), it)) }
            }
        } finally {
            r.release()
        }
        return out
    }

    /** Keep a small copy of a picture ([bitmap], or [data] itself), named after [data]: an album's songs share one. */
    private fun keep(data: ByteArray, bitmap: Bitmap?): String? {
        val name = MessageDigest.getInstance("SHA-1").digest(data).joinToString("") { "%02x".format(it) } + ".jpg"
        val to = File(pictures, name)
        if (to.isFile) return name
        val b = bitmap ?: run {
            val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(data, 0, data.size, o)
            var s = 1
            while (minOf(o.outWidth, o.outHeight) / (s * 2) >= 500) s *= 2
            BitmapFactory.decodeByteArray(data, 0, data.size, BitmapFactory.Options().apply { inSampleSize = s })
        } ?: return null
        pictures.mkdirs()
        val tmp = File(pictures, "$name.tmp")
        tmp.outputStream().use { b.compress(Bitmap.CompressFormat.JPEG, 82, it) }
        return if (tmp.renameTo(to)) name else null
    }

    /** Delete BAMS's own small pictures no file uses any more. */
    private fun tidy() {
        val used = synchronized(this) { files.values.mapNotNull { it.str("thumb") }.toSet() }
        pictures.listFiles()?.filter { it.name !in used }?.forEach { it.delete() }
    }

    companion object {
        /** Stands where a server's id would: in Progress, play queues and picture addresses (/dl/local/images/…). */
        const val SID = "local"
        val KINDS = listOf("tv", "movies", "music")
        private val COLUMNS = arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE,
            Document.COLUMN_SIZE, Document.COLUMN_LAST_MODIFIED)
        private val SHOWN = listOf("id", "kind", "folder", "type", "path", "size", "read", "duration", "title", "artist",
            "albumArtist", "album", "genre", "track", "disc", "year", "mime", "bitrate", "thumb")
        private val VIDEO = setOf("mkv", "mp4", "m4v", "avi", "webm", "mov", "ts", "m2ts", "mts", "3gp", "mpg", "mpeg", "flv", "wmv", "ogv")
        // no WMA or AIFF: the player (ExoPlayer) reads neither
        private val AUDIO = setOf("mp3", "flac", "m4a", "m4b", "aac", "ogg", "oga", "opus", "wav", "mka")
        private val PICTURES = setOf("jpg", "jpeg", "png", "webp")
        private val COVERS = setOf("poster", "folder", "cover", "front", "movie", "show")
        private val SUBTITLES = setOf("srt", "vtt", "ass", "ssa")
    }
}
