import os, shutil, tempfile, threading, time, uuid
from urllib.parse import urlparse
from flask import Flask, request, jsonify, send_file, send_from_directory, abort
import yt_dlp, imageio_ffmpeg

BASE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(BASE, "bin")
FFMPEG = os.path.join(BIN, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
if not os.path.exists(FFMPEG):
    os.makedirs(BIN, exist_ok=True)
    shutil.copy(imageio_ffmpeg.get_ffmpeg_exe(), FFMPEG)
    os.chmod(FFMPEG, 0o755)

app = Flask(__name__)
HOST = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
app.config["TRUSTED_HOSTS"] = ["localhost", "127.0.0.1"] + ([HOST] if HOST else [])

jobs = {}
OPTS = {"noplaylist": True, "quiet": True, "no_warnings": True, "ffmpeg_location": FFMPEG,
        # public server: known sites only, so visitors can't reach internal addresses
        "allowed_extractors": ["default", "-generic"]}
MAX_ACTIVE = 2
MAX_BYTES = 300 * 1024 * 1024
MAX_SECONDS = 60 * 60

def cleanup():
    for jid, j in list(jobs.items()):
        if j["status"] != "working" and time.time() - j["time"] > 900:
            shutil.rmtree(j["dir"], ignore_errors=True)
            jobs.pop(jid, None)

def body():
    data = request.get_json(silent=True) if request.is_json else None
    if not data or urlparse(str(data.get("url", ""))).scheme not in ("http", "https"):
        abort(400)
    return data

@app.get("/")
def home():
    return send_from_directory(BASE, "index.html")

@app.post("/api/info")
def info():
    url = body()["url"]
    try:
        with yt_dlp.YoutubeDL(OPTS) as y:
            i = y.extract_info(url, download=False)
    except Exception as e:
        return jsonify(error=str(e)), 422
    heights = sorted({f["height"] for f in i.get("formats", [])
                      if f.get("height") and f.get("vcodec") != "none"}, reverse=True)
    return jsonify(title=i.get("title"), thumbnail=i.get("thumbnail"), heights=heights)

def run(job, url, kind, q):
    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] == "downloading" and total:
            job["percent"] = int(d["downloaded_bytes"] * 100 / total)
    opts = dict(OPTS, progress_hooks=[hook], max_filesize=MAX_BYTES,
                match_filter=yt_dlp.utils.match_filter_func(f"!is_live & duration <=? {MAX_SECONDS}"),
                outtmpl=os.path.join(job["dir"], "%(title).80B.%(ext)s"))
    if kind == "mp3":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio",
                                   "preferredcodec": "mp3", "preferredquality": str(q)}]
    else:
        h = f"[height<={q}]" if q else ""
        opts["format"] = f"bv*{h}+ba/b{h}/b"
        opts["merge_output_format"] = "mp4"
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([url])
        files = [os.path.join(job["dir"], f) for f in os.listdir(job["dir"])]
        if not files:
            raise ValueError("المقطع أكبر أو أطول من الحد المسموح")
        job["file"] = max(files, key=os.path.getsize)
        job["status"] = "done"
    except Exception as e:
        job.update(status="error", error=str(e))

@app.post("/api/download")
def download():
    d = body()
    kind = "mp3" if d.get("kind") == "mp3" else "video"
    try:
        q = int(d.get("quality") or 0)
    except ValueError:
        abort(400)
    cleanup()
    if sum(j["status"] == "working" for j in jobs.values()) >= MAX_ACTIVE:
        return jsonify(error="الموقع مشغول، جرب بعد دقيقة"), 429
    jid = uuid.uuid4().hex
    jobs[jid] = {"status": "working", "percent": 0, "time": time.time(), "dir": tempfile.mkdtemp()}
    threading.Thread(target=run, args=(jobs[jid], d["url"], kind, q), daemon=True).start()
    return jsonify(id=jid)

@app.get("/api/status/<jid>")
def status(jid):
    j = jobs.get(jid) or abort(404)
    return jsonify(status=j["status"], percent=j["percent"], error=j.get("error"))

@app.get("/api/file/<jid>")
def file(jid):
    j = jobs.get(jid)
    if not j or j["status"] != "done":
        abort(404)
    return send_file(j["file"], as_attachment=True)

if __name__ == "__main__":
    print("Open: http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000)
