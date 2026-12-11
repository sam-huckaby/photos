package family.huckaby.photos

import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.ContentUris
import android.content.Context
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.StatFs
import android.provider.MediaStore
import androidx.core.app.NotificationCompat
import androidx.work.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.time.Instant
import java.util.UUID
import java.util.concurrent.TimeUnit

class BackupWorker(context: Context, parameters: WorkerParameters) : CoroutineWorker(context, parameters) {
    companion object {
        private val mutex = Mutex()
        fun schedule(context: Context, immediate: Boolean = false) {
            val constraints = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
            val manager = WorkManager.getInstance(context)
            manager.enqueueUniquePeriodicWork("photos-periodic", ExistingPeriodicWorkPolicy.KEEP,
                PeriodicWorkRequestBuilder<BackupWorker>(15, TimeUnit.MINUTES).setConstraints(constraints).build())
            if (immediate) manager.enqueueUniqueWork("photos-now", ExistingWorkPolicy.KEEP,
                OneTimeWorkRequestBuilder<BackupWorker>().setConstraints(constraints)
                    .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS).build())
        }
    }
    private val prefs = applicationContext.getSharedPreferences("photos", Context.MODE_PRIVATE)
    private fun message(value: String) { prefs.edit().putString("status", value).apply() }
    override suspend fun doWork(): Result = mutex.withLock {
        withContext(Dispatchers.IO) {
            val ledger = UploadLedger(applicationContext)
            try {
                val server = prefs.getString("server", null) ?: return@withContext Result.success()
                val library = prefs.getString("library", null) ?: return@withContext Result.success()
                val token = CredentialStore(applicationContext).get() ?: return@withContext Result.failure()
                val api = PhotoAPI(validateServer(server), token)
                discover(ledger)
                // Server reachability is authoritative; an enabled VPN alone is not enough.
                api.json("/health")
                prefs.edit().putLong("last-contact", System.currentTimeMillis()).apply()
                val device = prefs.getString("device", null) ?: UUID.randomUUID().toString().also {
                    prefs.edit().putString("device", it).commit()
                }
                val candidates = ledger.items().filter { it.getString("state") !in listOf("server-deleted", "inaccessible") }
                val remoteStates = mutableMapOf<String, JSONObject>()
                for (batch in candidates.chunked(500)) {
                    val response = api.json("/device-items/reconcile", "POST", JSONObject().put("library_id", library).put("device_id", device)
                        .put("items", JSONArray().apply {
                            batch.forEach { put(JSONObject().put("local_id", it.getString("id")).put("fingerprint", it.getString("fingerprint"))) }
                        })).getJSONArray("items")
                    for (i in 0 until response.length()) {
                        val remote = response.getJSONObject(i)
                        remoteStates[remote.getString("local_id")] = remote
                    }
                }
                for (item in candidates) {
                    if (isStopped) return@withContext Result.retry()
                    try { backup(api, ledger, item, remoteStates[item.getString("id")] ?: error("Missing reconciliation result"), library, device) }
                    catch (e: Exception) { item.put("error", e.message).put("state", "pending"); ledger.save(item); throw e }
                }
                message("All accessible items are stored on your server.")
                Result.success()
            } catch (e: Exception) {
                message("${e.message}. Pending items are saved for retry.")
                if (e is ApiException && e.status in listOf(401, 403)) Result.failure() else Result.retry()
            } finally { ledger.close() }
        }
    }
    private fun discover(ledger: UploadLedger) {
        val projection = mutableListOf(MediaStore.Files.FileColumns._ID, MediaStore.Files.FileColumns.DISPLAY_NAME,
            MediaStore.Files.FileColumns.SIZE, MediaStore.Files.FileColumns.DATE_MODIFIED,
            MediaStore.Files.FileColumns.DATE_ADDED, MediaStore.Files.FileColumns.MIME_TYPE,
            MediaStore.Files.FileColumns.MEDIA_TYPE, MediaStore.Images.ImageColumns.DATE_TAKEN)
        if (Build.VERSION.SDK_INT >= 30) projection += MediaStore.MediaColumns.GENERATION_MODIFIED
        val collection = MediaStore.Files.getContentUri("external")
        val accessible = mutableSetOf<String>()
        applicationContext.contentResolver.query(collection, projection.toTypedArray(), "media_type IN (?,?)",
            arrayOf(MediaStore.Files.FileColumns.MEDIA_TYPE_IMAGE.toString(), MediaStore.Files.FileColumns.MEDIA_TYPE_VIDEO.toString()), null)?.use { cursor ->
            while (cursor.moveToNext()) {
                val numericID = cursor.getLong(0)
                val uri = ContentUris.withAppendedId(collection, numericID)
                val id = uri.toString(); accessible.add(id)
                val size = cursor.getLong(2); if (size <= 0) continue
                val generation = if (Build.VERSION.SDK_INT >= 30) cursor.getLong(8) else 0L
                val fingerprint = "${cursor.getLong(3)}:$size:$generation"
                val old = ledger.get(id)
                if (old?.optString("state") == "server-deleted") continue
                if (old?.optString("fingerprint") == fingerprint) {
                    if (old.optString("state") == "inaccessible") ledger.save(old.put("state", "pending"))
                    continue
                }
                if (old?.has("session") == true && old.optString("state") == "pending") continue
                old?.optString("file")?.takeIf { it.isNotBlank() }?.let { File(it).delete() }
                val video = cursor.getInt(6) == MediaStore.Files.FileColumns.MEDIA_TYPE_VIDEO
                ledger.save(JSONObject().put("id", id).put("fingerprint", fingerprint).put("state", "pending")
                    .put("name", cursor.getString(1) ?: "media-$numericID").put("size", size)
                    .put("mime", cursor.getString(5) ?: if (video) "video/mp4" else "image/jpeg")
                    .put("media_type", if (video) "video" else "photo")
                    .put("captured_at", Instant.ofEpochMilli(cursor.getLong(7).takeIf { it > 0 } ?: (cursor.getLong(4) * 1000)).toString()))
            }
        }
        for (item in ledger.items()) {
            if (item.getString("id") !in accessible && item.getString("state") !in listOf("stored", "server-deleted")) {
                if (item.optString("file").takeIf { it.isNotBlank() }?.let { File(it).isFile } == true) continue
                ledger.save(item.put("state", "inaccessible").put("error", "Removed or outside current permissions before verified backup"))
            }
        }
    }
    private suspend fun backup(api: PhotoAPI, ledger: UploadLedger, item: JSONObject, reconcile: JSONObject, library: String, device: String) {
        when (reconcile.getString("state")) {
            "deleted" -> { ledger.save(item.put("state", "server-deleted").removeError()); cleanup(item); return }
            "stored" -> { if (item.getString("state") != "stored" || item.has("error")) { ledger.save(item.put("state", "stored").removeError()); cleanup(item) }; return }
        }
        setForeground(notification("Backing up ${item.getString("name")}"))
        val file = item.optString("file").takeIf { it.isNotEmpty() }?.let(::File)?.takeIf { it.isFile }
            ?: export(item).also { item.put("file", it.path); ledger.save(item) }
        val session = item.optJSONObject("session") ?: run {
            val resource = JSONObject().put("name", item.getString("name"))
                .put("role", if (item.getString("media_type") == "video") "video" else "still")
                .put("mime", item.getString("mime")).put("size", file.length()).put("sha256", item.getString("sha256"))
            val payload = JSONObject().put("resources", JSONArray().put(resource)).put("device_id", device)
                .put("local_id", item.getString("id")).put("fingerprint", item.getString("fingerprint"))
            val session = if (reconcile.getString("state") == "changed") {
                api.json("/assets/${reconcile.getString("asset_id")}/versions", "POST", payload)
            } else {
                api.json("/assets", "POST", payload.put("library_id", library).put("name", item.getString("name"))
                    .put("media_type", item.getString("media_type")).put("captured_at", item.getString("captured_at")))
            }
            item.put("session", session); ledger.save(item); session
        }
        val upload = session.getJSONArray("uploads").getJSONObject(0).getString("id")
        val state = api.json("/uploads/$upload")
        if (state.getString("status") != "verified") {
            var offset = state.getLong("offset")
            RandomAccessFile(file, "r").use { input ->
                while (offset < file.length()) {
                    if (isStopped) return
                    input.seek(offset)
                    val buffer = ByteArray(minOf(4 * 1024 * 1024L, file.length() - offset).toInt())
                    input.readFully(buffer)
                    offset = api.chunk(upload, offset, buffer)
                    message("Uploading ${item.getString("name")} · ${offset * 100 / file.length()}%")
                }
            }
            api.json("/uploads/$upload/complete", "POST")
        }
        api.json("/assets/${session.getString("id")}/finalize", "POST", JSONObject().put("version", session.getInt("version")))
        ledger.save(item.put("state", "stored").removeError()); cleanup(item)
    }
    private fun JSONObject.removeError(): JSONObject { remove("error"); return this }
    private fun export(item: JSONObject): File {
        val directory = File(applicationContext.filesDir, "exports").apply { mkdirs() }
        val size = item.getLong("size")
        check(StatFs(directory.path).availableBytes - size > 512 * 1024 * 1024) { "Not enough device space to prepare this upload" }
        val file = File(directory, UUID.randomUUID().toString())
        try {
            val hash = MessageDigest.getInstance("SHA-256")
            val input = applicationContext.contentResolver.openInputStream(android.net.Uri.parse(item.getString("id"))) ?: error("Media unavailable")
            input.use { source ->
                file.outputStream().use { target ->
                    val buffer = ByteArray(1024 * 1024); var total = 0L
                    while (true) {
                        val n = source.read(buffer); if (n < 0) break
                        total += n
                        check(total <= size + 1024 * 1024) { "Media changed while exporting" }
                        hash.update(buffer, 0, n); target.write(buffer, 0, n)
                    }
                    target.fd.sync()
                }
            }
            item.put("sha256", hash.digest().joinToString("") { "%02x".format(it) })
            return file
        } catch (e: Exception) { file.delete(); throw e }
    }
    private fun cleanup(item: JSONObject) { item.optString("file").takeIf { it.isNotEmpty() }?.let { File(it).delete() } }
    private fun notification(text: String): ForegroundInfo {
        val manager = applicationContext.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel("backup", "Photo backup", NotificationManager.IMPORTANCE_LOW))
        val notification = NotificationCompat.Builder(applicationContext, "backup")
            .setSmallIcon(android.R.drawable.ic_menu_upload).setContentTitle("Photos").setContentText(text).setOngoing(true).build()
        return if (Build.VERSION.SDK_INT >= 29) ForegroundInfo(1, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
            else ForegroundInfo(1, notification)
    }
}
