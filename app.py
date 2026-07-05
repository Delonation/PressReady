"""Flask web front-end for the PressReady preflight tool.

Two modes:
  * Preflight check  — validate a print PDF and show red/orange flags.
  * Upscale          — AI-upscale a PDF's low-resolution images.

You can upscale a PDF up front, or run a check first and upscale it afterwards.
"""

import os

from flask import (
    Flask,
    render_template,
    request,
    send_from_directory,
)
from werkzeug.utils import secure_filename

from preflight import run_analysis
from preflight.upscale import upscale_pdf, ai_available

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB upload cap


def _clear_uploads():
    """Remove previously uploaded / generated PDFs, keeping only new work."""
    for name in os.listdir(UPLOAD_FOLDER):
        if name.lower().endswith(".pdf"):
            try:
                os.remove(os.path.join(UPLOAD_FOLDER, name))
            except OSError as exc:
                app.logger.warning("Could not delete %s: %s", name, exc)


def _parse_dimensions():
    """Return (width_mm, height_mm) from the form, or (None, None) if blank."""
    w, h = request.form.get("width_mm", ""), request.form.get("height_mm", "")
    if not w.strip() or not h.strip():
        return None, None
    return float(w), float(h)


def _save_upload(file):
    """Clear old files and save a fresh upload; return its filename."""
    filename = secure_filename(file.filename)
    _clear_uploads()
    file.save(os.path.join(UPLOAD_FOLDER, filename))
    return filename


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html", ai_available=ai_available())


@app.route("/check", methods=["POST"])
def check():
    file = request.files.get("file")
    source = request.form.get("source", "").strip()

    if file and file.filename:
        if not file.filename.lower().endswith(".pdf"):
            return "Please upload a PDF file.", 400
        filename = _save_upload(file)
    elif source:
        filename = secure_filename(source)
        if not os.path.exists(os.path.join(UPLOAD_FOLDER, filename)):
            return "Source PDF not found. Please upload again.", 400
    else:
        return "No file selected", 400

    try:
        user_w_mm, user_h_mm = _parse_dimensions()
    except ValueError:
        return "Invalid width/height input.", 400
    if user_w_mm is None:
        return "Width and height are required for a preflight check.", 400
    result = run_analysis(
        os.path.join(UPLOAD_FOLDER, filename),
        user_w_mm=user_w_mm, user_h_mm=user_h_mm,
    )
    return render_template(
        "result.html",
        filename=filename,
        width=user_w_mm,
        height=user_h_mm,
        red_flags=result["red_flags"],
        orange_flags=result["orange_flags"],
        summary=result["summary"],
        report_text=result["text"],
        ai_available=ai_available(),
    )


@app.route("/upscale", methods=["POST"])
def upscale():
    # Source can be a fresh upload (from the landing page) or an existing file
    # already in uploads/ (from the results page's "Upscale this PDF" button).
    file = request.files.get("file")
    source = request.form.get("source", "").strip()

    if file and file.filename:
        if not file.filename.lower().endswith(".pdf"):
            return "Please upload a PDF file.", 400
        filename = _save_upload(file)
    elif source:
        filename = secure_filename(source)
        if not os.path.exists(os.path.join(UPLOAD_FOLDER, filename)):
            return "Source PDF not found. Please upload again.", 400
    else:
        return "No file selected", 400

    try:
        user_w_mm, user_h_mm = _parse_dimensions()
    except ValueError:
        return "Invalid width/height input.", 400

    stem = os.path.splitext(filename)[0]
    out_name = f"{stem}_upscaled.pdf"
    result = upscale_pdf(
        os.path.join(UPLOAD_FOLDER, filename),
        os.path.join(UPLOAD_FOLDER, out_name),
        user_w_mm=user_w_mm, user_h_mm=user_h_mm,
        backend="auto",
    )
    return render_template(
        "upscale_result.html",
        original=filename,
        output=out_name,
        width=user_w_mm,
        height=user_h_mm,
        result=result,
        ai_available=ai_available(),
    )


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    """Serve a PDF inline (used by the preview pane)."""
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


@app.route("/download/<path:filename>")
def download_file(filename):
    """Serve a PDF as a download."""
    return send_from_directory(
        app.config["UPLOAD_FOLDER"], filename, as_attachment=True
    )


if __name__ == "__main__":
    # Port 8000 by default: macOS runs AirPlay Receiver on 5000, which can
    # intercept requests. Override with HOST / PORT env vars if needed.
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    print(f"\n  PressReady running →  http://{host}:{port}\n")
    app.run(host=host, port=port, debug=True)
