package com.mylibrary.audiobook.data

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import com.mylibrary.audiobook.BuildConfig
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Credentials
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.concurrent.TimeUnit

data class AppUpdateInfo(
    val versionCode: Int,
    val versionName: String,
    val apkUrl: String,
    val useWebDavAuth: Boolean,
    val sizeBytes: Long = 0L,
    val builtAt: String = "",
    val notes: String = "",
) {
    val isNewerThanInstalled: Boolean
        get() = versionCode > BuildConfig.VERSION_CODE
}

/**
 * Over-the-air (OTA) self-updater for MyLibrary Audio.
 * Checks MyLibrary HTTP server first (`?app_update=1`) and falls back to Synology WebDAV
 * (`Apps/Audiobooks/version.json`, LAN -> External), downloads the APK to app cache, and launches
 * Android's native 1-tap package installer via FileProvider.
 */
class AppUpdater(
    private val context: Context,
    private val settingsStore: SettingsStore,
    private val apiClient: MyLibraryApiClient,
) {
    private val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .followRedirects(true)
        .build()

    suspend fun checkForUpdate(): Result<AppUpdateInfo?> = withContext(Dispatchers.IO) {
        val s = settingsStore.current
        var lastErr: Throwable? = null

        // 1. Try MyLibrary Server HTTP endpoints (works on LAN without WebDAV password, including :8000 direct fallback)
        val serverBases = apiClient.candidateServerUrls()

        for (base in serverBases) {
            try {
                val req = Request.Builder().url("$base/api/audiobook/?app_update=1").get().build()
                client.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val json = JSONObject(resp.body?.string().orEmpty())
                        val vc = json.optInt("versionCode", 0)
                        if (vc > 0) {
                            val apkRel = json.optString("apk_url", "/mylibrary/api/audiobook/?app_apk=1")
                            return@withContext Result.success(
                                AppUpdateInfo(
                                    versionCode = vc,
                                    versionName = json.optString("versionName", "$vc"),
                                    apkUrl = apiClient.resolveAbsoluteUrl(apkRel, base),
                                    useWebDavAuth = false,
                                    sizeBytes = json.optLong("sizeBytes", 0L),
                                    builtAt = json.optString("builtAt", ""),
                                    notes = json.optString("notes", ""),
                                )
                            )
                        }
                    }
                }
            } catch (e: Throwable) {
                lastErr = e
            }
        }

        // 2. Fallback: Try Synology WebDAV LAN -> External (`Apps/Audiobooks/version.json`)
        if (s.webDavEnabled) {
            val davBases = listOfNotNull(
                s.webDavLanUrl.takeIf { it.isNotBlank() },
                s.webDavExternalUrl.takeIf { it.isNotBlank() },
            ).map { it.trimEnd('/') }.distinct()
            val sub = s.webDavSubpath.trim('/')
            val auth = if (s.webDavUsername.isNotBlank() || s.webDavPassword.isNotBlank()) {
                Credentials.basic(s.webDavUsername, s.webDavPassword)
            } else null

            for (base in davBases) {
                try {
                    val folder = if (sub.isEmpty()) "$base/" else "$base/$sub/"
                    val req = Request.Builder()
                        .url("${folder}version.json")
                        .get()
                        .apply { if (auth != null) header("Authorization", auth) }
                        .build()
                    client.newCall(req).execute().use { resp ->
                        if (resp.isSuccessful) {
                            val json = JSONObject(resp.body?.string().orEmpty())
                            val vc = json.optInt("versionCode", 0)
                            if (vc > 0) {
                                val apkName = json.optString("apkFile", "MyLibraryAudio.apk")
                                return@withContext Result.success(
                                    AppUpdateInfo(
                                        versionCode = vc,
                                        versionName = json.optString("versionName", "$vc"),
                                        apkUrl = "$folder$apkName",
                                        useWebDavAuth = true,
                                        sizeBytes = json.optLong("sizeBytes", 0L),
                                        builtAt = json.optString("builtAt", ""),
                                        notes = json.optString("notes", ""),
                                    )
                                )
                            }
                        }
                    }
                } catch (e: Throwable) {
                    lastErr = e
                }
            }
        }

        if (lastErr != null) Result.failure(lastErr) else Result.success(null)
    }

    suspend fun downloadApk(
        info: AppUpdateInfo,
        onProgress: (downloadedBytes: Long, totalBytes: Long) -> Unit,
    ): Result<File> = withContext(Dispatchers.IO) {
        try {
            val updatesDir = File(context.cacheDir, "updates").apply { mkdirs() }
            // Clean up any older cached APKs
            updatesDir.listFiles()?.forEach { if (it.isFile) it.delete() }

            val dest = File(updatesDir, "MyLibraryAudio-v${info.versionName}.apk")
            val tmp = File(updatesDir, "${dest.name}.part")

            val s = settingsStore.current
            val auth = if (info.useWebDavAuth && (s.webDavUsername.isNotBlank() || s.webDavPassword.isNotBlank())) {
                Credentials.basic(s.webDavUsername, s.webDavPassword)
            } else null

            val req = Request.Builder()
                .url(info.apkUrl)
                .get()
                .apply { if (auth != null) header("Authorization", auth) }
                .build()

            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("APK download HTTP ${resp.code}")
                val body = resp.body ?: throw IOException("Empty APK response")
                val total = body.contentLength().takeIf { it > 0L } ?: info.sizeBytes
                var downloaded = 0L
                body.byteStream().use { input ->
                    FileOutputStream(tmp).use { output ->
                        val buf = ByteArray(65536)
                        var read: Int
                        while (input.read(buf).also { read = it } != -1) {
                            output.write(buf, 0, read)
                            downloaded += read
                            onProgress(downloaded, total)
                        }
                    }
                }
                if (info.sizeBytes > 0L && downloaded != info.sizeBytes) {
                    tmp.delete()
                    throw IOException("Incomplete APK download ($downloaded / ${info.sizeBytes} bytes)")
                }
            }
            if (dest.exists()) dest.delete()
            if (!tmp.renameTo(dest)) {
                tmp.copyTo(dest, overwrite = true)
                tmp.delete()
            }
            Result.success(dest)
        } catch (e: Throwable) {
            Result.failure(e)
        }
    }

    fun canInstallPackages(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.packageManager.canRequestPackageInstalls()
        } else true
    }

    fun openInstallPermissionSettings(activityContext: Context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val intent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}")
            ).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            activityContext.startActivity(intent)
        }
    }

    fun launchInstaller(activityContext: Context, apkFile: File) {
        val contentUri = FileProvider.getUriForFile(
            context,
            "${context.packageName}.fileprovider",
            apkFile,
        )
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(contentUri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        activityContext.startActivity(intent)
    }
}
