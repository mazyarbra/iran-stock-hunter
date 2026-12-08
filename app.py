
# -*- coding: utf-8 -*-
"""IRAN STOCK HUNTER V7 - Full Market Live Scanner"""

import os
import threading
import traceback
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import Flask, jsonify, render_template, request
import engine

app = Flask(__name__)

LOCK = threading.Lock()
STOP_EVENT = threading.Event()

MAX_WORKERS = 8

STATE = {
    "running": False,
    "error": None,
    "results": [],
    "meta": {},
    "diagnostic": {},
    "stopped": False
}

CODE_KEYS = ("insCode", "inscode", "ins_code", "InsCode")
SYMBOL_KEYS = ("lva", "lVal18AFC", "symbol", "l18")
NAME_KEYS = ("lvc", "lVal30", "name", "l30")
PRICE_KEYS = ("pdv", "pcl", "pClosing", "pDrCotVal", "pl", "last", "close", "price")
VOLUME_KEYS = ("qTotTran5J", "qtj", "tvol", "qTotTran", "volume", "vol")


def first(row, keys):
    if not isinstance(row, dict):
        return None
    for key in keys:
        value = row.get(key)
        if value not in (None, "", "-"):
            return value
    return None


def positive_number(row, keys):
    if not isinstance(row, dict):
        return 0.0
    for key in keys:
        try:
            value = row.get(key)
            n = float(str(value).replace(",", "")) if value not in (None, "", "-") else 0.0
        except (TypeError, ValueError):
            n = 0.0
        if n > 0:
            return n
    return 0.0


def number(value, default=0.0):
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return default


def json_safe(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {
            str(k): json_safe(v)
            for k, v in value.items()
            if k != "history"
        }
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value[:30]]
    return str(value)


def publish(results, meta, diagnostic=None, running=True, stopped=False):
    ordered = sorted(
        results,
        key=lambda item: number(item.get("score")),
        reverse=True
    )

    with LOCK:
        STATE.update({
            "running": running,
            "error": None,
            "results": [json_safe(x) for x in ordered],
            "meta": dict(meta),
            "stopped": stopped
        })

        if diagnostic is not None:
            STATE["diagnostic"] = diagnostic


def do_scan(mode="full"):
    try:
        raw = engine.get_market_watch()

        rows = raw if isinstance(raw, list) else []

        if isinstance(raw, dict):
            for key in ("marketwatch", "marketWatch", "data", "items", "result"):
                if isinstance(raw.get(key), list):
                    rows = raw[key]
                    break

        sample = next(
            (r for r in rows if isinstance(r, dict)),
            {}
        )

        candidates = []

        for row in rows:
            if not isinstance(row, dict):
                continue

            code = str(first(row, CODE_KEYS) or "").strip()
            symbol = str(first(row, SYMBOL_KEYS) or "").strip()
            name = str(first(row, NAME_KEYS) or "").strip()
            price = positive_number(row, PRICE_KEYS)
            volume = positive_number(row, VOLUME_KEYS)

            if code.isdigit() and symbol and price > 0:
                candidates.append(
                    (code, symbol, name, price, volume)
                )

        # نمادهای دارای حجم بالاتر زودتر بررسی می‌شوند.
        candidates.sort(
            key=lambda item: item[4],
            reverse=True
        )

        if mode == "fast":
            candidates = candidates[:150]

        total = len(candidates)

        diagnostic = {
            "raw_type": type(raw).__name__,
            "market_rows": len(rows),
            "valid_candidates": total,
            "sample_keys": list(sample.keys())[:100]
        }

        results = []
        errors = 0
        short_history = 0
        empty_analysis = 0
        completed = 0

        meta = {
            "updated": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
            "market_total": len(rows),
            "valid_candidates": total,
            "scanned": 0,
            "found": 0,
            "errors": 0,
            "short_history": 0,
            "empty_analysis": 0,
            "progress": 0
        }

        publish(results, meta, diagnostic, running=True)

        def analyze_one(item):
            code, symbol, name, price, volume = item

            hist = engine.get_history(code)

            if not isinstance(hist, list) or len(hist) < 60:
                return None, "short_history"

            try:
                ct = engine.get_client_type(code)
            except Exception:
                ct = {}

            result = engine.analyze(hist, ct)

            if not result:
                return None, "empty_analysis"

            if not isinstance(result, dict):
                return None, "empty_analysis"

            result.update({
                "symbol": symbol,
                "name": name,
                "ins_code": code,
                "market_price": price,
                "market_volume": volume
            })

            return result, "ok"

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:

            futures = {
                pool.submit(analyze_one, item): item
                for item in candidates
            }

            for future in as_completed(futures):

                if STOP_EVENT.is_set():
                    for pending in futures:
                        pending.cancel()
                    break

                try:
                    value, status = future.result()

                    if status == "short_history":
                        short_history += 1

                    elif status == "empty_analysis":
                        empty_analysis += 1

                    elif value:
                        results.append(value)

                except Exception:
                    errors += 1

                completed += 1

                meta = {
                    "updated": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "market_total": len(rows),
                    "valid_candidates": total,
                    "scanned": completed,
                    "found": len(results),
                    "errors": errors,
                    "short_history": short_history,
                    "empty_analysis": empty_analysis,
                    "progress": int(completed * 100 / total) if total else 100
                }

                # انتشار نتیجه پس از تکمیل هر نماد
                publish(results, meta, running=True)

        stopped = STOP_EVENT.is_set()

        meta.update({
            "scanned": completed,
            "found": len(results),
            "errors": errors,
            "short_history": short_history,
            "empty_analysis": empty_analysis,
            "progress": int(completed * 100 / total) if total else 100,
            "updated": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
        })

        publish(
            results,
            meta,
            running=False,
            stopped=stopped
        )

    except Exception as exc:
        with LOCK:
            STATE.update({
                "running": False,
                "error": str(exc),
                "diagnostic": {
                    "trace": traceback.format_exc()[-5000:]
                }
            })

    finally:
        STOP_EVENT.clear()


@app.get("/")
def home():
    return render_template("index.html")


@app.post("/api/scan")
def start_scan():

    with LOCK:
        if STATE["running"]:
            return jsonify({
                "message": "اسکن در حال اجراست"
            })

        STOP_EVENT.clear()

        STATE.update({
            "running": True,
            "error": None,
            "results": [],
            "meta": {},
            "diagnostic": {},
            "stopped": False
        })

    data = request.get_json(silent=True) or {}
    mode = data.get("mode", "full")

    threading.Thread(
        target=do_scan,
        args=(mode,),
        daemon=True
    ).start()

    return jsonify({
        "message": "اسکن کامل بازار شروع شد"
    })


@app.post("/api/stop")
def stop_scan():
    STOP_EVENT.set()

    return jsonify({
        "message": "درخواست توقف ثبت شد"
    })


@app.get("/api/results")
def get_results():
    with LOCK:
        return jsonify({
            key: json_safe(value)
            for key, value in STATE.items()
        })


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "engine": os.path.exists(
            os.path.join(os.path.dirname(__file__), "engine.py")
        )
    })


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
