import logging
import os

from flask import Flask, jsonify, request
from flask_cors import CORS
from werkzeug.exceptions import RequestEntityTooLarge

from domains import DOMAINS, get_interpreter
from forensics import ENGINE_VERSION, ForensicEngine, ImageLoadError

MAX_UPLOAD_MB = int(os.environ.get("PIXELTRUST_MAX_UPLOAD_MB", "25"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
CORS(app)
log = logging.getLogger("pixeltrust")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

engine = ForensicEngine()


def _error(message, status):
    return jsonify({"error": message}), status


@app.errorhandler(RequestEntityTooLarge)
def too_large(_):
    return _error(f"Image exceeds the {MAX_UPLOAD_MB} MB upload limit", 413)


@app.route("/", methods=["GET"])
def health_check():
    return jsonify({"status": "PixelTrust backend running", "engine_version": ENGINE_VERSION}), 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "engine_version": ENGINE_VERSION, "domains": sorted(DOMAINS)}), 200


@app.route("/verify", methods=["POST"])
@app.route("/analyze", methods=["POST"])
def verify_image():
    if "image" not in request.files:
        return _error("No image uploaded (expected multipart field 'image')", 400)

    image = request.files["image"]
    domain = request.form.get("domain", "fake-news")
    image_data = image.read()
    if not image_data:
        return _error("Uploaded file is empty", 400)
    if (image.mimetype or "").startswith("video/"):
        return _error("Video analysis is not supported; upload a still image", 415)

    try:
        result = engine.process(image_data, filename=image.filename)
    except ImageLoadError as exc:
        return _error(str(exc), 422)
    except MemoryError:
        return _error("Image is too large to analyse", 413)
    except Exception:
        log.exception("verification failed")
        return _error("Internal analysis error", 500)

    result["domain"] = domain if domain in DOMAINS else "general"
    result["domain_insight"] = get_interpreter(domain).interpret(result)
    log.info("verified %s %dx%d -> %s (score %d, %.0f ms)", result["image"]["format"],
             result["image"]["width"], result["image"]["height"], result["classification"],
             result["score"], result["processing_ms"])
    return jsonify(result)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
