# Video Dubber AI — Backend (FastAPI)

Flutter ক্লায়েন্টের সাথে JSON API compatible।

## API

| Method | Path | বর্ণনা |
|--------|------|--------|
| GET | `/` | সার্ভিস স্ট্যাটাস |
| POST | `/dub-video/` | নতুন ডাবিং জব |
| GET | `/job-status/{job_id}` | অগ্রগতি / ফলাফল |
| GET | `/download/{job_id}` | সম্পন্ন MP4 ডাউনলোড |

### POST /dub-video/ body

```json
{
  "video_url": "https://...",
  "target_language": "bn",
  "voice_mode": "preserve",
  "gender": "male",
  "style": "natural",
  "quality": "original"
}
```

- `voice_mode`: `preserve` | `ai_voice`
- `gender`: `male` | `female` (ai_voice মোডে)
- `style`: `natural` | `cinematic` | `expressive`
- `quality`: `original` | `360p` | `480p` | `720p` | `1080p`

## লোকাল চালানো

প্রয়োজন: Python 3.10+, ffmpeg, ইন্টারনেট

```bash
cd VideoDubberAI_Backend
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 7860 --reload
```

Browser: http://127.0.0.1:7860/docs

## Docker

```bash
docker build -t video-dubber-ai .
docker run -p 7860:7860 video-dubber-ai
```

## Hugging Face Spaces

1. নতুন Space → Docker
2. এই ফোল্ডারের ফাইল আপলোড (main.py, requirements.txt, Dockerfile)
3. Space URL অ্যাপে Backend URL হিসেবে বসান

## সীমাবদ্ধতা (সত্যি)

- **preserve voice mode**: এখনো আসল স্পিকার ভয়েস ক্লোনিং নয় (edge-tts ব্যবহার)। আসল cloning-এ paid API + সম্মতি লাগে।
- Speaker diarization: এখনো নেই (একটি ভয়েস)।
- CPU-only Whisper `base` — ধীর, ছোট মডেল।
- Free hosting-এ timeout / RAM limit থাকতে পারে।
- yt-dlp শুধু পাবলিক সোর্স; DRM/login বাইপাস হয় না।
- কোনো পেমেন্ট গেটওয়ে নেই।

## খরচ

বর্তমান স্ট্যাক (faster-whisper + edge-tts + deep-translator + yt-dlp) **ফ্রি** টিয়ার/লোকালে চলে।  
কোনো পেইড API বাধ্যতামূলক করা হয়নি। ভবিষ্যতে voice cloning বা GPU চাইলে আগে খরচ জানিয়ে অনুমতি নেওয়া হবে।
