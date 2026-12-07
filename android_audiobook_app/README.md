# MyLibrary Audio — Android Audiobook Player

Native Android (**Kotlin + Jetpack Compose + AndroidX Media3 ExoPlayer**) companion app for **MyLibrary** that plays both **NAS-streamed audiobooks** and **local / offline Downloads** with the **exact same controls**, **sleep timer**, and **two-way WebDAV bookmark sync** (`U:\webdav\Apps\Audiobooks`).

## Features
- **Identical Unified Controls (Streaming & Downloads):**
  - `⏮` Prev Chapter (restarts chapter if >10s in), `-30s`, `-15s`, `▶/⏸` Play/Pause, `+15s`, `+30s`, `⏭` Next Chapter, chapter scrubber, overall book `%` progress.
  - Playback speed (`0.75x`, `0.9x`, `1.0x`, `1.15x`, `1.25x`, `1.5x`, `1.75x`, `2.0x`).
  - Background foreground `MediaSessionService` with lock-screen, notification, Bluetooth/headset controls, and headphone-unplug auto-pause.
  - Chapters drawer + Companion PDF booklets.
- **Sleep Timer ("Play for X Minutes"):**
  - Presets `15m`, `30m`, `45m`, `60m`, `90m`, `End of Chapter`, and custom minutes (`1–480`), plus `+10m` extend & Cancel.
  - Smooth 10-second volume fade-out before pausing.
  - Automatically drops `🕒 Sleep Timer Started` and `💤 Sleep Timer Stopped` bookmark pins.
- **Downloads & Local Files:**
  - Download any MyLibrary audiobook (all chapters + cover + companion PDFs) for offline listening.
  - Play existing `.m4b`, `.mp3`, `.m4a`, `.opus`, `.ogg`, `.flac`, `.aac`, `.wav` audiobooks directly from Android's `Downloads` folder or any user-picked folder via Storage Access Framework.
- **Two-Way WebDAV Bookmark Sync (`U:\webdav\Apps\Audiobooks`):**
  - Syncs JSON bookmark & position files to `<WebDAV>/Apps/Audiobooks/<book_slug>.json`.
  - Automatic **LAN-first (`http://192.168.1.43:5005/common/webdav`) → External (`http://217.180.204.68:2005/common/webdav`)** failover.
  - Offline-first local cache with automatic merge (newest timestamp wins position; bookmark pins union-merge).
  - Mirrored automatically by MyLibrary's backend (`catalog/opds.py`), so MyLibrary Web Player, Android Streaming, and Android Downloads share the same positions & pins.

## First-Time Setup in App
1. Open the **Settings** tab.
2. Enter your **WebDAV Password** (LAN `http://192.168.1.43:5005/common/webdav`, External `http://217.180.204.68:2005/common/webdav`, Subpath `Apps/Audiobooks`, and Username `jmbreckel` are pre-filled).
3. Tap **Save & Test** to verify `207 Multi-Status` connectivity.

## Building the APK
### Option A: Android Studio (Windows)
1. Open `android_audiobook_app/` in **Android Studio**.
2. Wait for Gradle Sync, then click **Build → Build Bundle(s) / APK(s) → Build APK(s)**.
3. Install `app/build/outputs/apk/debug/app-debug.apk` on your Android device (or click **Run** with USB Debugging enabled).

### Option B: Command Line (with JDK 17 + Android SDK / Android CLI plugin)
```powershell
cd android_audiobook_app
gradle assembleDebug
```
The installable APK is written to `app/build/outputs/apk/debug/app-debug.apk`.
