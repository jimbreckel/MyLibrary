# MyLibrary Audio — Android App Documentation

**MyLibrary Audio** (`com.mylibrary.audiobook`) is a native Android companion app written in **Kotlin 2.0**, **Jetpack Compose (Material 3)**, and **AndroidX Media3 (`ExoPlayer` + `MediaSessionService`)** located in [`android_audiobook_app/`](../android_audiobook_app/).

It provides **identical playback controls, sleep timer, chapter navigation, companion PDF viewing, and two-way WebDAV bookmark syncing** whether you are:
1. **Streaming** any of your NAS audiobooks directly from MyLibrary (`http://192.168.1.43:8080/mylibrary/`),
2. Playing **offline downloaded** MyLibrary audiobooks stored on your phone, or
3. Playing existing local audiobook files/folders (`.m4b`, `.mp3`, `.m4a`, `.opus`, `.ogg`, `.flac`, `.aac`, `.wav`) from your Android device's **Downloads** folder.

---

## 1. System & App Architecture

The app follows a clean unidirectional `StateFlow` architecture split across four layers: **Jetpack Compose UI**, **Unified Media3 Playback Engine**, **Data & Offline-First Sync**, and **Synology NAS Integration**.

![MyLibrary Audio System Architecture](diagrams/android_app_architecture.png)

### Key Source Modules (`android_audiobook_app/app/src/main/java/com/mylibrary/audiobook/`)

| Layer | File | Responsibility |
| :--- | :--- | :--- |
| **Application** | `MyLibraryAudioApp.kt` | Singleton dependency graph (`SettingsStore`, API/WebDAV clients, `BookmarkRepository`, downloader, local scanner, player controller). |
| **Entrypoint** | `MainActivity.kt` | Bottom navigation (`Library`, `Downloads`, `Settings`), persistent `MiniPlayerBar`, full-screen `NowPlayingScreen`, runtime permission prompts (`POST_NOTIFICATIONS`, `READ_MEDIA_AUDIO`), and SAF folder picker (`OpenDocumentTree`). |
| **Models** | `data/Models.kt` | `Audiobook`, `AudiobookChapter`, `CompanionPdf`, `BookmarkPin`, `BookmarkState`, `SleepTimerState`, `DownloadProgress`, `computeWebDavBookKey()`, and `mergeBookmarkStates()`. |
| **Settings** | `data/SettingsStore.kt` | `SharedPreferences`-backed `StateFlow<AppSettings>` for MyLibrary LAN/External URLs, WebDAV LAN/External URLs, subpath, credentials, and persisted SAF folder URIs. |
| **MyLibrary API** | `data/MyLibraryApiClient.kt` | OkHttp REST client with automatic LAN → External failover for audiobook list, chapter details, HTTP 206 streaming URLs, and server-side bookmark mirroring. |
| **WebDAV Client** | `data/WebDavBookmarkClient.kt` | Basic-Auth WebDAV client (`PROPFIND`, `MKCOL`, `GET`, `PUT`) targeting `Apps/Audiobooks/<book_slug>.json` with fast 3.5s LAN-first → External failover. |
| **Bookmarks** | `data/BookmarkRepository.kt` | Local-first JSON persistence (`filesDir/bookmarks/*.json`), conflict resolution, offline dirty queue, WebDAV sync, and MyLibrary API mirroring. |
| **Downloads** | `data/AudiobookDownloader.kt` | Multi-chapter offline downloader using atomic `.part` transfers + cover + companion PDFs + atomic `manifest.json` (plus auto-expansion of single-file `.m4b` chapters). |
| **M4B Parser** | `data/M4bChapterParser.kt` | Zero-dependency O(1)-mdat-skipping ISO-BMFF parser extracting Apple/Audible QuickTime `chap` chapter tracks and Nero `chpl` atoms from both `File` and SAF `content://` URIs. |
| **Local Scanner** | `data/LocalDownloadsScanner.kt` | Discovers `.m4b`/`.mp3`/etc. audiobooks in SAF-picked folders and public `Downloads`, performs natural numeric chapter sorting, extracts metadata via `MediaMetadataRetriever`, and parses embedded `.m4b` chapters. |
| **Shake Detector** | `player/ShakeDetector.kt` | Low-power accelerometer listener active only during Sleep Timer countdown and a 45-second post-pause grace window, providing haptic confirmation on shake-to-extend. |
| **Background Audio** | `player/PlaybackService.kt` | Foreground AndroidX Media3 `MediaSessionService` (`foregroundServiceType="mediaPlayback"`) with speech audio attributes, audio focus, Bluetooth/lock-screen controls, and headphone-unplug auto-pause. |
| **Player Controller** | `player/AudiobookPlayerController.kt` | Unified `MediaController` facade supporting both multi-file playlists and gapless single-file `.m4b` virtual chapters, 5-second auto-save, playback speed, shake-to-extend sleep timer + 10s fade-out, and automatic sleep pins. |
| **App Updater** | `data/AppUpdater.kt` | Over-the-air (OTA) self-updater checking MyLibrary HTTP (`?app_update=1`) with WebDAV (`Apps/Audiobooks/version.json`) failover, streaming APK download with progress, and 1-tap `FileProvider` package installation. |
| **UI Screens** | `ui/LibraryScreen.kt`, `ui/DownloadsScreen.kt`, `ui/NowPlayingScreen.kt`, `ui/SettingsScreen.kt`, `ui/Components.kt`, `ui/Theme.kt`, `ui/MainViewModel.kt` | Dark Slate + Purple/Sky Material 3 UI matching the MyLibrary web player, including `SleepTimerSheet`, `BookmarksSheet`, `ChaptersSheet`, and automatic OTA Update dialog. |

---

## 2. Unified Playback Controls & Sleep Timer

Both **streamed** and **downloaded/local** audiobooks run through the exact same `AudiobookPlayerController` and `PlaybackService` pipeline so controls never change between sources.

![Unified Playback and Sleep Timer State Lifecycle](diagrams/android_playback_sleep_state.png)

### Transport & Utility Controls (Full Parity with MyLibrary Web)

| Control | Behavior |
| :--- | :--- |
| **Previous Chapter (`⏮`)** | Restarts the current chapter at `0:00` if playback is `> 10s` into the chapter; otherwise jumps to the previous chapter. |
| **Seek Back (`-30s`, `-15s`)** | Rewinds 30s or 15s within the active chapter and persists the new position. |
| **Play / Pause (`▶` / `⏸`)** | Toggles playback (restoring volume to `1.0` on resume) and immediately saves position on pause. |
| **Seek Forward (`+15s`, `+30s`)** | Skips forward 15s or 30s and persists the new position. |
| **Next Chapter (`⏭`)** | Advances to the next chapter and persists position. |
| **Chapter Scrubber** | Live drag preview with elapsed, remaining (`-hh:mm:ss`), and chapter duration timestamps, plus overall book progress (`Ch. X/Y • Z% of book`). |
| **Playback Speed** | `0.75x`, `0.9x`, `1.0x`, `1.15x`, `1.25x`, `1.5x`, `1.75x`, `2.0x` (saved per book). |
| **Sleep Timer ("Play for X Minutes")** | Presets `15m`, `30m`, `45m`, `60m`, `90m`, custom minutes (`1–480`), `Stop at End of Current Chapter`, `+10m` extend, `Cancel Timer`, and **Shake-to-Extend** (gently shake the phone with haptic confirmation during countdown or within 45s after fade-out pause to resume + extend by `+5m/+10m/+15m/+20m/+30m`). Smoothly fades audio volume over the final **10 seconds** (`max(0.08, remainingSec / 10)`), pauses ExoPlayer, restores volume to `1.0`, and drops both `🕒 Sleep Timer Started` and `💤 Sleep Timer Stopped` bookmark pins. |
| **Bookmarks & Pins** | Auto-saves listening position every **5 seconds** while playing plus on pause/seek/chapter change. Supports one-tap **Quick Bookmark**, custom labeled bookmark pins, tap-to-jump, and pin deletion. |
| **Chapters & Companion PDFs** | Scrollable chapters bottom sheet with total duration, active chapter indicator, and one-tap companion PDF launcher. |
| **System Media Integration** | Lock-screen widget, persistent media notification, Bluetooth/headset play/pause/skip buttons, audio-focus ducking, and automatic pause on headphone disconnect (`handleAudioBecomingNoisy = true`). |

---

## 3. Offline Downloads & Local Android Downloads

The **Downloads** tab unifies two offline sources into the exact same `Audiobook` model:

1. **MyLibrary Offline Downloads:** Tapping the download icon on any book in the **Library** tab downloads all chapters (`ch_0000.<ext>`), `cover.jpg`, companion PDFs, and `manifest.json` into `ExternalFilesDir/Downloads/MyLibraryAudiobooks/<bookId>/`. When a MyLibrary book is downloaded, tapping it from either **Library** or **Downloads** automatically prefers the offline local copy.
2. **Local Phone Downloads (SAF & Public Downloads):** Tapping **Add Local Downloads Folder** opens Android's Storage Access Framework (`OpenDocumentTree`), persists read access (`takePersistableUriPermission`), and scans standalone audio files and multi-chapter subfolders with natural numeric sorting and `MediaMetadataRetriever` tags/durations.

![Offline Downloads and Local Downloads Discovery Pipeline](diagrams/android_downloads_pipeline.png)

### Cross-Device Slug Matching (`computeWebDavBookKey`)

Both the Android app (`Models.kt`) and the MyLibrary backend (`catalog/opds.py`) run the exact same deterministic slug normalization on the audiobook folder/filename (stripping audio extensions and trailing Audible ASIN suffixes like `-B0GSXC3HB4`):

- Example: `/audiobooks/1900: The Last President - Ingersoll Lockwood` → `1900_the_last_president_ingersoll_lockwood.json`
- Result: Even if an audiobook sits in your phone's local `Downloads` folder and was never opened via the MyLibrary server, its listening position and bookmarks still match the exact same WebDAV JSON file as MyLibrary Web.

---

## 4. Two-Way WebDAV Bookmark Sync (`U:\webdav\Apps\Audiobooks`)

Bookmarks and listening positions are stored locally first (`filesDir/bookmarks/<bookKey>.json`) so offline listening never loses data, and synced two-way to your Synology WebDAV share at **`/common/webdav/Apps/Audiobooks/<bookKey>.json`** (mapped to `U:\webdav\Apps\Audiobooks` on Windows and `/webdav/Apps/Audiobooks` inside `mylibrary-web`).

![Two-Way WebDAV Bookmark Sync and Failover Flow](diagrams/android_webdav_sync_flow.png)

### Network Failover & Conflict Resolution
- **Automatic LAN → External Failover:** `WebDavBookmarkClient` tries `http://192.168.1.43:5005/common/webdav` first (3.5s connect timeout) and transparently falls back to `http://217.180.204.68:2005/common/webdav` when away from home Wi-Fi. It caches the last working base URL to avoid repeated failover delays.
- **Deterministic Merge (`mergeBookmarkStates`):**
  - **Continuous Position:** Whichever side has the newer `updated_epoch` (> 1.0s newer) wins `chapter_index`, `position_sec`, `total_elapsed_sec`, `progress_pct`, and `playback_rate`.
  - **Bookmark Pins:** Union-merged by pin `id`, sorted newest first (capped at 50 pins), respecting tombstones in `deleted_bookmark_ids` (last 100 deleted IDs) so deleted pins do not resurrect across devices.
- **MyLibrary Backend Mirroring (`catalog/opds.py`):** Saving or reading bookmarks in MyLibrary Web automatically reads, merges, and writes `/webdav/Apps/Audiobooks/<bookKey>.json`, keeping PostgreSQL (`catalog_audiobook_bookmarks`), WebDAV, and Android in sync.

### Bookmark JSON Schema (`Apps/Audiobooks/<book_key>.json`)

```json
{
  "version": 1,
  "book_key": "1900_the_last_president_ingersoll_lockwood",
  "catalog_item_id": "uuid-if-known",
  "title": "1900: The Last President",
  "authors": "Ingersoll Lockwood",
  "file_path": "/audiobooks/1900 - The Last President",
  "chapter_index": 2,
  "chapter_title": "Chapter 3",
  "position_sec": 412.5,
  "total_elapsed_sec": 3102.5,
  "total_duration_sec": 3823.0,
  "progress_pct": 81.15,
  "playback_rate": 1.25,
  "sleep_timer_minutes": 30,
  "bookmarks": [
    {
      "id": "bm_1796592000000",
      "label": "🕒 Sleep Timer Started (30m)",
      "chapter_index": 2,
      "chapter_title": "Chapter 3",
      "position_sec": 412.5,
      "formatted_position": "6:52",
      "created_at": "2026-12-06 21:20:00"
    }
  ],
  "deleted_bookmark_ids": [],
  "updated_epoch": 1796592000.12
}
```

---

## 5. MyLibrary Backend Endpoints Used

| Endpoint | Method | Purpose |
| :--- | :--- | :--- |
| `/mylibrary/api/audiobook/?list=1&q=&sort=recent&page=1&per_page=150` | `GET` | Fast searchable/sortable list of all NAS audiobooks with `webdav_key`, `cover_url`, and merged `bookmark_state`. |
| `/mylibrary/api/audiobook/?item_id=<uuid>` | `GET` | Full audiobook detail: sorted chapters with durations & stream URLs, companion PDFs, and merged `bookmark_state`. |
| `/mylibrary/api/audiobook/stream/?item_id=<uuid>&chapter=<idx>` | `GET` | HTTP 206 Byte-Range audio streaming (`M4B`, `MP3`, `M4A`, `OGG`, `OPUS`, `FLAC`, `AAC`, `WAV`) for instant seeking. |
| `/mylibrary/api/audiobook/stream/?item_id=<uuid>&pdf=<idx>` | `GET` | Companion PDF booklet streaming/download. |
| `/mylibrary/opds/cover/<uuid>.jpg` | `GET` | Book cover image endpoint loaded by Coil. |
| `/mylibrary/api/audiobook/` | `POST` | `action`: `save_position`, `add_bookmark`, or `delete_bookmark` (updates `BookDB` + mirrors to `/webdav/Apps/Audiobooks/`). |
| `/mylibrary/api/audiobook/?app_update=1` | `GET` | Returns published `version.json` metadata (`versionCode`, `versionName`, `sizeBytes`, `builtAt`, `notes`, `apk_url`) for automatic in-app update checks. |
| `/mylibrary/api/audiobook/?app_apk=1` | `GET` | Streams `MyLibraryAudio.apk` (`application/vnd.android.package-archive`) for 1-tap in-app OTA installation. |

---

## 6. Build, Deployment & Local Windows Toolchain

The project is built with **Gradle 8.11.1**, **Android Gradle Plugin 8.7.3**, **Kotlin 2.0.21**, and **Android SDK 35** (`minSdk = 26`, `targetSdk = 35`, `Java 17`). All local build tools live under `%LOCALAPPDATA%\Android\` and are automated via [`android_audiobook_app/build_apk.ps1`](../android_audiobook_app/build_apk.ps1) and your global Antigravity **[Android Development](customization://android-dev)** profile (`~/.gemini/config/plugins/android-dev/`).

![Android Build and Device Deployment Pipeline](diagrams/android_build_deploy_pipeline.png)

### Rebuilding the Debug APK

```powershell
powershell -ExecutionPolicy Bypass -File c:\Users\oscar\Repo_Pers\notgithub\MyLibrary\android_audiobook_app\build_apk.ps1
```

- Output APK: `android_audiobook_app\app\build\outputs\apk\debug\app-debug.apk` (~19.7 MB)
- Auto-published OTA files: `U:\webdav\Apps\Audiobooks\MyLibraryAudio.apk` + `U:\webdav\Apps\Audiobooks\version.json` (written automatically by `build_apk.ps1`, reading `versionCode` / `versionName` directly from `app/build.gradle.kts`).
- Once `v1.2.0`+ is installed on your phone, future builds trigger an automatic **"Update Available — Download & Install"** prompt on startup (or via **Settings → Check for Updates Now**), downloading over LAN HTTP or External WebDAV and launching Android's 1-tap installer.

### Installing onto an Android Device

1. **Over Wi-Fi / WebDAV (no USB cable):**
   - Download `http://192.168.1.43:5005/common/webdav/Apps/Audiobooks/MyLibraryAudio.apk` on your phone and open it (allow *Install unknown apps* if prompted).
2. **Over USB (`adb`):**
   ```powershell
   & "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" devices
   & "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" install -r "c:\Users\oscar\Repo_Pers\notgithub\MyLibrary\android_audiobook_app\app\build\outputs\apk\debug\app-debug.apk"
   ```
3. **Inspecting Live Logs / Crashes (`adb logcat`):**
   ```powershell
   & "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" logcat -d | Select-String "AndroidRuntime|mylibrary|FATAL" | Select-Object -Last 50
   ```

### First-Time App Configuration
1. Open the **Settings** tab in **MyLibrary Audio**.
2. Verify pre-filled URLs:
   - **MyLibrary LAN URL:** `http://192.168.1.43:8080/mylibrary`
   - **WebDAV LAN Base URL:** `http://192.168.1.43:5005/common/webdav`
   - **WebDAV External Base URL:** `http://217.180.204.68:2005/common/webdav`
   - **Bookmark Subfolder Path:** `Apps/Audiobooks`
   - **WebDAV Username:** `jmbreckel`
3. Enter your **WebDAV Password** (intentionally never hardcoded in source control) and tap **Save & Test** to confirm `✓ Connected ... (HTTP 207)`.

---

## 7. Regenerating High-Resolution (x4) Diagrams

All diagram sources live in [`documentation/diagrams/`](diagrams/) as `.mmd` files alongside their x4 PNG renders. Whenever you edit any `.mmd` source, regenerate crisp **4x DPI** PNGs via Playwright + Mermaid v11:

```powershell
python documentation\generate_diagram_pngs.py --scale 4 --only android_app_architecture android_webdav_sync_flow android_playback_sleep_state android_downloads_pipeline android_build_deploy_pipeline
```
