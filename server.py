import os
import io
import re
import uuid
import json
import shutil
import tempfile
import subprocess
import edge_tts
import imageio_ffmpeg
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, FileResponse

app = FastAPI(title="galaxyteam51 TTS, Demucs & No-Watermark Video Downloader Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_ffmpeg_path() -> str:
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return ""


def is_demucs_installed() -> bool:
    return shutil.which("demucs") is not None and bool(get_ffmpeg_path())


def is_ytdlp_installed() -> bool:
    return shutil.which("yt-dlp") is not None


def extract_clean_url(raw_text: str) -> str:
    match = re.search(r"https?://[^\s\]\"'<>]+", raw_text or "")
    return match.group(0).strip() if match else (raw_text or "").strip()


@app.get("/")
async def serve_frontend():
    if os.path.exists("index.html"):
        return FileResponse("index.html", media_type="text/html")
    return {"status": "ok", "message": "galaxyteam51 Backend Server is running"}


@app.post("/tts")
async def generate_tts(
    text: str = Form(...),
    voice: str = Form("my-MM-ThihaNeural"),
    speed: int = Form(0),
    pitch: int = Form(0)
):
    clean_text = (text or "").strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="Text is empty")
    rate_str = f"{speed:+d}%"
    pitch_str = f"{pitch:+d}Hz"
    communicate = edge_tts.Communicate(clean_text, voice, rate=rate_str, pitch=pitch_str)
    audio_bytes = io.BytesIO()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio_bytes.write(chunk["data"])
    return Response(content=audio_bytes.getvalue(), media_type="audio/mpeg")


@app.post("/separate")
async def separate_vocals(audio: UploadFile = File(...)):
    if not is_demucs_installed():
        raise HTTPException(status_code=501, detail="Demucs or FFmpeg not installed")
    temp_dir = tempfile.mkdtemp(prefix="demucs_")
    try:
        in_path = os.path.join(temp_dir, f"{uuid.uuid4().hex}.wav")
        with open(in_path, "wb") as f:
            f.write(await audio.read())
        out_dir = os.path.join(temp_dir, "out")
        subprocess.run(
            ["demucs", "--two-stems=vocals", "-n", "htdemucs", "-o", out_dir, in_path],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        base_name = os.path.splitext(os.path.basename(in_path))[0]
        no_vocals = os.path.join(out_dir, "htdemucs", base_name, "no_vocals.wav")
        if not os.path.exists(no_vocals):
            raise HTTPException(status_code=500, detail="Demucs output missing")
        with open(no_vocals, "rb") as f:
            return Response(content=f.read(), media_type="audio/wav")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.get("/search_videos")
async def search_videos(q: str = "movie recap", limit: int = 8):
    if not is_ytdlp_installed():
        raise HTTPException(status_code=501, detail="yt-dlp is not installed on server")
    safe_limit = max(1, min(12, int(limit)))
    cmd = [
        "yt-dlp",
        f"ytsearch{safe_limit}:{q}",
        "--dump-json",
        "--flat-playlist",
        "--no-warnings",
        "--skip-download",
        "--extractor-args", "youtube:player_client=android,web"
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    results = []
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            info = json.loads(line)
            vid_id = info.get("id") or ""
            url = info.get("url") or info.get("webpage_url") or (f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "")
            thumb = info.get("thumbnail") or (info.get("thumbnails")[-1]["url"] if info.get("thumbnails") else "")
            dur = info.get("duration") or 0
            mins, secs = divmod(int(dur), 60)
            results.append({
                "id": vid_id,
                "title": info.get("title") or "Untitled Video",
                "url": url,
                "thumbnail": thumb,
                "duration": f"{mins:02d}:{secs:02d}" if dur else "Short",
                "uploader": info.get("uploader") or info.get("channel") or "Creator"
            })
        except Exception:
            continue
    return {"results": results}


@app.post("/download_video")
async def download_video(url: str = Form(...)):
    if not is_ytdlp_installed():
        raise HTTPException(status_code=501, detail="yt-dlp is not installed on server")
    clean_url = extract_clean_url(url)
    if not clean_url.startswith("http"):
        raise HTTPException(status_code=400, detail="Valid http/https video link not found")

    ffmpeg_exe = get_ffmpeg_path()
    temp_dir = tempfile.mkdtemp(prefix="ytdlp_")
    try:
        out_tpl = os.path.join(temp_dir, "video.%(ext)s")
        # Prioritize clean/no-watermark streams first across TikTok, Douyin, RedNote & YouTube
        fmt = (
            "b[format_id*=nowm]/b[format_id*=no_watermark]/b[format_id*=h264_540p_0]/"
            "bv*[ext=mp4][height<=1080]+ba[ext=m4a]/b[ext=mp4]/b"
            if ffmpeg_exe else
            "b[format_id*=nowm]/b[format_id*=no_watermark]/b[ext=mp4]/b"
        )
        cmd = [
            "yt-dlp",
            "-f", fmt,
            "--no-playlist",
            "--no-warnings",
            "--geo-bypass",
            "--extractor-args", "youtube:player_client=android,ios,web;tiktok:api_hostname=api22-normal-c-useast2a.tiktokv.com",
            "--user-agent", "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1",
            "-o", out_tpl,
            clean_url
        ]
        if ffmpeg_exe:
            cmd.extend(["--ffmpeg-location", ffmpeg_exe, "--merge-output-format", "mp4"])

        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        files = [os.path.join(temp_dir, f) for f in os.listdir(temp_dir) if os.path.isfile(os.path.join(temp_dir, f))]
        if not files:
            err_msg = (proc.stderr or proc.stdout or "Download failed").strip()[-240:]
            raise HTTPException(status_code=500, detail=f"Download failed: {err_msg}")
        mp4_path = files[0]
        with open(mp4_path, "rb") as f:
            return Response(content=f.read(), media_type="video/mp4")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.get("/health")
async def health_check():
    features = ["tts"]
    if is_demucs_installed():
        features.append("separate")
    if is_ytdlp_installed():
        features.append("ytdlp")
    if get_ffmpeg_path():
        features.append("ffmpeg")
    return {
        "status": "ok",
        "features": features
    }


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
