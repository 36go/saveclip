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

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def is_youtube(url: str) -> bool:
    return "youtube.com" in url or "youtu.be" in url


def ytdlp_get_info(url: str) -> dict:
    """Get video info via yt-dlp."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 20,
        "http_headers": {"User-Agent": UA},
    }
    # YouTube needs tv_embedded to avoid bot detection on servers
    if is_youtube(url):
        opts["extractor_args"] = {"youtube": {"player_client": ["tv_embedded"]}}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def ytdlp_download(url: str, output_dir: str, quality: str = "best") -> dict:
    """Download video via yt-dlp with multiple fallback formats."""
    format_chains = []

    if quality == "audio":
        format_chains = ["bestaudio[ext=m4a]/bestaudio/best"]
    elif quality == "720":
        format_chains = [
            "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720]",
            "bestvideo[height<=720]+bestaudio/best[height<=720]",
            "best[height<=720]",
            "best",
        ]
    elif quality == "480":
        format_chains = [
            "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480]",
            "best[height<=480]",
            "best",
        ]
    elif quality == "360":
        format_chains = [
            "bestvideo[height<=360][ext=mp4]+bestaudio[ext=m4a]/best[height<=360]",
            "best[height<=360]",
            "best",
        ]
    else:
        format_chains = [
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio",
            "bestvideo+bestaudio",
            "best[ext=mp4]",
            "best",
        ]

    last_error = None
    for fmt in format_chains:
        try:
            opts = {
                "outtmpl": os.path.join(output_dir, "%(title).80s.%(ext)s"),
                "format": fmt,
                "merge_output_format": "mp4" if quality != "audio" else "mp3",
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "socket_timeout": 30,
                "retries": 2,
                "http_headers": {"User-Agent": UA},
                "postprocessors": [
                    {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}
                ] if quality != "audio" else [
                    {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "320"}
                ],
            }
            # YouTube needs tv_embedded to bypass bot detection on servers
            if is_youtube(url):
                opts["extractor_args"] = {"youtube": {"player_client": ["tv_embedded"]}}

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)

            files = []
            for f in sorted(os.listdir(output_dir)):
                fp = os.path.join(output_dir, f)
                if os.path.isfile(fp) and not f.endswith(".part"):
                    files.append(fp)

            if files:
                file_path = files[0]
                file_size = os.path.getsize(file_path)
                return {
                    "title": info.get("title", "video"),
                    "file_path": file_path,
                    "file_name": os.path.basename(file_path),
                    "file_size": file_size,
                    "file_size_mb": round(file_size / (1024 * 1024), 1),
                }
        except Exception as e:
            last_error = e
            # Clean partial files before retry
            for f in os.listdir(output_dir):
                fp = os.path.join(output_dir, f)
                if os.path.isfile(fp):
                    os.remove(fp)
            continue

    raise last_error or Exception("Download failed")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/info", methods=["POST"])
def get_info():
    """Get video info - always returns 200 so user can try downloading."""
    data = request.json
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400

    # Try yt-dlp for info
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

    # If yt-dlp fails, return generic info so user can still try downloading
    return jsonify({
        "title": "Video",
        "thumbnail": "",
        "duration": 0,
        "uploader": "",
        "formats": [],
    })


@app.route("/api/download", methods=["POST"])
def download():
    """Download video via yt-dlp with format fallbacks."""
    data = request.json
    url = data.get("url", "").strip()
    quality = data.get("quality", "best")

    if not url:
        return jsonify({"error": "No URL provided"}), 400

    download_id = str(uuid.uuid4())[:8]
    output_dir = os.path.join(DOWNLOAD_DIR, download_id)
    os.makedirs(output_dir, exist_ok=True)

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
        shutil.rmtree(output_dir, ignore_errors=True)
        error_msg = str(e)[:300]
        # User-friendly error messages
        if "Sign in" in error_msg or "bot" in error_msg:
            error_msg = "This platform blocked the download. Try a different video."
        elif "No video formats" in error_msg or "Requested format" in error_msg:
            error_msg = "Could not find a downloadable format. Try a different quality."
        elif "blocked" in error_msg.lower():
            error_msg = "This video is blocked or restricted. Try a different link."
        elif "private" in error_msg.lower() or "not available" in error_msg.lower():
            error_msg = "This video is private or unavailable."
        return jsonify({"error": error_msg}), 400


@app.route("/api/file/<download_id>")
def serve_file(download_id):
    """Serve downloaded file."""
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
        resp = requests.get(img_url, timeout=10, headers={"User-Agent": UA})
        content_type = resp.headers.get("Content-Type", "image/jpeg")
        return Response(resp.content, content_type=content_type)
    except Exception:
        return "", 404


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
