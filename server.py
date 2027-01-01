import os
import re
import json
import shutil
import tempfile
import subprocess
import urllib.parse
import urllib.request
from fastapi import FastAPI, Form, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, FileResponse
from pydantic import BaseModel
import edge_tts

app = FastAPI(title="galaxyteam51 Studio Server")


class AiGenerateRequest(BaseModel):
    api_key: str = ""
    model: str
    payload: dict


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_ffmpeg_path():
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def is_ytdlp_installed():
    return shutil.which("yt-dlp") is not None


def is_demucs_installed():
    return shutil.which("demucs") is not None


def extract_clean_url(raw: str) -> str:
    m = re.search(r"https?://[^\s\]\"'<>]+", str(raw or ""))
    return m.group(0).strip() if m else str(raw or "").strip()


def _openai_messages_from_gemini(payload: dict) -> list:
    messages = []
    for content in payload.get("contents", []):
        role = "assistant" if content.get("role") == "model" else "user"
        parts = content.get("parts", [])
        text_parts = []
        multimodal_parts = []
        for part in parts:
            text = part.get("text")
            if isinstance(text, str):
                text_parts.append(text)
                multimodal_parts.append({"type": "text", "text": text})
                continue
            image = part.get("inline_data") or part.get("inlineData")
            if isinstance(image, dict) and image.get("data"):
                mime_type = image.get("mime_type") or image.get("mimeType") or "image/jpeg"
                multimodal_parts.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{image['data']}"},
                })
        if multimodal_parts:
            messages.append({
                "role": role,
                "content": multimodal_parts if any(p["type"] == "image_url" for p in multimodal_parts) else "\n".join(text_parts),
            })
    return messages


def _gemini_response_from_openai(response_data: dict) -> dict:
    choices = response_data.get("choices") or []
    if not choices:
        raise HTTPException(status_code=502, detail="Agent Router returned no choices")
    message = choices[0].get("message") or {}
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    if not isinstance(content, str):
        raise HTTPException(status_code=502, detail="Agent Router returned an unsupported response")
    return {"candidates": [{"content": {"parts": [{"text": content}]}}]}


@app.post("/ai/generate")
async def generate_ai(request: AiGenerateRequest):
    api_key = request.api_key.strip() or os.getenv("OPENAI_API_KEY", "").strip()
    if api_key.startswith("AIza"):
        provider = "Google Gemini"
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(request.model, safe='')}:generateContent"
            f"?key={urllib.parse.quote(api_key, safe='')}"
        )
        body = request.payload
        headers = {"Content-Type": "application/json"}
    elif api_key.startswith("sk-"):
        provider = "Agent Router"
        base_url = os.getenv("OPENAI_BASE_URL", "").strip().rstrip("/")
        if not base_url:
            raise HTTPException(
                status_code=503,
                detail="Agent Router is not configured: set OPENAI_BASE_URL on the server",
            )
        if request.payload.get("generationConfig", {}).get("responseModalities") == ["AUDIO"]:
            raise HTTPException(
                status_code=400,
                detail="Agent Router text API cannot generate Gemini audio; choose a Gemini key or another voice engine",
            )
        messages = _openai_messages_from_gemini(request.payload)
        if not messages:
            raise HTTPException(status_code=400, detail="No supported message content was provided")
        generation_config = request.payload.get("generationConfig", {})
        body = {
            "model": os.getenv("OPENAI_MODEL", "").strip() or "gpt-4o-mini",
            "messages": messages,
        }
        if isinstance(generation_config.get("temperature"), (int, float)):
            body["temperature"] = generation_config["temperature"]
        if generation_config.get("responseMimeType") == "application/json":
            body["response_format"] = {"type": "json_object"}
        url = f"{base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
    else:
        raise HTTPException(status_code=400, detail="API key must start with AIza or sk-")

    model_label = body.get("model", request.model) if isinstance(body, dict) else request.model
    print(f"[AI Provider] {provider} request; model={model_label}")
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            response_data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        error_body = error.read().decode("utf-8", errors="replace")
        raise HTTPException(
            status_code=502,
            detail=f"{provider} request failed (HTTP {error.code}): {error_body[:400]}",
        ) from error
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=502, detail=f"{provider} request failed: {error}") from error

    if provider == "Agent Router":
        return _gemini_response_from_openai(response_data)
    return response_data


@app.get("/ai/config")
async def ai_config():
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    provider = "agent_router" if api_key.startswith("sk-") else "none"
    return {
        "provider": provider,
        "configured": provider == "agent_router" and bool(os.getenv("OPENAI_BASE_URL", "").strip()),
    }


@app.get("/")
async def serve_index():
    if os.path.exists("index.html"):
        return FileResponse("index.html", media_type="text/html")
    return {"status": "ok", "app": "galaxyteam51-studio"}


@app.get("/manifest.json")
async def serve_pwa_manifest():
    return FileResponse("manifest.json", media_type="application/manifest+json")


@app.get("/service-worker.js")
async def serve_service_worker():
    return FileResponse(
        "service-worker.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/icon-192.png")
async def serve_pwa_icon_192():
    return FileResponse("icon-192.png", media_type="image/png")


@app.get("/icon-512.png")
async def serve_pwa_icon_512():
    return FileResponse("icon-512.png", media_type="image/png")


@app.post("/tts")
async def generate_tts(
    text: str = Form(...),
    voice: str = Form("my-MM-ThihaNeural"),
    speed: str = Form("0"),
    pitch: str = Form("0"),
):
    clean_text = str(text or "").strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="Text is empty")

    try:
        spd_num = int(float(speed))
    except Exception:
        spd_num = 0
    try:
        pit_num = int(float(pitch))
    except Exception:
        pit_num = 0

    rate_str = f"{spd_num:+d}%"
    pitch_str = f"{pit_num:+d}Hz"

    temp_dir = tempfile.mkdtemp(prefix="edgetts_")
    out_mp3 = os.path.join(temp_dir, "voice.mp3")
    try:
        communicate = edge_tts.Communicate(
            text=clean_text,
            voice=voice,
            rate=rate_str,
            pitch=pitch_str,
        )
        await communicate.save(out_mp3)
        if not os.path.exists(out_mp3) or os.path.getsize(out_mp3) == 0:
            raise HTTPException(status_code=500, detail="TTS generated empty audio")
        with open(out_mp3, "rb") as f:
            return Response(content=f.read(), media_type="audio/mpeg")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Edge-TTS error: {str(e)}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

def mcp_call(method: str, args: dict = None, timeout: int = 15):
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": args or {},
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:17862/mcp",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data: "):
            json_str = line[len("data: "):].strip()
            if json_str:
                try:
                    return json.loads(json_str)
                except Exception:
                    continue
    try:
        return json.loads(text)
    except Exception:
        return {"error": "unable to parse Nara MCP response", "raw": text[:500]}


def _collect_audio_path_candidates(node, candidates: list):
    """Walk an MCP result node of any shape and collect audio file paths."""
    if not isinstance(node, (dict, list)):
        return
    if isinstance(node, list):
        for item in node:
            _collect_audio_path_candidates(item, candidates)
        return

    # Direct path-like keys (structuredContent or plain result objects)
    for key in ("path", "sourcePath", "file", "file_path", "audioPath", "output"):
        val = node.get(key)
        if isinstance(val, str) and val:
            candidates.append(val)

    # Content text parts: MCP tools/call returns JSON inside {"type":"text","text":"{...}"}
    text_val = node.get("text")
    if isinstance(text_val, str) and text_val:
        try:
            parsed = json.loads(text_val)
            if isinstance(parsed, dict):
                for key in ("path", "sourcePath", "file", "file_path", "audioPath", "output"):
                    val = parsed.get(key)
                    if isinstance(val, str) and val:
                        candidates.append(val)
        except Exception:
            pass
        for token in text_val.replace("\\", "/").split():
            if (token.startswith("C:/") or token.startswith("c:/")) and (
                token.lower().endswith(".wav") or token.lower().endswith(".mp3")
            ):
                candidates.append(token)

    for sub in node.values():
        if isinstance(sub, (dict, list)):
            _collect_audio_path_candidates(sub, candidates)


def extract_nara_audio_path(mcp_result: dict):
    if not isinstance(mcp_result, dict):
        return None
    candidates = []
    _collect_audio_path_candidates(mcp_result, candidates)
    for path in candidates:
        clean = str(path).strip()
        if clean and os.path.exists(clean):
            return clean
    return candidates[0] if candidates else None


@app.get("/nara_voices")
async def nara_voices():
    try:
        mcp = mcp_call("tools/call", {"name": "nara_list_voices", "arguments": {}}, timeout=10)
        voices = []
        sc = mcp.get("structuredContent") if isinstance(mcp, dict) else None
        if isinstance(sc, dict) and isinstance(sc.get("voices"), list):
            voices = sc["voices"]
        else:
            content = mcp.get("content") if isinstance(mcp, dict) else None
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        try:
                            parsed = json.loads(item["text"])
                            if isinstance(parsed, dict) and isinstance(parsed.get("voices"), list):
                                voices = parsed["voices"]
                                break
                        except Exception:
                            continue
        return {"voices": voices or [
            {"id": "shoon", "name": "Shoon"},
            {"id": "thazin", "name": "Thazin"},
            {"id": "ko-banyar", "name": "Ko Banyar"},
            {"id": "htet-myat", "name": "Htet Myat"},
        ]}
    except Exception as e:
        return {"voices": [
            {"id": "shoon", "name": "Shoon"},
            {"id": "thazin", "name": "Thazin"},
            {"id": "ko-banyar", "name": "Ko Banyar"},
            {"id": "htet-myat", "name": "Htet Myat"},
        ], "error": str(e)}


@app.post("/nara_tts")
async def nara_tts(
    text: str = Form(...),
    voice: str = Form("shoon"),
    speed: str = Form("0"),
    pitch: str = Form("0"),
):
    clean_text = str(text or "").strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail="Text is empty")

    valid_voices = {"shoon", "thazin", "ko-banyar", "htet-myat"}
    if voice not in valid_voices:
        voice = "shoon"

    try:
        mcp_result = mcp_call(
            "tools/call",
            {"name": "nara_speak", "arguments": {"text": clean_text, "voice": voice}},
            timeout=120,
        )
        wav_path = extract_nara_audio_path(mcp_result)
        print(f"[nara_tts] voice={voice} wav_path={wav_path!r}")
        if wav_path and os.path.exists(wav_path):
            with open(wav_path, "rb") as f:
                return Response(
                    content=f.read(),
                    media_type="audio/wav",
                    headers={"X-Audio-Source": "nara"},
                )
        print(f"[nara_tts] no audio file from Nara (fallback to Edge-TTS): {str(mcp_result)[:300]}")
    except Exception as e:
        print(f"[Nara MCP fallback] Nara unavailable for voice={voice}: {e}")

    fallback = await generate_tts(text=clean_text, voice="my-MM-ThihaNeural", speed=speed, pitch=pitch)
    fallback.headers["X-Audio-Source"] = "edge-tts-fallback"
    return fallback



@app.get("/proxy_image")
async def proxy_image(
    prompt: str = "dark cinematic mystery scene",
    model: str = "flux",
    seed: int = 12345,
):
    encoded = urllib.parse.quote(prompt)
    url = f"https://image.pollinations.ai/prompt/{encoded}?width=720&height=1280&seed={seed}&nologo=true&enhance=false&model={model}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = resp.read()
            ctype = resp.headers.get("Content-Type", "image/jpeg")
            if len(data) < 8000:
                raise HTTPException(status_code=502, detail="Image too small or rate-limited")
            return Response(content=data, media_type=ctype)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Image proxy error: {str(e)}")


@app.post("/separate")
async def separate_vocals(audio: UploadFile = File(...)):
    if not is_demucs_installed():
        raise HTTPException(status_code=501, detail="Demucs is not installed on server")
    temp_dir = tempfile.mkdtemp(prefix="demucs_")
    try:
        in_wav = os.path.join(temp_dir, "input.wav")
        out_dir = os.path.join(temp_dir, "separated")
        with open(in_wav, "wb") as f:
            f.write(await audio.read())

        cmd = ["demucs", "--two-stems=vocals", "-o", out_dir, in_wav]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        no_vocals = None
        for root, _, files in os.walk(out_dir):
            for fn in files:
                if fn.startswith("no_vocals"):
                    no_vocals = os.path.join(root, fn)
                    break
        if not no_vocals or not os.path.exists(no_vocals):
            err = (proc.stderr or proc.stdout or "Demucs failed")[-200:]
            raise HTTPException(status_code=500, detail=err)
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
        "--extractor-args",
        "youtube:player_client=android,web",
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
            url = (
                info.get("url")
                or info.get("webpage_url")
                or (f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "")
            )
            thumb = info.get("thumbnail") or (
                info.get("thumbnails")[-1]["url"] if info.get("thumbnails") else ""
            )
            dur = info.get("duration") or 0
            mins, secs = divmod(int(dur), 60)
            results.append(
                {
                    "id": vid_id,
                    "title": info.get("title") or "Untitled Video",
                    "url": url,
                    "thumbnail": thumb,
                    "duration": f"{mins:02d}:{secs:02d}" if dur else "Short",
                    "uploader": info.get("uploader") or info.get("channel") or "Creator",
                }
            )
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
        fmt = (
            "b[format_id*=nowm]/b[format_id*=no_watermark]/b[format_id*=h264_540p_0]/"
            "bv*[ext=mp4][height<=1080]+ba[ext=m4a]/b[ext=mp4]/b"
            if ffmpeg_exe
            else "b[format_id*=nowm]/b[format_id*=no_watermark]/b[ext=mp4]/b"
        )
        cmd = [
            "yt-dlp",
            "-f",
            fmt,
            "--no-playlist",
            "--no-warnings",
            "--geo-bypass",
            "--extractor-args",
            "youtube:player_client=android,ios,web;tiktok:api_hostname=api22-normal-c-useast2a.tiktokv.com",
            "--user-agent",
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1",
            "-o",
            out_tpl,
            clean_url,
        ]
        if ffmpeg_exe:
            cmd.extend(["--ffmpeg-location", ffmpeg_exe, "--merge-output-format", "mp4"])

        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        files = [
            os.path.join(temp_dir, f)
            for f in os.listdir(temp_dir)
            if os.path.isfile(os.path.join(temp_dir, f))
        ]
        if not files:
            err_msg = (proc.stderr or proc.stdout or "Download failed").strip()[-240:]
            raise HTTPException(status_code=500, detail=f"Download failed: {err_msg}")
        mp4_path = files[0]
        with open(mp4_path, "rb") as f:
            return Response(content=f.read(), media_type="video/mp4")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.post("/convert_mp4")
async def convert_mp4(video: UploadFile = File(...)):
    ffmpeg_exe = get_ffmpeg_path()
    if not ffmpeg_exe:
        raise HTTPException(status_code=501, detail="FFmpeg not installed on server")
    temp_dir = tempfile.mkdtemp(prefix="mp4conv_")
    try:
        in_path = os.path.join(temp_dir, "input_vid")
        out_path = os.path.join(temp_dir, "output.mp4")
        with open(in_path, "wb") as f:
            f.write(await video.read())
        cmd = [
            ffmpeg_exe,
            "-y",
            "-i",
            in_path,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            out_path,
        ]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if not os.path.exists(out_path) or os.path.getsize(out_path) < 1000:
            raise HTTPException(
                status_code=500,
                detail=f"MP4 conversion failed: {(proc.stderr or '')[-200:]}",
            )
        with open(out_path, "rb") as f:
            return Response(content=f.read(), media_type="video/mp4")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@app.get("/health")
async def health_check():
    features = ["tts", "proxy_image"]
    if is_demucs_installed():
        features.append("separate")
    if is_ytdlp_installed():
        features.append("ytdlp")
    if get_ffmpeg_path():
        features.extend(["ffmpeg", "convert_mp4"])
    return {"status": "ok", "features": features}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
