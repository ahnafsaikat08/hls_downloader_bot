# 🎬 Telegram HLS Downloader Bot 🤖

A fast, lightweight, and feature-packed asynchronous Telegram bot built with **Pyrogram / Kurigram**, **`yt-dlp`**, and **`FFmpeg`**. Download `.m3u8` HLS streams or process directly uploaded videos with custom thumbnails, real-time progress bars, and full cancellation support! ✨

## 🚀 Features

* 🔗 **HLS (`.m3u8`) & Direct Video Downloading:** Fetches multi-segment streams via `yt-dlp` and merges them seamlessly into `.mp4`.

* 📤 **Direct Video Upload Support:** Send any video directly to the bot to rename, attach a custom thumbnail, and re-upload.

* 🖼️ **Custom Thumbnails:** Set a custom cover image by sending a photo directly in chat or pasting an image URL (`.jpg`, `.png`, `.webp`), or simply reply `skip`.

* 📊 **Live Progress Tracking:** Real-time progress bars for downloading and uploading to Telegram.

* 🛑 **Anytime Cancellation (`/cancel`):** Interrupt setup, downloading, or uploading at any stage with automatic cleanup of temporary files.

* 🌐 **Cloud-Ready Health Server:** Includes an `aiohttp` keep-alive HTTP endpoint for deployment on platforms like Render, Railway, or VPS containers.

## 💬 Usage Guide

1. Send `/start` to the bot.

2. Paste an `.m3u8` stream URL or direct video link.

3. *(Optional)* Send a **photo** or paste an **image URL** for the thumbnail, or type `skip`.

4. Send your desired **output file name** (e.g., `Physics Lecture 01`).

5. Watch live download and upload progress bars until the final video arrives! 🎉

### 3️⃣ Bot Commands

* `/start` — Show instructions and welcome message 👋

* `/cancel` — Cancel the current setup, download, or upload and delete temporary files 🛑

## Notes

* **Temporary Disk Cleanup:** All downloaded videos and thumbnails are automatically deleted from `downloads/` after completion or cancellation. 🧹