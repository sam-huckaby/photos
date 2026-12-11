package family.huckaby.photos

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.net.URI
import java.net.HttpURLConnection
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

fun validateServer(value: String): String {
    val uri = URI(value)
    require(uri.scheme == "https" && !uri.host.isNullOrBlank() && uri.userInfo == null &&
        uri.query == null && uri.fragment == null && (uri.path.isNullOrEmpty() || uri.path == "/")) {
        "Use a private HTTPS origin, such as https://photos.huckaby.family"
    }
    return value.trimEnd('/')
}
class CredentialStore(context: Context) {
    private val prefs = context.getSharedPreferences("credentials", Context.MODE_PRIVATE)
    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey("photos-device-token", null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").run {
            init(KeyGenParameterSpec.Builder("photos-device-token",
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
            generateKey()
        }
    }
    fun set(token: String) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
        val data = cipher.doFinal(token.toByteArray())
        check(prefs.edit().putString("token", Base64.encodeToString(cipher.iv + data, Base64.NO_WRAP)).commit())
    }
    fun get(): String? {
        val encoded = prefs.getString("token", null) ?: return null
        val data = Base64.decode(encoded, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, data.copyOfRange(0, 12)))
        }
        return String(cipher.doFinal(data.copyOfRange(12, data.size)))
    }
    fun clear() { check(prefs.edit().remove("token").commit()) }
}
class ApiException(val status: Int, message: String) : Exception(message)
class PhotoAPI(val server: String, private val token: String?) {
    fun request(path: String, method: String = "GET", body: JSONObject? = null): String {
        val connection = connection(path, method)
        try {
            if (body != null) {
                connection.doOutput = true; connection.setRequestProperty("Content-Type", "application/json")
                connection.outputStream.use { it.write(body.toString().toByteArray()) }
            }
            return read(connection)
        } finally { connection.disconnect() }
    }
    fun json(path: String, method: String = "GET", body: JSONObject? = null): JSONObject =
        JSONObject(request(path, method, body))
    fun array(path: String): JSONArray = JSONArray(request(path))
    fun chunk(upload: String, offset: Long, bytes: ByteArray): Long {
        val c = connection("/uploads/$upload", "PATCH")
        try {
            c.setRequestProperty("Upload-Offset", offset.toString())
            c.setRequestProperty("Content-Type", "application/octet-stream")
            c.doOutput = true; c.setFixedLengthStreamingMode(bytes.size)
            c.outputStream.use { it.write(bytes) }
            return JSONObject(read(c)).getLong("offset")
        } finally { c.disconnect() }
    }
    private fun connection(path: String, method: String): HttpURLConnection =
        (URI("$server/api/v1$path").toURL().openConnection() as HttpURLConnection).apply {
            requestMethod = method; connectTimeout = 10000; readTimeout = 30000
            instanceFollowRedirects = false
            if (token != null) setRequestProperty("Authorization", "Bearer $token")
        }
    private fun read(c: HttpURLConnection): String {
        val status = c.responseCode
        val stream = if (status in 200..299) c.inputStream else c.errorStream
        val data = stream?.bufferedReader()?.use { it.readText() } ?: ""
        if (status !in 200..299) throw ApiException(status,
            runCatching { JSONObject(data).getString("error") }.getOrDefault("Server returned $status"))
        return data
    }
}
