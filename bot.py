"""Telegram bot for short Quran recitation videos."""
import asyncio
import getpass
import logging
import os
from pathlib import Path
from urllib.request import Request, urlopen

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
)

ROOT = Path(__file__).parent
WORK = ROOT / "work"
WORK.mkdir(exist_ok=True)

# Keep the first release intentionally small: short surahs with familiar reciters.
SURAHS = {
    1: ("الفاتحة", 7), 103: ("العصر", 3), 108: ("الكوثر", 3),
    109: ("الكافرون", 6), 112: ("الإخلاص", 4), 113: ("الفلق", 5),
    114: ("الناس", 6),
}
RECITERS = {
    "alafasy": ("مشاري العفاسي", "Alafasy_128kbps"),
    "husary": ("محمود خليل الحصري", "Husary_128kbps"),
}
MAX_VERSES = 5
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("quran-video-bot")


def keyboard(rows):
    return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data) for label, data in row] for row in rows])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "🕌 أهلاً بك! هنعمل فيديو قصير للتلاوة بخلفية متحركة هادئة، والآيات تظهر واحدة واحدة.\n\nاختار السورة:",
        reply_markup=keyboard([[(f"{name} ({number})", f"surah:{number}")] for number, (name, _) in SURAHS.items()]),
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("تم الإلغاء. ابدأ من جديد بـ /start")


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data
    if data.startswith("surah:"):
        number = int(data.split(":")[1])
        context.user_data["surah"] = number
        rows = [[(name, f"reciter:{key}")] for key, (name, _) in RECITERS.items()]
        await q.edit_message_text(f"اختر القارئ لسورة {SURAHS[number][0]}:", reply_markup=keyboard(rows))
    elif data.startswith("reciter:"):
        key = data.split(":")[1]
        context.user_data["reciter"] = key
        n = context.user_data["surah"]
        count = min(MAX_VERSES, SURAHS[n][1])
        context.user_data["count"] = count
        rows = [[(f"أول {i} آيات", f"count:{i}")] for i in range(3, count + 1)]
        # Very short surahs still offer their complete recitation.
        if count < 3:
            rows = [[(f"كل السورة ({count} آيات)", f"count:{count}")]]
        await q.edit_message_text(
            f"{SURAHS[n][0]} — {RECITERS[key][0]}\nاختار طول المقطع (من أول السورة):",
            reply_markup=keyboard(rows),
        )
    elif data.startswith("count:"):
        count = int(data.split(":")[1])
        context.user_data["count"] = count
        await q.edit_message_text(
            f"تمام! هجهز أول {count} آيات من سورة {SURAHS[context.user_data['surah']][0]} بصوت {RECITERS[context.user_data['reciter']][0]}.\n⏳ جاري تجهيز الفيديو..."
        )
        try:
            path = await asyncio.to_thread(
                create_video, context.user_data["surah"], count, context.user_data["reciter"]
            )
            with open(path, "rb") as video:
                await q.message.reply_video(
                    video=video, caption="✨ الفيديو جاهز — لعمل فيديو آخر أرسل /start",
                    supports_streaming=True, read_timeout=180, write_timeout=180,
                )
        except Exception:
            log.exception("Video generation failed")
            await q.message.reply_text("حصلت مشكلة أثناء تجهيز الفيديو. جرّب تاني بعد شوية بـ /start")
        finally:
            context.user_data.clear()
            if "path" in locals() and path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass
            for f in WORK.glob(f"{q.from_user.id}_*"):
                try:
                    f.unlink()
                except OSError:
                    pass


def fetch_bytes(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "QuranVideoBot/1.0"})
    with urlopen(request, timeout=30) as response:
        return response.read()


def verse_texts(surah: int, count: int):
    import json
    data = json.loads(fetch_bytes(f"https://api.alquran.cloud/v1/surah/{surah}/quran-uthmani"))
    if data.get("code") != 200:
        raise RuntimeError("Could not retrieve Quran text")
    return [verse["text"] for verse in data["data"]["ayahs"][:count]]


def make_verse_card(text: str, index: int, output: Path):
    from PIL import Image, ImageDraw, ImageFont
    import arabic_reshaper
    from bidi.algorithm import get_display

    width, height = 720, 1280
    # An original, subdued geometric backdrop: no external image/API dependency.
    im = Image.new("RGB", (width, height), (13, 31, 34))
    pix = im.load()
    for y in range(height):
        shade = int(19 * y / height)
        for x in range(width):
            pix[x, y] = (11 + shade // 3, 30 + shade, 34 + shade)
    draw = ImageDraw.Draw(im, "RGBA")
    for radius in range(180, 920, 95):
        draw.arc((360-radius, 500-radius, 360+radius, 500+radius), 0, 360, fill=(196, 165, 94, 28), width=2)
    draw.rectangle((30, 30, width-30, height-30), outline=(199, 174, 111, 125), width=2)
    draw.rectangle((48, 48, width-48, height-48), outline=(199, 174, 111, 55), width=1)
    draw.rounded_rectangle((62, 430, width-62, 870), radius=28, fill=(3, 13, 15, 170), outline=(203, 178, 116, 90), width=2)
    font_path = next((p for p in ["Amiri-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSerif.ttf"] if Path(p).exists()), None)
    font = ImageFont.truetype(font_path, 43) if font_path else ImageFont.load_default()
    shaped = get_display(arabic_reshaper.reshape(text))
    # Wrap against actual rendered width so long ayat remain inside the card.
    words, lines, line = shaped.split(), [], ""
    for word in words:
        candidate = f"{line} {word}".strip()
        if draw.textbbox((0, 0), candidate, font=font)[2] > width - 150 and line:
            lines.append(line); line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    line_height = 72
    y = 650 - len(lines) * line_height // 2
    for line in lines:
        box = draw.textbbox((0, 0), line, font=font)
        draw.text(((width - (box[2]-box[0])) // 2, y), line, font=font, fill=(255, 248, 222, 255))
        y += line_height
    label_font = ImageFont.truetype(font_path, 25) if font_path else ImageFont.load_default()
    label = get_display(arabic_reshaper.reshape(f"الآية {index}"))
    box = draw.textbbox((0, 0), label, font=label_font)
    draw.text(((width-box[2]+box[0])//2, 915), label, font=label_font, fill=(220, 194, 128, 255))
    im.save(output, quality=93)


def create_video(surah: int, count: int, reciter: str) -> Path:
    import imageio_ffmpeg
    from moviepy.editor import AudioFileClip, ImageClip, concatenate_videoclips
    from moviepy.config import change_settings
    change_settings({"FFMPEG_BINARY": imageio_ffmpeg.get_ffmpeg_exe()})
    user_id = __import__("threading").current_thread().name
    # Work files use a unique name to avoid collisions between concurrent requests.
    import uuid
    tag = uuid.uuid4().hex[:10]
    texts = verse_texts(surah, count)
    audio_clips, video_clips = [], []
    reciter_dir = RECITERS[reciter][1]
    try:
        for i, text in enumerate(texts, 1):
            name = f"{surah:03d}{i:03d}.mp3"
            audio_path = WORK / f"{tag}_{i}.mp3"
            card_path = WORK / f"{tag}_{i}.jpg"
            audio_path.write_bytes(fetch_bytes(f"https://everyayah.com/data/{reciter_dir}/{name}"))
            make_verse_card(text, i, card_path)
            audio = AudioFileClip(str(audio_path))
            audio_clips.append(audio)
            # Tiny, slow zoom keeps the backdrop alive without distracting from reading.
            still = ImageClip(str(card_path)).set_duration(audio.duration)
            moving = still.resize(lambda t: 1.0 + 0.018 * t / max(audio.duration, 0.01)).crop(
                x_center=360, y_center=640, width=720, height=1280
            ).set_audio(audio)
            video_clips.append(moving)
        final = concatenate_videoclips(video_clips, method="compose")
        out = WORK / f"video_{tag}.mp4"
        final.write_videofile(str(out), fps=24, codec="libx264", audio_codec="aac", bitrate="1800k", logger=None)
        final.close()
        return out
    finally:
        for clip in video_clips:
            try: clip.close()
            except Exception: pass
        for clip in audio_clips:
            try: clip.close()
            except Exception: pass
        for p in WORK.glob(f"{tag}_*"):
            try: p.unlink()
            except OSError: pass


def main():
    token = os.environ.get("BOT_TOKEN")
    if not token:
        token = getpass.getpass("Telegram bot token (input hidden): ").strip()
    if not token:
        raise RuntimeError("A Telegram bot token is required")
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CallbackQueryHandler(callbacks))
    log.info("Quran video bot started")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
