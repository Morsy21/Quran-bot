"""Local-first web dashboard for creating Quran videos and delivering them to Telegram."""
import asyncio
import json
import os
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from bot import RECITERS, SURAHS, WORK, create_video

ROOT = Path(__file__).parent
from dotenv import load_dotenv
load_dotenv(ROOT / ".env")
OUT = ROOT / "outputs"
OUT.mkdir(exist_ok=True)
DB = ROOT / "quran_jobs.sqlite3"
app = FastAPI(title="Quran Video Studio")


def connect():
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, surah INTEGER NOT NULL, reciter TEXT NOT NULL,
            verses INTEGER NOT NULL, status TEXT NOT NULL, video TEXT,
            sent INTEGER NOT NULL DEFAULT 0, error TEXT, created TEXT NOT NULL
        )""")


init_db()


class NewJob(BaseModel):
    surah: int
    reciter: str
    verses: int = Field(ge=3, le=5)


@app.get("/", response_class=HTMLResponse)
def home():
    return (ROOT / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/api/catalog")
def catalog():
    return {
        "surahs": [{"number": n, "name": name, "ayahs": total} for n, (name, total) in SURAHS.items()],
        "reciters": [{"id": key, "name": value[0]} for key, value in RECITERS.items()],
        "telegram_ready": bool(os.getenv("BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")),
    }


@app.get("/api/jobs")
def jobs():
    with connect() as db:
        rows = db.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 30").fetchall()
    return [job_dict(row) for row in rows]


def job_dict(row):
    return {"id": row["id"], "surah": row["surah"], "reciter": row["reciter"],
            "verses": row["verses"], "status": row["status"], "sent": bool(row["sent"]),
            "error": row["error"], "created": row["created"],
            "video_url": f"/videos/{row['id']}" if row["video"] and Path(row["video"]).exists() else None}


@app.post("/api/jobs", status_code=202)
def create_job(payload: NewJob, background: BackgroundTasks):
    if payload.surah not in SURAHS or payload.reciter not in RECITERS:
        raise HTTPException(400, "اختيار غير صالح")
    if payload.verses > min(5, SURAHS[payload.surah][1]):
        raise HTTPException(400, "عدد الآيات أكبر من عدد آيات السورة")
    jid = uuid.uuid4().hex
    created = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        db.execute("INSERT INTO jobs(id,surah,reciter,verses,status,created) VALUES(?,?,?,?,?,?)",
                   (jid, payload.surah, payload.reciter, payload.verses, "queued", created))
    background.add_task(render_job, jid, payload.surah, payload.reciter, payload.verses)
    return {"id": jid, "status": "queued"}


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    with connect() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row:
        raise HTTPException(404, "المهمة غير موجودة")
    return job_dict(row)


@app.get("/videos/{jid}")
def get_video(jid: str):
    with connect() as db:
        row = db.execute("SELECT video FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row or not row["video"] or not Path(row["video"]).exists():
        raise HTTPException(404, "الفيديو غير جاهز")
    return FileResponse(row["video"], media_type="video/mp4", filename=f"quran-{jid[:8]}.mp4")


def render_job(jid: str, surah: int, reciter: str, verses: int):
    with connect() as db:
        db.execute("UPDATE jobs SET status='rendering' WHERE id=?", (jid,))
    path = None
    try:
        path = create_video(surah, verses, reciter)
        dest = OUT / f"{jid}.mp4"
        shutil.move(str(path), dest)
        sent = False
        delivery_error = None
        token, chat_id = os.getenv("BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
        if token and chat_id:
            try:
                from telegram import Bot
                async def deliver():
                    async with Bot(token=token) as bot:
                        with dest.open("rb") as media:
                            await bot.send_video(chat_id=chat_id, video=media,
                                                 caption=f"🕌 سورة {SURAHS[surah][0]} · {RECITERS[reciter][0]} · {verses} آيات",
                                                 supports_streaming=True, read_timeout=180, write_timeout=180)
                asyncio.run(deliver())
                sent = True
            except Exception as exc:
                delivery_error = f"الفيديو جاهز لكن تعذر إرساله إلى تيليجرام: {exc}"[:500]
        with connect() as db:
            db.execute("UPDATE jobs SET status='done', video=?, sent=?, error=? WHERE id=?",
                       (str(dest), int(sent), delivery_error, jid))
    except Exception as exc:
        if path and Path(path).exists():
            Path(path).unlink(missing_ok=True)
        with connect() as db:
            db.execute("UPDATE jobs SET status='failed', error=? WHERE id=?", (str(exc)[:500], jid))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("webapp:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=False)
