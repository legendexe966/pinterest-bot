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

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("BOT_TOKEN")
if not TOKEN:
    raise SystemExit("Set TELEGRAM_BOT_TOKEN in the panel's environment variables.")
MAX_SIZE = 50 * 1024 * 1024  # Telegram bot upload limit (50 MB)

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO
)
log = logging.getLogger("pinbot")

URL_RE = re.compile(
    r"https?://(?:[\w-]+\.)?(?:pinterest\.[a-z.]+|pin\.it)/\S+", re.IGNORECASE
)
ID_RE = re.compile(r"^\d{6,25}$")


HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}
PIN_ID_RE = re.compile(r"/pin/(?:[^/]*--)?(\d+)")
VIDEO_URL_RE = re.compile(
    r"https://v\d*\.pinimg\.com/videos/[^\"'\s<>]+?\.(?:mp4|m3u8)"
)


class NotAVideo(Exception):
    pass


def resolve_url(url: str) -> str:
    """Expand pin.it short links and clean the URL to .../pin/<id>/"""
    if "pin.it" in url.lower():
        try:
            r = requests.get(url, allow_redirects=True, timeout=20, headers=HEADERS)
            url = r.url
        except Exception as e:
            log.warning("Could not expand short link: %s", e)
    m = PIN_ID_RE.search(url)
    if m:
        return f"https://www.pinterest.com/pin/{m.group(1)}/"
    return url


def _save(video_url: str, path: str):
    with requests.get(video_url, headers=HEADERS, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1024 * 256):
                f.write(chunk)


def download_with_ytdlp(url: str, folder: str):
    opts = {
        "outtmpl": os.path.join(folder, "pinterest_%(id)s.%(ext)s"),
        "format": "best[ext=mp4][vcodec!=none][acodec!=none]/best[ext=mp4]/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "http_headers": HEADERS,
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


def download_from_page(url: str, folder: str):
    """Fallback: read the pin page and grab the direct .mp4 link."""
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    html = r.text.replace("\\u002F", "/").replace("\\/", "/")
    links = list(dict.fromkeys(VIDEO_URL_RE.findall(html)))
    if not links:
        raise NotAVideo("No video in this pin.")

    mp4s = [u for u in links if u.endswith(".mp4")]
    # Turn HLS playlists into the matching direct 720p mp4
    for u in links:
        if u.endswith(".m3u8") and "/hls/" in u:
            mp4s.append(u.replace("/hls/", "/720p/").replace(".m3u8", ".mp4"))

    def quality(u):
        for q, score in (("/720p/", 3), ("/expMp4/", 2), ("/480p/", 1)):
            if q in u:
                return score
        return 0

    mp4s.sort(key=quality, reverse=True)
    m = PIN_ID_RE.search(url)
    pin_id = m.group(1) if m else "video"
    path = os.path.join(folder, f"pinterest_{pin_id}.mp4")

    last_err = None
    for u in mp4s:
        try:
            _save(u, path)
            if os.path.getsize(path) > 10_000:
                return path, {"id": pin_id, "title": ""}
        except Exception as e:
            last_err = e
    raise RuntimeError(f"Found video links but none downloaded ({last_err})")


def download_video(url: str, folder: str):
    """Try yt-dlp first, then the direct page method."""
    try:
        return download_with_ytdlp(url, folder)
    except Exception as e:
        log.warning("yt-dlp failed (%s), trying page method", e)
    return download_from_page(url, folder)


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

    except NotAVideo:
        await status.edit_text("🖼 This pin is a photo, not a video. Send a video pin.")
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
