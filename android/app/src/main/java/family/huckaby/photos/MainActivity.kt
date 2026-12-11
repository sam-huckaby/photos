package family.huckaby.photos

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

class MainActivity : ComponentActivity() {
    private val permissions = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        BackupWorker.schedule(this, immediate = true)
    }
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme(colorScheme = lightColorScheme(primary = Color(0xFF3D6650), background = Color(0xFFFAF9F6))) {
                Surface(Modifier.fillMaxSize()) { BackupScreen() }
            }
        }
    }
    private fun requestAccess() {
        val values = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= 33) {
            values += Manifest.permission.READ_MEDIA_IMAGES; values += Manifest.permission.READ_MEDIA_VIDEO
            values += Manifest.permission.POST_NOTIFICATIONS
            if (Build.VERSION.SDK_INT >= 34) values += Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED
        } else values += Manifest.permission.READ_EXTERNAL_STORAGE
        permissions.launch(values.toTypedArray())
    }
    @Composable private fun BackupScreen() {
        val prefs = remember { getSharedPreferences("photos", MODE_PRIVATE) }
        var server by remember { mutableStateOf(prefs.getString("server", "") ?: "") }
        var email by remember { mutableStateOf("") }; var password by remember { mutableStateOf("") }
        var enrolled by remember { mutableStateOf(runCatching { CredentialStore(this).get() != null }.getOrDefault(false)) }
        var error by remember { mutableStateOf("") }; var busy by remember { mutableStateOf(false) }
        var status by remember { mutableStateOf("Connect to your private server to begin.") }
        var entries by remember { mutableStateOf(listOf<JSONObject>()) }
        val scope = rememberCoroutineScope()
        LaunchedEffect(enrolled) {
            while (true) {
                status = prefs.getString("status", "Ready to discover photos.") ?: ""
                entries = withContext(Dispatchers.IO) { UploadLedger(this@MainActivity).use { it.items() } }
                delay(2000)
            }
        }
        LazyColumn(Modifier.fillMaxSize().padding(horizontal = 24.dp), verticalArrangement = Arrangement.spacedBy(18.dp)) {
            item {
                Spacer(Modifier.height(32.dp))
                Text("photos", style = MaterialTheme.typography.headlineMedium, color = MaterialTheme.colorScheme.primary)
                Spacer(Modifier.height(20.dp))
            }
            if (!enrolled) {
                item { OutlinedTextField(server, { server = it }, label = { Text("Private HTTPS server") }, modifier = Modifier.fillMaxWidth()) }
                item { OutlinedTextField(email, { email = it }, label = { Text("Email") }, modifier = Modifier.fillMaxWidth()) }
                item { OutlinedTextField(password, { password = it }, label = { Text("Password") }, visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth()) }
                item {
                    Button(enabled = !busy, onClick = {
                        busy = true; error = ""
                        scope.launch {
                            try {
                                withContext(Dispatchers.IO) {
                                    val origin = validateServer(server)
                                    val oldEmail = prefs.getString("email", null)
                                    UploadLedger(this@MainActivity).use {
                                        check(it.count() == 0 || (prefs.getString("server", null) == origin && oldEmail == email)) {
                                            "Existing backup ledger belongs to another account. Reset app data explicitly before switching."
                                        }
                                    }
                                    val response = PhotoAPI(origin, null).json("/auth/login", "POST", JSONObject()
                                        .put("email", email).put("password", password).put("device_name", "Android · ${Build.MODEL}"))
                                    val token = response.getString("token")
                                    val libraries = PhotoAPI(origin, token).array("/libraries")
                                    check(libraries.length() > 0) { "No library available" }
                                    CredentialStore(this@MainActivity).set(token)
                                    check(prefs.edit().putString("server", origin).putString("email", email)
                                        .putString("library", libraries.getJSONObject(0).getString("id")).commit())
                                }
                                password = ""; enrolled = true; requestAccess()
                            } catch (e: Exception) { error = e.message ?: "Connection failed" } finally { busy = false }
                        }
                    }) { Text(if (busy) "Connecting…" else "Connect & choose photos") }
                }
            } else {
                item {
                    Card(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Text("Backup status", style = MaterialTheme.typography.titleLarge)
                            Text("${entries.count { it.optString("state") == "stored" }} stored on server")
                            Text("${entries.count { it.optString("state") == "pending" }} pending")
                            Text(status, style = MaterialTheme.typography.bodySmall)
                            Button(onClick = { requestAccess() }) { Text("Check & back up now") }
                            Text(server, style = MaterialTheme.typography.labelSmall)
                        }
                    }
                }
                item { Text("Recent activity", style = MaterialTheme.typography.titleMedium) }
                items(entries.takeLast(30).reversed(), key = { it.getString("id") }) { item ->
                    Column {
                        Text(item.optString("name"), style = MaterialTheme.typography.bodyMedium)
                        Text(item.optString("state"), style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.primary)
                        if (item.has("error")) Text(item.optString("error"), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                    }
                    HorizontalDivider(Modifier.padding(top = 12.dp))
                }
                item {
                    Text("Stored on server is not an independent backup. Phone deletions never delete server copies. Server-deleted items stay suppressed.",
                        style = MaterialTheme.typography.bodySmall)
                    Spacer(Modifier.height(12.dp))
                    Text("Transfers wait until your private server is reachable. Enable your VPN, then let Android schedule the work or check now.",
                        style = MaterialTheme.typography.bodySmall)
                    TextButton(onClick = { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(server))) }) { Text("Open web gallery") }
                    TextButton(onClick = {
                        androidx.work.WorkManager.getInstance(this@MainActivity).cancelUniqueWork("photos-now")
                        androidx.work.WorkManager.getInstance(this@MainActivity).cancelUniqueWork("photos-periodic")
                        CredentialStore(this@MainActivity).clear()
                        email = prefs.getString("email", "") ?: ""
                        enrolled = false
                    }) { Text("Renew server sign-in") }
                }
            }
            if (error.isNotBlank()) item { Text(error, color = MaterialTheme.colorScheme.error) }
            item { Spacer(Modifier.height(30.dp)) }
        }
    }
}
