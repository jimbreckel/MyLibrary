package com.mylibrary.video.data

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import com.mylibrary.video.BuildConfig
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

data class VideoAppUpdateInfo(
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

class VideoAppUpdater(
    private val context: Context,
    private val settingsStore: VideoSettingsStore,
    private val apiClient: VideoApiClient,
) {
    private val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .followRedirects(true)
        .build()

    suspend fun checkForUpdate(): Result<VideoAppUpdateInfo?> = withContext(Dispatchers.IO) {
        val s = settingsStore.current
        var lastErr: Throwable? = null

        for (base in apiClient.candidateServerUrls()) {
            try {
                val req = Request.Builder().url("$base/api/video/?app_update=1").get().build()
                client.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val json = JSONObject(resp.body?.string().orEmpty())
                        val vc = json.optInt("versionCode", 0)
                        if (vc > 0) {
                            val apkRel = json.optString("apk_url", "/mylibrary/api/video/?app_apk=1")
                            return@withContext Result.success(
                                VideoAppUpdateInfo(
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
                                val apkName = json.optString("apkFile", "MyLibraryVideo.apk")
                                return@withContext Result.success(
                                    VideoAppUpdateInfo(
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
        info: VideoAppUpdateInfo,
        onProgress: (Long, Long) -> Unit,
    ): Result<File> = withContext(Dispatchers.IO) {
        try {
            val updatesDir = File(context.cacheDir, "updates").apply { mkdirs() }
            updatesDir.listFiles()?.forEach { if (it.isFile) it.delete() }
            val dest = File(updatesDir, "MyLibraryVideo-v${info.versionName}.apk")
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
                val body = resp.body ?: throw IOException("Empty APK body")
                val total = body.contentLength().takeIf { it > 0L } ?: info.sizeBytes
                var downloaded = 0L
                body.byteStream().use { input ->
                    FileOutputStream(tmp).use { out ->
                        val buf = ByteArray(65536)
                        var read: Int
                        while (input.read(buf).also { read = it } != -1) {
                            out.write(buf, 0, read)
                            downloaded += read
                            onProgress(downloaded, total)
                        }
                    }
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
