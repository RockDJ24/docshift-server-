"""
DocShift — Production Conversion Server
-----------------------------------------
Deploys to Render (or any cloud). Converts PDF to Word using pdf2docx.
Runs fully offline — no third-party conversion APIs needed.

Environment variables:
    PORT          - Server port (set automatically by Render)
    MAX_FILE_MB   - Max upload size in MB (default: 50)
    API_KEY       - Optional bearer token to protect your endpoint
"""

import os
import uuid
import logging
import tempfile
from pathlib import Path
from flask import Flask, request, jsonify, send_file
from werkzeug.utils import secure_filename
from pdf2docx import Converter

# ── Config ─────────────────────────────────────────────────────────────
PORT           = int(os.environ.get("PORT", 5000))
MAX_FILE_MB    = int(os.environ.get("MAX_FILE_MB", 50))
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
API_KEY        = os.environ.get("API_KEY", "")
ALLOWED_FMTS   = {"docx", "doc", "rtf"}
UPLOAD_FOLDER  = tempfile.gettempdir()

# ── App ────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_BYTES

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("docshift")


# ── CORS ───────────────────────────────────────────────────────────────
@app.after_request
def add_cors(response):
    response.headers["Access-Control-Allow-Origin"]  = "*"
    response.headers["Access-Control-Allow-Methods"] = "POST, GET, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return response

@app.route("/convert", methods=["OPTIONS"])
@app.route("/health",  methods=["OPTIONS"])
def options():
    return "", 204


# ── Auth helper ────────────────────────────────────────────────────────
def check_auth():
    if not API_KEY:
        return True
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:] == API_KEY
    return False


# ── Health ─────────────────────────────────────────────────────────────
@app.route("/health", methods=["GET"])
def health():
    return jsonify({
        "status":  "ok",
        "server":  "DocShift Production Server",
        "port":    PORT,
        "engine":  "pdf2docx",
        "max_mb":  MAX_FILE_MB,
        "auth":    "enabled" if API_KEY else "disabled",
    })


# ── Convert ────────────────────────────────────────────────────────────
@app.route("/convert", methods=["POST"])
def convert():
    if not check_auth():
        return jsonify({"error": "Unauthorized. Invalid or missing API key."}), 401

    if "file" not in request.files:
        return jsonify({"error": "No file field in request."}), 400
    pdf_file = request.files["file"]
    if not pdf_file.filename:
        return jsonify({"error": "Empty filename."}), 400

    if not pdf_file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Only PDF files are accepted."}), 400

    fmt = request.form.get("format", "docx").lower().strip()
    if fmt not in ALLOWED_FMTS:
        return jsonify({"error": f"Invalid format '{fmt}'. Use: docx, doc, rtf."}), 400

    pdf_bytes = pdf_file.read()
    if len(pdf_bytes) == 0:
        return jsonify({"error": "Uploaded file is empty."}), 400
    if len(pdf_bytes) > MAX_FILE_BYTES:
        return jsonify({"error": f"File too large. Max: {MAX_FILE_MB} MB."}), 413

    safe_name = secure_filename(pdf_file.filename or "upload.pdf")
    stem      = Path(safe_name).stem
    job_id    = uuid.uuid4().hex[:8]
    pdf_path  = Path(UPLOAD_FOLDER) / f"{job_id}_{stem}.pdf"
    out_path  = Path(UPLOAD_FOLDER) / f"{job_id}_{stem}.{fmt}"

    log.info("Job %s | file=%s | size=%d B | format=%s", job_id, safe_name, len(pdf_bytes), fmt)

    try:
        pdf_path.write_bytes(pdf_bytes)

        # Password check
        with open(str(pdf_path), "rb") as f:
            if b"/Encrypt" in f.read(4096):
                return jsonify({"error": "PDF is password protected. Please unlock it first."}), 400

        cv = Converter(str(pdf_path))
        cv.convert(str(out_path), start=0, end=None)
        cv.close()

        log.info("Job %s | done → %s", job_id, out_path.name)

        mime_map = {
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "doc":  "application/msword",
            "rtf":  "application/rtf",
        }

        return send_file(
            str(out_path),
            mimetype=mime_map.get(fmt, "application/octet-stream"),
            as_attachment=True,
            download_name=f"{stem}.{fmt}",
        )

    except Exception as e:
        log.error("Job %s | failed: %s", job_id, str(e))
        return jsonify({"error": "Conversion failed.", "detail": str(e)}), 500

    finally:
        for p in [pdf_path, out_path]:
            try:
                if p.exists(): p.unlink()
            except Exception:
                pass


# ── Error handlers ─────────────────────────────────────────────────────
@app.errorhandler(413)
def too_large(e):
    return jsonify({"error": f"File too large. Max: {MAX_FILE_MB} MB."}), 413

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "Not found.", "hint": "POST /convert or GET /health"}), 404


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT, debug=False)
