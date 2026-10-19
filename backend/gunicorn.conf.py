# Loaded automatically by `gunicorn api:app` when started from this directory.
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
threads = 2
# Forensic analysis of large photos can take several seconds on small instances.
timeout = 120
max_requests = 200          # recycle workers to bound memory growth from large images
max_requests_jitter = 50
