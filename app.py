# -*- coding: utf-8 -*-
"""Mobile web wrapper for IRAN STOCK HUNTER V7.
Maps the current TSETMC market-watch schema (lva/lvc/pdv/pcl/insCode).
"""
import os
import threading
import traceback
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import Flask, jsonify, render_template, request
import engine

app = Flask(__name__)
LOCK = threading.Lock()
STATE = {
    "running": False, "error": None, "results": [],
    "meta": {}, "diagnostic": {}
}

# Current TSETMC market-watch keys first; legacy alternatives follow.
CODE_KEYS = ("insCode", "inscode", "ins_code", "InsCode",
             "instrumentCode", "instrument_id")
SYMBOL_KEYS = ("lva", "lVal18AFC", "symbol", "l18",
               "symbolName", "shortName", "instrumentName")
NAME_KEYS = ("lvc", "lVal30", "name", "l30",
             "companyName", "longName")
# pdv = last trade price; pcl = closing price fallback.
# Do not use "pc": in the supplied response it is negative price-change data.
PRICE_KEYS = ("pdv", "pcl", "pClosing", "pDrCotVal",
              "pl", "last", "close", "price")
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
    """Return the first positive numeric value, skipping zero/negative fields."""
    if not isinstance(row, dict):
        return 0.0
    for key in keys:
        value = row.get(key)
        try:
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
        return {str(k): json_safe(v) for k, v in value.items() if k != "history"}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value[:30]]
    return str(value)


def do_scan(mode="balanced"):
    try:
        raw = engine.get_market_watch()
        rows = raw if isinstance(raw, list) else []
        if isinstance(raw, dict):
            for key in ("marketwatch", "marketWatch", "data", "items", "result"):
                if isinstance(raw.get(key), list):
                    rows = raw[key]
                    break

        sample = next((r for r in rows if isinstance(r, dict)), {})
        diag = {
            "raw_type": type(raw).__name__,
            "market_rows": len(rows),
            "sample_keys": list(sample.keys())[:100],
            "sample_row": json_safe(sample),
            "matched_code": sum(1 for r in rows if first(r, CODE_KEYS) is not None),
            "matched_symbol": sum(1 for r in rows if first(r, SYMBOL_KEYS) is not None),
            "matched_price": sum(1 for r in rows if positive_number(r, PRICE_KEYS) > 0),
        }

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
                candidates.append((code, symbol, name, price, volume))

        candidates.sort(key=lambda item: item[4], reverse=True)
        requested = mode if mode in ("fast", "balanced", "full") else "balanced"
        limit = 150 if requested == "fast" else 400 if requested == "balanced" else len(candidates)
        candidates = candidates[:limit]

        results = []
        errors = short_history = empty_analysis = completed = 0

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
            result.update({
                "symbol": symbol, "name": name, "ins_code": code,
                "market_price": price
            })
            return result, "ok"

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(analyze_one, item) for item in candidates]
            for future in as_completed(futures):
                try:
                    value, status = future.result()
                    completed += 1
                    if status == "short_history":
                        short_history += 1
                    elif status == "empty_analysis":
                        empty_analysis += 1
                    elif value:
                        results.append(value)
                except Exception:
                    errors += 1
                    completed += 1

        results.sort(key=lambda item: number(item.get("score")), reverse=True)
        clean = [json_safe(item) for item in results]
        meta = {
            "updated": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
            "market_total": len(rows),
            "valid_candidates": len(candidates),
            "scanned": completed,
            "found": len(clean),
            "errors": errors,
            "short_history": short_history,
            "empty_analysis": empty_analysis,
        }
        with LOCK:
            STATE.update({
                "running": False, "error": None, "results": clean,
                "meta": meta, "diagnostic": diag
            })
    except Exception as exc:
        with LOCK:
            STATE.update({
                "running": False, "error": str(exc), "meta": {},
                "diagnostic": {"trace": traceback.format_exc()[-5000:]}
            })


@app.get("/")
def home():
    return render_template("index.html")


@app.post("/api/scan")
def start_scan():
    with LOCK:
        if STATE["running"]:
            return jsonify({"message": "اسکن در حال اجراست"})
        STATE.update({
            "running": True, "error": None, "results": [],
            "meta": {}, "diagnostic": {}
        })
    mode = (request.get_json(silent=True) or {}).get("mode", "balanced")
    threading.Thread(target=do_scan, args=(mode,), daemon=True).start()
    return jsonify({"message": "درخواست اسکن ثبت شد"})


@app.get("/api/results")
def get_results():
    with LOCK:
        return jsonify({key: json_safe(value) for key, value in STATE.items()})


@app.get("/health")
def health():
    return jsonify({
        "ok": True,
        "engine": os.path.exists(os.path.join(os.path.dirname(__file__), "engine.py"))
    })


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
