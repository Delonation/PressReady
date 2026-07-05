"""Flask web front-end for the PDF preflight tool.

Upload a print-ready PDF and its intended real-world size (mm); the app runs
the preflight checks and renders a red/orange flag validation report.
"""

import os

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    send_from_directory,
)
from werkzeug.utils import secure_filename

from preflight import run_full_analysis

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB upload cap


def _clear_uploads():
    """Remove previously uploaded PDFs so only the current file is kept."""
    for name in os.listdir(UPLOAD_FOLDER):
        if name.lower().endswith(".pdf"):
            try:
                os.remove(os.path.join(UPLOAD_FOLDER, name))
            except OSError as exc:
                app.logger.warning("Could not delete %s: %s", name, exc)


@app.route("/", methods=["GET", "POST"])
def upload_file():
    if request.method == "POST":
        file = request.files.get("file")
        if not file or file.filename == "":
            return "No file selected", 400
        if not file.filename.lower().endswith(".pdf"):
            return "Please upload a PDF file.", 400

        try:
            user_w_mm = float(request.form.get("width_mm"))
            user_h_mm = float(request.form.get("height_mm"))
        except (TypeError, ValueError):
            return "Invalid width/height input.", 400

        filename = secure_filename(file.filename)
        _clear_uploads()
        filepath = os.path.join(app.config["UPLOAD_FOLDER"], filename)
        file.save(filepath)

        output = run_full_analysis(filepath, user_w_mm=user_w_mm, user_h_mm=user_h_mm)
        return render_template("result.html", output=output, filename=filename)

    return render_template("index.html")


@app.route("/uploads/<filename>")
def uploaded_file(filename):
    """Serve an uploaded PDF back to the browser preview pane."""
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)


if __name__ == "__main__":
    app.run(debug=True)
