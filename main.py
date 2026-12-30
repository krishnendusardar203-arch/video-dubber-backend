"""
Video Dubber AI — FastAPI Backend
JSON API compatible with Flutter client.
Supported: public video URLs (yt-dlp), STT (faster-whisper), translate (deep-translator),
TTS (edge-tts), mux (ffmpeg).
No DRM / login / paywall bypass.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import uuid
from enum import Enum
from pathlib import Path
from typing import Optional

import aiofiles
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

# ---------- paths ----------
BASE_DIR = Path(__file__).resolve().parent
TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"
TEMP_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)

# ---------- app ----------
app = FastAPI(
    title="Video Dubber AI",
    description="AI video dubbing backend (public sources only)",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------- in-memory job store (single-process; replace with Redis for production) ----------
jobs: dict[str, dict] = {}


class VoiceMode(str, Enum):
    preserve = "preserve"
    ai_voice = "ai_voice"


class Style(str, Enum):
    natural = "natural"
    cinematic = "cinematic"
    expressive = "expressive"


class Quality(str, Enum):
    original = "original"
    p360 = "360p"
    p480 = "480p"
    p720 = "720p"
    p1080 = "1080p"


class DubRequest(BaseModel):
    video_url: str = Field(..., description="Public HTTP/HTTPS video URL")
    target_language: str = Field(..., description="bn | hi | en | ...")
    voice_mode: VoiceMode = VoiceMode.preserve
    gender: Optional[str] = Field(None, description="male | female (only for ai_voice)")
    style: Style = Style.natural
    quality: Quality = Quality.original


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    progress: Optional[int] = None
    message: Optional[str] = None
    download_url: Optional[str] = None
    error: Optional[str] = None


# edge-tts voice map (free neural voices)
VOICE_MAP = {
    ("bn", "male"): "bn-BD-PradeepNeural",
    ("bn", "female"): "bn-BD-NabanitaNeural",
    ("hi", "male"): "hi-IN-MadhurNeural",
    ("hi", "female"): "hi-IN-SwaraNeural",
    ("en", "male"): "en-US-GuyNeural",
    ("en", "female"): "en-US-JennyNeural",
}

LANG_MAP = {
    "bn": "bn",
    "hi": "hi",
    "en": "en",
}


def _update_job(job_id: str, **kwargs):
    if job_id in jobs:
        jobs[job_id].update(kwargs)


def _run_cmd(cmd: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


async def process_dub_job(job_id: str, req: DubRequest):
    """Background pipeline: download → STT → translate → TTS → mux."""
    work = TEMP_DIR / job_id
    work.mkdir(exist_ok=True)
    video_path = work / "source_video"
    audio_path = work / "source_audio.wav"
    tts_audio = work / "dubbed.mp3"
    output_mp4 = OUTPUT_DIR / f"{job_id}.mp4"

    try:
        _update_job(job_id, status="processing", progress=5, message="ভিডিও ডাউনলোড শুরু...")

        fmt = "best"
        if req.quality == Quality.p360:
            fmt = "best[height<=360]"
        elif req.quality == Quality.p480:
            fmt = "best[height<=480]"
        elif req.quality == Quality.p720:
            fmt = "best[height<=720]"
        elif req.quality == Quality.p1080:
            fmt = "best[height<=1080]"

        dl_cmd = [
            "yt-dlp",
            "-f",
            fmt,
            "--no-playlist",
            "-o",
            str(video_path) + ".%(ext)s",
            "--max-filesize",
            "200M",
            req.video_url,
        ]
        proc = await asyncio.to_thread(_run_cmd, dl_cmd, 300)
        if proc.returncode != 0:
            raise RuntimeError(
                "ভিডিও ডাউনলোড ব্যর্থ। পাবলিক/অনুমোদিত সোর্স কি? "
                "DRM/login wall থাকলে কাজ করবে না।\n" + (proc.stderr or "")[-500:]
            )

        downloaded = list(work.glob("source_video.*"))
        if not downloaded:
            raise RuntimeError("ডাউনলোড করা ফাইল পাওয়া যায়নি।")
        video_file = downloaded[0]

        _update_job(job_id, progress=20, message="অডিও বের করা হচ্ছে...")

        extract = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_file),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(audio_path),
        ]
        proc = await asyncio.to_thread(_run_cmd, extract, 120)
        if proc.returncode != 0 or not audio_path.exists():
            raise RuntimeError("অডিও এক্সট্রাক্ট ব্যর্থ: " + (proc.stderr or "")[-300:])

        _update_job(job_id, progress=35, message="স্পিচ-টু-টেক্সট (Whisper)...")

        def run_whisper():
            from faster_whisper import WhisperModel

            model = WhisperModel("base", device="cpu", compute_type="int8")
            segments, info = model.transcribe(str(audio_path), beam_size=1)
            texts = [seg.text.strip() for seg in segments]
            return " ".join(texts), getattr(info, "language", None)

        transcript, detected_lang = await asyncio.to_thread(run_whisper)
        if not transcript.strip():
            raise RuntimeError("কোনো স্পিচ শনাক্ত হয়নি। নীরব ভিডিও বা খুব খারাপ অডিও হতে পারে।")

        _update_job(job_id, progress=55, message=f"অনুবাদ → {req.target_language}...")

        target = LANG_MAP.get(req.target_language, req.target_language)
        if detected_lang and str(detected_lang)[:2] == str(target)[:2]:
            translated = transcript
        else:

            def do_translate():
                from deep_translator import GoogleTranslator

                chunks = [transcript[i : i + 4500] for i in range(0, len(transcript), 4500)]
                out = []
                for c in chunks:
                    out.append(GoogleTranslator(source="auto", target=target).translate(c))
                return " ".join(out)

            translated = await asyncio.to_thread(do_translate)

        _update_job(job_id, progress=70, message="AI ভয়েস জেনারেট (edge-tts)...")

        # Note: true "preserve speaker voice" needs voice cloning (paid/consent).
        # Currently both modes use edge-tts; preserve mode keeps gender-neutral default.
        gender = (req.gender or "male").lower()
        if gender not in ("male", "female"):
            gender = "male"
        if req.voice_mode == VoiceMode.preserve:
            # no gender forced — still need a voice; use male as default for preserve demo
            gender = req.gender or "male"

        voice = VOICE_MAP.get((req.target_language, gender)) or VOICE_MAP.get(
            ("en", gender), "en-US-GuyNeural"
        )

        rate, pitch = "+0%", "+0Hz"
        if req.style == Style.cinematic:
            rate, pitch = "-5%", "-2Hz"
        elif req.style == Style.expressive:
            rate, pitch = "+8%", "+3Hz"

        tts_cmd = [
            "edge-tts",
            "--voice",
            voice,
            "--rate",
            rate,
            "--pitch",
            pitch,
            "--text",
            translated[:5000],
            "--write-media",
            str(tts_audio),
        ]
        proc = await asyncio.to_thread(_run_cmd, tts_cmd, 180)
        if proc.returncode != 0 or not tts_audio.exists():
            raise RuntimeError("TTS ব্যর্থ: " + (proc.stderr or "")[-300:])

        _update_job(job_id, progress=85, message="ভিডিও + নতুন অডিও মার্জ...")

        mux = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_file),
            "-i",
            str(tts_audio),
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-shortest",
            str(output_mp4),
        ]
        proc = await asyncio.to_thread(_run_cmd, mux, 180)
        if proc.returncode != 0 or not output_mp4.exists():
            raise RuntimeError("মার্জ ব্যর্থ: " + (proc.stderr or "")[-300:])

        # relative path — Flutter: backendBaseUrl + download_url
        _update_job(
            job_id,
            status="completed",
            progress=100,
            message="ডাবিং সম্পন্ন!",
            download_url=f"/download/{job_id}",
            error=None,
        )

    except Exception as e:
        _update_job(
            job_id,
            status="failed",
            progress=None,
            message=None,
            error=str(e)[:800],
        )
    finally:
        try:
            shutil.rmtree(work, ignore_errors=True)
        except Exception:
            pass


@app.get("/")
def root():
    return {
        "service": "Video Dubber AI",
        "status": "ok",
        "docs": "/docs",
        "endpoints": ["/dub-video/", "/job-status/{job_id}", "/download/{job_id}"],
    }


@app.post("/dub-video/", response_model=JobStatusResponse)
async def dub_video(req: DubRequest, background_tasks: BackgroundTasks):
    url = req.video_url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(status_code=400, detail="শুধু HTTP/HTTPS পাবলিক URL সাপোর্টেড।")

    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "job_id": job_id,
        "status": "accepted",
        "progress": 0,
        "message": "জব গ্রহণ করা হয়েছে। প্রসেসিং শুরু হবে।",
        "download_url": None,
        "error": None,
    }

    background_tasks.add_task(process_dub_job, job_id, req)

    return JobStatusResponse(
        job_id=job_id,
        status="accepted",
        progress=0,
        message="জব গ্রহণ করা হয়েছে। প্রসেসিং শুরু হয়েছে।",
        download_url=None,
    )


@app.get("/job-status/{job_id}", response_model=JobStatusResponse)
def job_status(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="জব পাওয়া যায়নি।")
    if job.get("status") == "completed" and not job.get("download_url"):
        job["download_url"] = f"/download/{job_id}"
    return JobStatusResponse(
        job_id=job_id,
        status=job.get("status", "unknown"),
        progress=job.get("progress"),
        message=job.get("message"),
        download_url=job.get("download_url"),
        error=job.get("error"),
    )


@app.get("/download/{job_id}")
def download(job_id: str):
    path = OUTPUT_DIR / f"{job_id}.mp4"
    if not path.exists():
        raise HTTPException(status_code=404, detail="ফাইল পাওয়া যায়নি বা এখনো তৈরি হয়নি।")
    return FileResponse(
        path,
        media_type="video/mp4",
        filename=f"dubbed_{job_id[:8]}.mp4",
    )
