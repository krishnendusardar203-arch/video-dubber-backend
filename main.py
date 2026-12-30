import os
import uuid
import asyncio
import subprocess
from fastapi import FastAPI, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
import yt_dlp
import speech_recognition as sr
from deep_translator import GoogleTranslator
import edge_tts

app = FastAPI()
JOBS = {}
OUTPUT_DIR = "/tmp/dubbed_videos"
os.makedirs(OUTPUT_DIR, exist_ok=True)

class DubRequest(BaseModel):
    video_url: str
    voice_gender: str = "female"
    dubbing_mode: str = "normal"
    target_language: str = "bn"

@app.get("/")
def home():
    return {"status": "ok", "message": "Lightweight Video Dubber Backend Running"}

@app.post("/dub-video/")
async def start_dubbing(req: DubRequest, background_tasks: BackgroundTasks):
    job_id = str(uuid.uuid4())
    JOBS[job_id] = {"status": "processing", "progress": 10, "current_step": "ভিডিও ডাউনলোড শুরু হচ্ছে..."}
    background_tasks.add_task(process_video, job_id, req.video_url, req.voice_gender, req.target_language)
    return {"job_id": job_id}

@app.get("/job-status/{job_id}")
def get_status(job_id: str):
    if job_id not in JOBS:
        raise HTTPException(status_code=404, detail="Job not found")
    return JOBS[job_id]

@app.get("/download/{job_id}")
def download_video(job_id: str):
    job = JOBS.get(job_id)
    if not job or job["status"] != "completed":
        raise HTTPException(status_code=400, detail="Video not ready")
    return FileResponse(job["output_file"], media_type="video/mp4", filename=f"dubbed_{job_id}.mp4")

async def process_video(job_id: str, url: str, gender: str, target_lang: str):
    video_path = f"{OUTPUT_DIR}/{job_id}_orig.mp4"
    wav_path = f"{OUTPUT_DIR}/{job_id}_audio.wav"
    tts_path = f"{OUTPUT_DIR}/{job_id}_tts.mp3"
    final_path = f"{OUTPUT_DIR}/{job_id}_final.mp4"

    try:
        # 1. Download video
        JOBS[job_id].update({"progress": 20, "current_step": "ভিডিও ডাউনলোড হচ্ছে..."})
        ydl_opts = {
            'format': 'best[ext=mp4][height<=480]/best[ext=mp4]/best',
            'outtmpl': video_path,
            'quiet': True,
            'no_warnings': True,
        }
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])

        # 2. Extract audio (16kHz mono wav for low RAM)
        JOBS[job_id].update({"progress": 40, "current_step": "অডিও আলাদা করা হচ্ছে..."})
        subprocess.run(["ffmpeg", "-y", "-i", video_path, "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", wav_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        # 3. Speech to Text (Chunked every 25s to keep RAM ultra low)
        JOBS[job_id].update({"progress": 60, "current_step": "কথাগুলো টেক্সটে রূপান্তর হচ্ছে..."})
        recognizer = sr.Recognizer()
        full_text = []
        with sr.AudioFile(wav_path) as source:
            while True:
                audio_chunk = recognizer.record(source, duration=25)
                if len(audio_chunk.frame_data) == 0:
                    break
                try:
                    text = recognizer.recognize_google(audio_chunk)
                    full_text.append(text)
                except Exception:
                    pass

        extracted_text = " ".join(full_text).strip()
        if not extracted_text:
            raise Exception("ভিডিওতে কোনো স্পষ্ট কথা পাওয়া যায়নি।")

        # 4. Translate to Bengali
        JOBS[job_id].update({"progress": 75, "current_step": "বাংলায় অনুবাদ করা হচ্ছে..."})
        translated_text = GoogleTranslator(source='auto', target=target_lang).translate(extracted_text[:4500])

        # 5. Generate Bengali TTS Voice
        JOBS[job_id].update({"progress": 85, "current_step": "বাংলা ভয়েস তৈরি হচ্ছে..."})
        voice = "bn-BD-NabanitaNeural" if gender == "female" else "bn-BD-PradeepNeural"
        communicate = edge_tts.Communicate(translated_text, voice)
        await communicate.save(tts_path)

        # 6. Merge new audio with original video
        JOBS[job_id].update({"progress": 92, "current_step": "ভিডিওর সাথে বাংলা ভয়েস যুক্ত হচ্ছে..."})
        subprocess.run(["ffmpeg", "-y", "-i", video_path, "-i", tts_path, "-c:v", "copy", "-map", "0:v:0", "-map", "1:a:0", "-shortest", final_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        JOBS[job_id].update({"status": "completed", "progress": 100, "current_step": "সম্পন্ন!", "output_file": final_path})

    except Exception as e:
        JOBS[job_id].update({"status": "failed", "error": str(e)})
