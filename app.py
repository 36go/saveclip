import os
import re
import shutil
import uuid
import requests
import yt_dlp
from flask import Flask, render_template, request, jsonify, send_file, after_this_request, Response

app = Flask(__name__)
DOWNLOAD_DIR = os.path.join(os.path.dirname(__file__), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

COBALT_API = "https://api.cobalt.tools"
HEADERS_COBALT = {
    "Accept": "application/json",
    "Content-Type": "application/json",
}


def cobalt_get_info(url: str) -> dict:
    """Try to get video info via Cobalt API."""
    try:
        resp = requests.post(
            f"{COBALT_API}",
            json={"url": url, "videoQuality": "1080", "filenameStyle": "pretty"},
            headers=HEADERS_COBALT,
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json()
            status = data.get("status")
            if status in ("tunnel", "redirect", "stream"):
                return {
                    "cobalt_url": data.get("url", ""),
                    "filename": data.get("filename", "video.mp4"),
                    "status": status,
                }
            elif status == "picker":
                # Multiple items (e.g., carousel)
                picker = data.get("picker", [])
                if picker:
                    first = picker[0]
                    return {
                        "cobalt_url": first.get("url", ""),
                        "filename": "video.mp4",
                        "status": "tunnel",
                    }
    except Exception:
        pass
    return None


def cobalt_download(url: str, output_dir: str, quality: str = "best") -> dict:
    """Download video via Cobalt API."""
    vq_map = {"best": "4320", "720": "720", "480": "480", "360": "360"}
    vq = vq_map.get(quality, "1080")

    payload = {
        "url": url,
        "videoQuality": vq,
        "filenameStyle": "pretty",
    }
    if quality == "audio":
        payload["downloadMode"] = "audio"
        payload["audioFormat"] = "mp3"

    try:
        resp = requests.post(
            COBALT_API,
            json=payload,
            headers=HEADERS_COBALT,
            timeout=15,
        )
        if resp.status_code != 200:
            return None

        data = resp.json()
        status = data.get("status")
        download_url = data.get("url", "")
        filename = data.get("filename", "video.mp4")

        if status == "picker":
            picker = data.get("picker", [])
            if picker:
                download_url = picker[0].get("url", "")
                filename = "video.mp4"
            else:
                return None

        if not download_url:
            return None

        # Download the file
        file_resp = requests.get(download_url, timeout=120, stream=True, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })

        if file_resp.status_code != 200:
            return None

        # Determine extension
        ct = file_resp.headers.get("Content-Type", "")
        if "audio" in ct or quality == "audio":
            ext = ".mp3"
        elif "mp4" in ct or "video" in ct:
            ext = ".mp4"
        else:
            ext = os.path.splitext(filename)[1] or ".mp4"

        safe_name = re.sub(r'[^\w\s\-.]', '', filename)[:80] or "video"
        if not safe_name.endswith(ext):
            safe_name += ext

        file_path = os.path.join(output_dir, safe_name)
        with open(file_path, "wb") as f:
            for chunk in file_resp.iter_content(chunk_size=8192):
                f.write(chunk)

        file_size = os.path.getsize(file_path)
        if file_size < 1000:  # Too small, probably an error
            os.remove(file_path)
            return None

        return {
            "file_path": file_path,
            "file_name": safe_name,
            "file_size": file_size,
            "file_size_mb": round(file_size / (1024 * 1024), 1),
        }
    except Exception:
        return None


def ytdlp_get_info(url: str) -> dict:
    """Get video info via yt-dlp."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 20,
        "extractor_args": {"youtube": {"player_client": ["web"]}},
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        },
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    return info


def ytdlp_download(url: str, output_dir: str, quality: str = "best") -> dict:
    """Download video via yt-dlp."""
    if quality == "720":
        fmt = "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720]/best"
    elif quality == "480":
        fmt = "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480]/best"
    elif quality == "360":
        fmt = "bestvideo[height<=360][ext=mp4]+bestaudio[ext=m4a]/best[height<=360]/best"
    elif quality == "audio":
        fmt = "bestaudio[ext=m4a]/bestaudio/best"
    else:
        fmt = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"

    opts = {
        "outtmpl": os.path.join(output_dir, "%(title).80s.%(ext)s"),
        "format": fmt,
        "merge_output_format": "mp4" if quality != "audio" else "mp3",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
        "retries": 3,
        "extractor_args": {"youtube": {"player_client": ["web"]}},
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        },
        "postprocessors": [
            {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}
        ] if quality != "audio" else [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "320"}
        ],
    }

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    files = []
    for f in sorted(os.listdir(output_dir)):
        fp = os.path.join(output_dir, f)
        if os.path.isfile(fp) and not f.endswith(".part"):
            files.append(fp)

    if not files:
        raise Exception("No file downloaded")

    file_path = files[0]
    file_size = os.path.getsize(file_path)

    return {
        "title": info.get("title", "video"),
        "thumbnail": info.get("thumbnail", ""),
        "duration": info.get("duration", 0),
        "file_path": file_path,
        "file_name": os.path.basename(file_path),
        "file_size": file_size,
        "file_size_mb": round(file_size / (1024 * 1024), 1),
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/info", methods=["POST"])
def get_info():
    """Get video info - try yt-dlp first, return basic info if fails."""
    data = request.json
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400

    # Try yt-dlp first for info
    try:
        info = ytdlp_get_info(url)
        formats_available = []
        if info.get("formats"):
            heights = set()
            for f in info["formats"]:
                h = f.get("height")
                if h and h not in heights:
                    heights.add(h)
            for h in sorted(heights, reverse=True):
                formats_available.append({"quality": f"{h}p", "height": h})

        return jsonify({
            "title": info.get("title", ""),
            "thumbnail": info.get("thumbnail", ""),
            "duration": info.get("duration", 0),
            "uploader": info.get("uploader", ""),
            "formats": formats_available[:6],
        })
    except Exception:
        pass

    # If yt-dlp fails, try Cobalt for basic info
    cobalt_info = cobalt_get_info(url)
    if cobalt_info:
        return jsonify({
            "title": cobalt_info.get("filename", "Video"),
            "thumbnail": "",
            "duration": 0,
            "uploader": "",
            "formats": [],
            "source": "cobalt",
        })

    # If both fail, return generic success so user can still try to download
    return jsonify({
        "title": "Video",
        "thumbnail": "",
        "duration": 0,
        "uploader": "",
        "formats": [],
        "source": "direct",
    })


@app.route("/api/download", methods=["POST"])
def download():
    """Download video - try Cobalt first, then yt-dlp."""
    data = request.json
    url = data.get("url", "").strip()
    quality = data.get("quality", "best")

    if not url:
        return jsonify({"error": "No URL provided"}), 400

    download_id = str(uuid.uuid4())[:8]
    output_dir = os.path.join(DOWNLOAD_DIR, download_id)
    os.makedirs(output_dir, exist_ok=True)

    # Try Cobalt API first (faster, no auth issues)
    cobalt_result = cobalt_download(url, output_dir, quality)
    if cobalt_result:
        return jsonify({
            "success": True,
            "download_id": download_id,
            "title": cobalt_result["file_name"],
            "file_name": cobalt_result["file_name"],
            "file_size_mb": cobalt_result["file_size_mb"],
        })

    # Fallback to yt-dlp
    try:
        result = ytdlp_download(url, output_dir, quality)
        return jsonify({
            "success": True,
            "download_id": download_id,
            "title": result.get("title", "video"),
            "file_name": result["file_name"],
            "file_size_mb": result["file_size_mb"],
        })
    except Exception as e:
        # Clean up on failure
        shutil.rmtree(output_dir, ignore_errors=True)
        error_msg = str(e)[:200]
        if "Sign in" in error_msg or "bot" in error_msg:
            error_msg = "This platform requires authentication. Try a different link."
        elif "No video formats" in error_msg:
            error_msg = "Could not find downloadable video. The link may be private or invalid."
        return jsonify({"error": error_msg}), 400


@app.route("/api/file/<download_id>")
def serve_file(download_id):
    """Serve downloaded file."""
    # Sanitize download_id
    if not re.match(r'^[a-f0-9\-]+$', download_id):
        return jsonify({"error": "Invalid ID"}), 400

    output_dir = os.path.join(DOWNLOAD_DIR, download_id)
    if not os.path.exists(output_dir):
        return jsonify({"error": "File not found or expired"}), 404

    files = [f for f in os.listdir(output_dir) if not f.endswith(".part")]
    if not files:
        return jsonify({"error": "File not found"}), 404

    file_path = os.path.join(output_dir, files[0])

    @after_this_request
    def cleanup(response):
        try:
            shutil.rmtree(output_dir, ignore_errors=True)
        except Exception:
            pass
        return response

    return send_file(file_path, as_attachment=True, download_name=files[0])


@app.route("/privacy")
def privacy():
    return render_template("privacy.html")


@app.route("/about")
def about():
    return render_template("about.html")


@app.route("/contact")
def contact():
    return render_template("contact.html")


@app.route("/api/proxy-thumb")
def proxy_thumb():
    """Proxy thumbnail images to avoid CORS/hotlinking issues."""
    img_url = request.args.get("url", "")
    if not img_url:
        return "", 404
    try:
        resp = requests.get(img_url, timeout=10, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })
        content_type = resp.headers.get("Content-Type", "image/jpeg")
        return Response(resp.content, content_type=content_type)
    except Exception:
        return "", 404


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
