import asyncio
from dataclasses import dataclass, field
import shutil
import subprocess
import os
import re
import time
from pathlib import Path
import html
from pyrogram.enums import ParseMode
import logging

from aiohttp import web
from pyrogram import Client, filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import Message, ReplyParameters
import yt_dlp

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")
BOT_TOKEN = os.getenv("BOT_TOKEN")

DOWNLOAD_DIR = Path("downloads")
DOWNLOAD_DIR.mkdir(exist_ok=True)


@dataclass
class PendingJob:
    url: str
    thumb_path: Path | None = None
    thumb_url: str | None = None


@dataclass
class ActiveTask:
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    output_file: Path | None = None
    thumb_path: Path | None = None
    stage: str = "starting"


pending_jobs: dict[int, PendingJob] = {}
active_tasks: dict[int, ActiveTask] = {}

app = Client(
    "hls_downloader_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
)

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

def sanitize_filename(raw_name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]+', "_", raw_name.strip())
    cleaned = cleaned.strip(". ")
    if not cleaned:
        cleaned = "video"
    if not cleaned.lower().endswith(".mp4"):
        cleaned = f"{cleaned}.mp4"
    return cleaned


def is_image_url(text: str) -> bool:
    if not text.startswith(("http://", "https://")):
        return False
    clean_url = text.split("?", 1)[0].lower()
    return clean_url.endswith((".jpg", ".jpeg", ".png", ".webp"))


def format_bytes(num_bytes: float) -> str:
    if num_bytes <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB"]
    idx = 0
    val = float(num_bytes)
    while val >= 1024 and idx < len(units) - 1:
        val /= 1024
        idx += 1
    return f"{val:.1f} {units[idx]}"


def build_progress_bar(pct: float, width: int = 12) -> str:
    clamped = max(0.0, min(100.0, pct))
    filled = int(round((clamped / 100.0) * width))
    return "█" * filled + "░" * (width - filled)


async def safe_edit(msg: Message, text: str) -> None:
    try:
        await msg.edit_text(text)
    except MessageNotModified:
        pass
    except Exception:
        pass


async def resolve_thumbnail(
    job: PendingJob,
    user_id: int,
    cancel_event: asyncio.Event,
) -> Path | None:
    if cancel_event.is_set():
        return None

    if job.thumb_path and job.thumb_path.exists():
        return job.thumb_path

    if job.thumb_url:
        thumb_out = DOWNLOAD_DIR / f"{user_id}_thumb.jpg"
        ydl_opts = {
            "outtmpl": str(thumb_out.with_suffix("")),
            "quiet": True,
            "no_warnings": True,
            "skip_download": False,
        }
        # Direct HTTP download for image URLs
        import aiohttp

        async with aiohttp.ClientSession() as session:
            async with session.get(job.thumb_url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                resp.raise_for_status()
                content = await resp.read()
                if cancel_event.is_set():
                    return None
                thumb_out.write_bytes(content)
                return thumb_out

    return None


def download_hls_to_mp4(
    url: str,
    output_path: Path,
    cancel_event: asyncio.Event,
    on_progress,
) -> None:
    def progress_hook(d: dict) -> None:
        if cancel_event.is_set():
            raise yt_dlp.utils.DownloadError("Cancelled by user.")

        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            speed = d.get("speed") or 0
            eta = d.get("eta")
            pct = (downloaded / total * 100.0) if total > 0 else 0.0
            on_progress(
                f"Downloading video...\n"
                f"[{build_progress_bar(pct)}] {pct:.1f}%\n"
                f"Size: {format_bytes(downloaded)} / {format_bytes(total)}\n"
                f"Speed: {format_bytes(speed)}/s | ETA: {round(eta, 2) if eta is not None else '?'}s"
            )
        elif status == "finished":
            on_progress("Download complete. Merging segments into `.mp4`...")

    ydl_opts = {
        "outtmpl": str(output_path),
        "format": "bestvideo*+bestaudio/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "concurrent_fragment_downloads": 8,
        "progress_hooks": [progress_hook],
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

def get_video_duration_seconds(input_path: Path) -> float:
    ffprobe_bin = shutil.which("ffprobe") or "ffprobe"
    cmd = [
        ffprobe_bin,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(input_path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return max(0.0, float(res.stdout.strip()))
    except Exception:
        return 0.0


def compress_video_with_ffmpeg(
    input_path: Path,
    output_path: Path,
    cancel_event: asyncio.Event,
    on_progress,
    crf: int = 26,
    preset: str = "veryfast",
    audio_bitrate: str = "128k",
) -> None:
    """Compresses a video into a smaller, Telegram-friendly H.264/AAC MP4."""
    ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"
    duration = get_video_duration_seconds(input_path)

    cmd = [
        ffmpeg_bin,
        "-y",
        "-i", str(input_path),
        "-c:v", "libx264",
        "-crf", str(crf),
        "-preset", preset,
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", audio_bitrate,
        "-movflags", "+faststart",
        "-progress", "pipe:1",
        "-nostats",
        str(output_path),
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )

    try:
        if proc.stdout:
            for line in proc.stdout:
                if cancel_event.is_set():
                    proc.terminate()
                    proc.wait(timeout=5)
                    raise asyncio.CancelledError("Compression cancelled by user.")

                line = line.strip()
                if line.startswith("out_time_ms="):
                    try:
                        out_ms = int(line.split("=", 1)[1])
                        elapsed_sec = out_ms / 1_000_000.0
                        if duration > 0:
                            pct = min(100.0, (elapsed_sec / duration) * 100.0)
                            on_progress(
                                f"Compressing video (CRF {crf})...\n"
                                f"[{build_progress_bar(pct)}] {pct:.1f}%"
                            )
                        else:
                            on_progress(f"Compressing video... {elapsed_sec:.0f}s processed")
                    except ValueError:
                        pass

        return_code = proc.wait()
        if return_code != 0:
            raise RuntimeError(f"ffmpeg compression failed with exit code {return_code}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()

def format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or seconds == float("inf"):
        return "?s"
    secs = int(seconds)
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {rem}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins}m"
    
async def start_keepalive_server() -> None:
    async def health(request: web.Request) -> web.Response:
        return web.Response(text="OK")

    web_app = web.Application()
    web_app.router.add_get("/", health)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", 10000)
    await site.start()


@app.on_message(filters.private & filters.command("start"))
async def start_handler(client: Client, message: Message) -> None:
    await message.reply_text(
        "Send a video or `.m3u8` URL to start.\n"
        "Next, send the output filename.\n"
        "Optional: send a photo or image link for the thumbnail, or send `skip`.\n"
        "Use `/cancel` anytime to stop."
    )


@app.on_message(filters.private & filters.command("cancel"))
async def cancel_handler(client: Client, message: Message) -> None:
    if not message.from_user:
        return
    user_id = message.from_user.id
    cancelled_anything = False

    if user_id in active_tasks:
        active_tasks[user_id].cancel_event.set()
        cancelled_anything = True

    if user_id in pending_jobs:
        job = pending_jobs.pop(user_id)
        if job.thumb_path and job.thumb_path.exists():
            job.thumb_path.unlink(missing_ok=True)
        cancelled_anything = True

    if cancelled_anything:
        await message.reply_text("Cancelling process and cleaning up temporary files...")
    else:
        await message.reply_text("No active download or pending setup to cancel.")


@app.on_message(filters.private & filters.photo)
async def photo_handler(client: Client, message: Message) -> None:
    if not message.from_user or not message.photo:
        return
    user_id = message.from_user.id

    if user_id not in pending_jobs:
        await message.reply_text("Send a video/stream link first before setting a thumbnail.")
        return

    job = pending_jobs[user_id]
    thumb_file = DOWNLOAD_DIR / f"{user_id}_thumb.jpg"
    await message.download(file_name=str(thumb_file))
    job.thumb_path = thumb_file
    job.thumb_url = None

    await message.reply_text(
        "Thumbnail saved. Now reply with the output filename (or `/cancel` to abort)."
    )


@app.on_message(filters.private & filters.text)
async def message_handler(client: Client, message: Message) -> None:
    if not message.from_user or not message.text:
        return

    user_id = message.from_user.id
    text = message.text.strip()

    if user_id in active_tasks:
        await message.reply_text("A download/upload is already running. Send `/cancel` to stop it.")
        return

    # Pending job exists: handle thumbnail URL, 'skip', or filename
    if user_id in pending_jobs:
        job = pending_jobs[user_id]

        if is_image_url(text):
            job.thumb_url = text
            job.thumb_path = None
            await message.reply_text(
                "Thumbnail link saved. Now send the output filename (or `/cancel` to abort)."
            )
            return

        if text.lower() == "skip":
            job.thumb_path = None
            job.thumb_url = None
            await message.reply_text("Thumbnail skipped. Send the output filename.")
            return

        # Treat text as output filename and start download + upload
        pending_jobs.pop(user_id)
        filename = sanitize_filename(text)
        output_file = DOWNLOAD_DIR / f"{user_id}_{filename}"

        task = ActiveTask(output_file=output_file, thumb_path=job.thumb_path)
        active_tasks[user_id] = task

        status_msg = await message.reply_text(f"Preparing `{filename}`... (`/cancel` to stop)")
        loop = asyncio.get_running_loop()
        last_edit_time = 0.0

        def schedule_status_update(body: str, force: bool = False) -> None:
            nonlocal last_edit_time
            now = time.monotonic()
            if not force and (now - last_edit_time) < 2.5:
                return
            last_edit_time = now
            asyncio.run_coroutine_threadsafe(safe_edit(status_msg, body), loop)

        async def upload_progress_cb(current: int, total: int) -> None:
            if task.cancel_event.is_set():
                raise asyncio.CancelledError("Upload cancelled by user.")
            nonlocal last_edit_time
            now = time.monotonic()
            if (now - last_edit_time) < 2.5 and current < total:
                return
            last_edit_time = now
            pct = (current / total * 100.0) if total > 0 else 0.0
            await safe_edit(
                status_msg,
                f"Uploading `{filename}` to Telegram...\n"
                f"[{build_progress_bar(pct)}] {pct:.1f}%\n"
                f"Uploaded: {format_bytes(current)} / {format_bytes(total)}",
            )

        try:
            task.stage = "thumbnail"
            resolved_thumb = await resolve_thumbnail(job, user_id, task.cancel_event)
            task.thumb_path = resolved_thumb

            if task.cancel_event.is_set():
                await safe_edit(status_msg, "Process cancelled.")
                return

            task.stage = "downloading"
            await loop.run_in_executor(
                None,
                download_hls_to_mp4,
                job.url,
                output_file,
                task.cancel_event,
                schedule_status_update,
            )

            if task.cancel_event.is_set():
                await safe_edit(status_msg, "Download cancelled.")
                return

            final_file = output_file if output_file.exists() else output_file.with_suffix(".mp4")
            if not final_file.exists():
                await safe_edit(status_msg, "Download finished, but output file was not found.")
                return

            task.stage = "uploading"
            last_edit_time = 0.0
            await safe_edit(status_msg, f"Starting upload for `{filename}`...")

            send_kwargs = {
                "chat_id": message.chat.id,
                "video": str(final_file),
                "file_name": filename,
                "caption": f"<blockquote>{html.escape(Path(filename).stem)}</blockquote>",
                "parse_mode": ParseMode.HTML,
                "supports_streaming": True,
                "reply_parameters": ReplyParameters(message_id=message.id),
                "progress": upload_progress_cb,
            }
            if resolved_thumb and resolved_thumb.exists():
                send_kwargs["thumb"] = str(resolved_thumb)

            await client.send_video(**send_kwargs)
            await status_msg.delete()

        except asyncio.CancelledError:
            await safe_edit(status_msg, "Process cancelled.")
        except Exception as exc:
            if task.cancel_event.is_set():
                await safe_edit(status_msg, "Process cancelled.")
            else:
                await safe_edit(status_msg, f"Error: `{exc}`")
        finally:
            active_tasks.pop(user_id, None)
            for candidate in (output_file, output_file.with_suffix(".mp4"), resolved_thumb if "resolved_thumb" in locals() else None, job.thumb_path):
                if candidate and Path(candidate).exists():
                    Path(candidate).unlink(missing_ok=True)
        return

    # Step 1: Expecting a video/stream URL
    if text.startswith(("http://", "https://")):
        pending_jobs[user_id] = PendingJob(url=text)
        await message.reply_text(
            "Link received.\n"
            "1. Send the **filename** to download.\n"
            "2. Optional: send a **photo** or **image URL** to set a custom thumbnail (or `skip`).\n"
            "Send `/cancel` anytime to abort."
        )
    else:
        await message.reply_text("Please send a valid `http://` or `https://` video/stream link first.")


async def main() -> None:
    await start_keepalive_server()
    await app.start()
    print("Bot is running...")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())