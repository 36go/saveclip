import os
import shutil
import uuid
import requests
import yt_dlp
from flask import Flask, render_template, request, jsonify, send_file, after_this_request, Response

app = Flask(__name__)
DOWNLOAD_DIR = os.path.join(os.path.dirname(__file__), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)


def download_video(url: str, quality: str = "best") -> dict:
    """Download video and return file info."""
    download_id = str(uuid.uuid4())[:8]
    output_dir = os.path.join(DOWNLOAD_DIR, download_id)
    os.makedirs(output_dir, exist_ok=True)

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
    if os.path.exists(output_dir):
        for f in sorted(os.listdir(output_dir)):
            fp = os.path.join(output_dir, f)
            if os.path.isfile(fp) and not f.endswith(".part"):
                files.append(fp)

    if not files:
        raise Exception("No file downloaded")

    file_path = files[0]
    file_size = os.path.getsize(file_path)

    return {
        "download_id": download_id,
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
    """Get video info without downloading."""
    data = request.json
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400

    try:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)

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
    except Exception as e:
        return jsonify({"error": str(e)[:200]}), 400


@app.route("/api/download", methods=["POST"])
def download():
    """Download video and return download link."""
    data = request.json
    url = data.get("url", "").strip()
    quality = data.get("quality", "best")

    if not url:
        return jsonify({"error": "No URL provided"}), 400

    try:
        result = download_video(url, quality)
        return jsonify({
            "success": True,
            "download_id": result["download_id"],
            "title": result["title"],
            "file_name": result["file_name"],
            "file_size_mb": result["file_size_mb"],
        })
    except Exception as e:
        return jsonify({"error": str(e)[:200]}), 400


@app.route("/api/file/<download_id>")
def serve_file(download_id):
    """Serve downloaded file."""
    output_dir = os.path.join(DOWNLOAD_DIR, download_id)
    if not os.path.exists(output_dir):
        return jsonify({"error": "File not found"}), 404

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
