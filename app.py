import gevent.monkey
gevent.monkey.patch_all()

import logging
from flask import Flask, request, jsonify
from db import search, get_app_by_id
from scheduler import start as start_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

app = Flask(__name__)


@app.route("/search")
def search_api():
    q = request.args.get("q", "")
    lang = request.args.get("lang")
    limit = request.args.get("limit", 20, type=int)

    if not q:
        return jsonify({"error": "q is required"}), 400

    results = search(q, lang=lang, limit=limit)
    return jsonify({"results": results, "count": len(results)})


@app.route("/app/<int:app_id>")
def app_detail(app_id):
    data = get_app_by_id(app_id)
    if not data:
        return jsonify({"error": "not found"}), 404
    return jsonify(data)


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    start_scheduler()
    app.run(debug=False, host="0.0.0.0", port=5000)
