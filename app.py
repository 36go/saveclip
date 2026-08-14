import ipaddress
import os
import re
import shutil
import socket
import time
import uuid
from urllib.parse import urljoin, urlsplit

import requests
import yt_dlp
from deno import find_deno_bin
from flask import Flask, render_template, request, jsonify, send_file, after_this_request, Response

app = Flask(__name__)
DOWNLOAD_DIR = os.path.join(os.path.dirname(__file__), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
MAX_THUMBNAIL_BYTES = 5 * 1024 * 1024
THUMBNAIL_PROXY_DEADLINE = 10


def is_youtube(url: str) -> bool:
    hostname = (urlsplit(url).hostname or "").lower()
    return hostname == "youtu.be" or hostname == "youtube.com" or hostname.endswith(".youtube.com")


def is_public_http_url(url: str) -> bool:
    """Allow public HTTP(S) targets while blocking local-network access."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False

        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = {
            result[4][0]
            for result in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
        }
        return bool(addresses) and all(
            ipaddress.ip_address(address.split("%", 1)[0]).is_global
            for address in addresses
        )
    except (OSError, ValueError):
        return False


def _connected_peer_socket(response):
    connection = getattr(response.raw, "_connection", None) or getattr(response.raw, "connection", None)
    return getattr(connection, "sock", None)


def _connected_peer_is_public(response) -> bool:
    try:
        sock = _connected_peer_socket(response)
        address = sock.getpeername()[0]
        return ipaddress.ip_address(address.split("%", 1)[0]).is_global
    except (AttributeError, OSError, ValueError):
        return False


def _detect_raster_content_type(content: bytes):
    if content.startswith(b"\x89PNG\r\n\x1a\n") and content.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff") and content.endswith(b"\xff\xd9"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")) and content.endswith(b"\x3b"):
        return "image/gif"
    if (
        len(content) >= 12
        and content.startswith(b"RIFF")
        and content[8:12] == b"WEBP"
        and int.from_bytes(content[4:8], "little") + 8 == len(content)
    ):
        return "image/webp"
    return None


def _base_opts(url: str) -> dict:
    """Common yt-dlp options."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 20,
        "http_headers": {"User-Agent": UA},
        "js_runtimes": {"deno": {"path": find_deno_bin()}},
    }
    if is_youtube(url):
        opts["extractor_args"] = {"youtube": {"player_client": ["tv_embedded"]}}
    return opts


def ytdlp_get_info(url: str, playlist: bool = False) -> dict:
    """Get video/playlist info via yt-dlp."""
    opts = _base_opts(url)
    opts["skip_download"] = True
    opts["noplaylist"] = not playlist
    if playlist:
        opts["extract_flat"] = True  # fast — don't resolve every video
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def is_playlist_url(url: str) -> bool:
    """Check if URL looks like a playlist."""
    return ("list=" in url or "/playlist" in url or "/sets/" in url
            or "/album/" in url)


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
            opts = _base_opts(url)
            opts.update({
                "outtmpl": os.path.join(output_dir, "%(title).80s.%(ext)s"),
                "format": fmt,
                "merge_output_format": "mp4" if quality != "audio" else "mp3",
                "noplaylist": True,
                "retries": 2,
                "socket_timeout": 30,
                "postprocessors": [
                    {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}
                ] if quality != "audio" else [
                    {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "320"}
                ],
            })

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
    """Get video/playlist info - always returns 200."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    value = data.get("url", "")
    url = value.strip() if isinstance(value, str) else ""
    if not url:
        return jsonify({"error": "No URL provided"}), 400
    if not is_public_http_url(url):
        return jsonify({"error": "A public HTTP(S) URL is required"}), 400

    # Check if this is a playlist
    playlist_mode = is_playlist_url(url)

    try:
        info = ytdlp_get_info(url, playlist=playlist_mode)

        # Handle playlist
        if info.get("_type") == "playlist" or info.get("entries") is not None:
            entries = info.get("entries") or []
            playlist_items = []
            for i, entry in enumerate(entries):
                if entry is None:
                    continue
                thumbnails = entry.get("thumbnails") or []
                fallback_thumbnail = (
                    thumbnails[0].get("url", "")
                    if thumbnails and isinstance(thumbnails[0], dict)
                    else ""
                )
                item = {
                    "index": i + 1,
                    "title": entry.get("title", f"Video {i + 1}"),
                    "url": entry.get("url") or entry.get("webpage_url") or entry.get("id", ""),
                    "duration": entry.get("duration", 0),
                    "thumbnail": entry.get("thumbnail") or fallback_thumbnail,
                }
                # Build full YouTube URL from ID if needed
                if item["url"] and not item["url"].startswith("http"):
                    if is_youtube(url):
                        item["url"] = f"https://www.youtube.com/watch?v={item['url']}"
                playlist_items.append(item)

            return jsonify({
                "is_playlist": True,
                "title": info.get("title", "Playlist"),
                "thumbnail": info.get("thumbnail") or "",
                "uploader": info.get("uploader", ""),
                "count": len(playlist_items),
                "entries": playlist_items[:50],  # limit to 50 videos
            })

        # Single video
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
            "is_playlist": False,
            "title": info.get("title", ""),
            "thumbnail": info.get("thumbnail", ""),
            "duration": info.get("duration", 0),
            "uploader": info.get("uploader", ""),
            "formats": formats_available[:6],
        })
    except Exception:
        pass

    # Fallback - return generic info
    return jsonify({
        "is_playlist": False,
        "title": "Video",
        "thumbnail": "",
        "duration": 0,
        "uploader": "",
        "formats": [],
    })


@app.route("/api/download", methods=["POST"])
def download():
    """Download video via yt-dlp with format fallbacks."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    value = data.get("url", "")
    url = value.strip() if isinstance(value, str) else ""
    quality = data.get("quality", "best")

    if not url:
        return jsonify({"error": "No URL provided"}), 400
    if not is_public_http_url(url):
        return jsonify({"error": "A public HTTP(S) URL is required"}), 400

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
    current_url = request.args.get("url", "")
    if not current_url:
        return "", 404

    deadline = time.monotonic() + THUMBNAIL_PROXY_DEADLINE
    try:
        with requests.Session() as session:
            session.trust_env = False
            for _ in range(4):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not is_public_http_url(current_url):
                    return "", 404

                timeout = max(0.1, min(2, remaining))
                with session.get(
                    current_url,
                    timeout=(timeout, timeout),
                    headers={"User-Agent": UA},
                    allow_redirects=False,
                    stream=True,
                ) as resp:
                    if time.monotonic() >= deadline or not _connected_peer_is_public(resp):
                        return "", 404

                    if resp.is_redirect or resp.is_permanent_redirect:
                        location = resp.headers.get("Location")
                        if not location:
                            return "", 404
                        current_url = urljoin(current_url, location)
                        continue

                    resp.raise_for_status()
                    content_length = int(resp.headers.get("Content-Length") or 0)
                    if content_length > MAX_THUMBNAIL_BYTES:
                        return "", 404

                    content = bytearray()
                    for chunk in resp.iter_content(64 * 1024):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return "", 404
                        sock = _connected_peer_socket(resp)
                        if sock is not None:
                            sock.settimeout(max(0.1, min(1, remaining)))
                        content.extend(chunk)
                        if len(content) > MAX_THUMBNAIL_BYTES:
                            return "", 404

                    detected_type = _detect_raster_content_type(bytes(content))
                    if not detected_type:
                        return "", 404
                    return Response(
                        bytes(content),
                        content_type=detected_type,
                        headers={"X-Content-Type-Options": "nosniff"},
                    )
    except (OSError, ValueError, requests.RequestException):
        return "", 404

    return "", 404


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
