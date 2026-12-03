#!/usr/bin/env python3
"""
Pinterest Video Downloader - Telegram Bot (FPS.ms version)

Send the bot a Pinterest link (pinterest.com/pin/..., pin.it/...)
or just a numeric Pin ID, and it replies with the video as a file.

The bot token is read from the BOT_TOKEN environment variable
(set it in the FPS.ms panel -> Environment tab).
"""

import os
import re
import asyncio
import logging
import tempfile

import requests
import yt_dlp
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

TOKEN = os.environ["BOT_TOKEN"]
MAX_SIZE = 50 * 1024 * 1024  # Telegram bot upload limit (50 MB)

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO
)
log = logging.getLogger("pinbot")

URL_RE = re.compile(
    r"https?://(?:[\w-]+\.)?(?:pinterest\.[a-z.]+|pin\.it)/\S+", re.IGNORECASE
)
ID_RE = re.compile(r"^\d{6,25}$")


def resolve_url(url: str) -> str:
    """Expand pin.it short links to the full Pinterest URL."""
    if "pin.it" in url.lower():
        try:
            r = requests.get(
                url,
                allow_redirects=True,
                timeout=20,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            return r.url.split("?")[0]
        except Exception as e:
            log.warning("Could not expand short link: %s", e)
    return url


def download_video(url: str, folder: str):
    """Download the video with yt-dlp (no ffmpeg needed). Returns (file_path, info)."""
    opts = {
        "outtmpl": os.path.join(folder, "pinterest_%(id)s.%(ext)s"),
        "format": "best[ext=mp4]/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = ydl.prepare_filename(info)
        if not os.path.exists(path):
            base = os.path.splitext(path)[0]
            for ext in (".mp4", ".mkv", ".webm", ".ts"):
                if os.path.exists(base + ext):
                    path = base + ext
                    break
        return path, info


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Send me a Pinterest video link or Pin ID and I'll send the video as a file.\n\n"
        "Examples:\n"
        "• https://www.pinterest.com/pin/1234567890/\n"
        "• https://pin.it/AbCdEf\n"
        "• 1234567890"
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()

    match = URL_RE.search(text)
    if match:
        url = match.group(0)
    elif ID_RE.match(text):
        url = f"https://www.pinterest.com/pin/{text}/"
    else:
        await update.message.reply_text("❌ Please send a valid Pinterest link or Pin ID.")
        return

    status = await update.message.reply_text("⏳ Downloading...")

    try:
        url = await asyncio.to_thread(resolve_url, url)
        with tempfile.TemporaryDirectory() as tmp:
            path, info = await asyncio.to_thread(download_video, url, tmp)

            if not path or not os.path.exists(path):
                raise RuntimeError("No video found in this pin.")

            size = os.path.getsize(path)
            if size > MAX_SIZE:
                await status.edit_text(
                    f"⚠️ Video is {size / 1024 / 1024:.1f} MB — Telegram bots can only send up to 50 MB."
                )
                return

            await status.edit_text("📤 Uploading...")
            pin_id = info.get("id", "unknown")
            title = (info.get("title") or "").strip()
            caption = f"📌 Pin ID: {pin_id}"
            if title:
                caption += f"\n{title[:200]}"

            with open(path, "rb") as f:
                await update.message.reply_document(
                    document=f,
                    filename=os.path.basename(path),
                    caption=caption,
                    read_timeout=300,
                    write_timeout=300,
                )
            await status.delete()

    except yt_dlp.utils.DownloadError as e:
        log.error("Download error: %s", e)
        await status.edit_text("❌ Couldn't download. Make sure the pin is a public video.")
    except Exception as e:
        log.exception("Error")
        await status.edit_text(f"❌ Error: {e}")


def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    print("Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
