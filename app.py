# -*- coding: utf-8 -*-
import os, threading, time, concurrent.futures
from datetime import datetime
from flask import Flask, jsonify, render_template, request
import engine

app = Flask(__name__)
_lock = threading.Lock()
_state = {"running": False, "done": False, "error": None, "results": [], "meta": {}, "started": None}

def do_scan(mode):
    global _state
    try:
        market = engine.get_market_watch()
        items = []
        for r in market:
            if not isinstance(r, dict): continue
            code = str(engine.pick(r, ["insCode","inscode"]))
            sym = str(engine.pick(r, ["lVal18AFC","symbol","l18"]))
            name = str(engine.pick(r, ["lVal30","name","l30"]))
            px = engine.fnum(engine.pick(r, ["pClosing","pc","pDrCotVal","pl"]))
            vol = engine.fnum(engine.pick(r, ["qTotTran5J","tvol","qTotTran"]))
            if code.isdigit() and sym and px > 0:
                items.append((code,sym,name,px,vol))
        items.sort(key=lambda x:x[4], reverse=True)
        limit = 150 if mode == "fast" else (400 if mode == "balanced" else len(items))
        items = items[:limit]
        results, errors = [], 0
        def fetch_one(item):
            code,sym,name,px,vol = item
            hist = engine.get_history(code)
            if len(hist) < 60: return None
            ct = engine.get_client_type(code)
            a = engine.analyze(hist, ct)
            if not a: return None
            a.update({"symbol":sym,"name":name,"ins_code":code,"history":hist})
            return a
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(fetch_one,x):x for x in items}
            for f in concurrent.futures.as_completed(futures):
                try:
                    value=f.result()
                    if value: results.append(value)
                except Exception:
                    errors += 1
        model = engine.build_market_pattern_model(results, max_samples_per_symbol=30)
        for a in results:
            a.update(engine.cross_market_pattern_match(model,a))
        results.sort(key=lambda x:(x["score"] + min(12.0,x.get("pattern_lower",0)*0.12) + min(5.0,x.get("pattern_symbols",0)*0.20),x["score"],x["vol_ratio"]), reverse=True)
        # Remove full history from API response.
        clean=[]
        for a in results:
            b={k:v for k,v in a.items() if k!="history"}
            clean.append(b)
        with _lock:
            _state.update({"running":False,"done":True,"error":None,"results":clean,
                "meta":{"market_total":len(market),"scanned":len(items),"found":len(clean),
                "errors":errors,"pattern_symbols":model.get("symbols",0),
                "pattern_samples":model.get("samples",0),"updated":datetime.now().strftime("%Y-%m-%d %H:%M:%S")}})
    except Exception as e:
        with _lock:
            _state.update({"running":False,"done":True,"error":str(e),"results":[],"meta":{}})

@app.route("/")
def home():
    return render_template("index.html")

@app.route("/api/status")
def status():
    with _lock:
        return jsonify({k:v for k,v in _state.items() if k!="results"} | {"count":len(_state["results"])})

@app.route("/api/results")
def results():
    with _lock:
        return jsonify({"results":_state["results"],"meta":_state["meta"],"error":_state["error"],"running":_state["running"]})

@app.route("/api/scan", methods=["POST"])
def start_scan():
    mode=(request.json or {}).get("mode","balanced")
    if mode not in ("fast","balanced","full"): mode="balanced"
    with _lock:
        if _state["running"]:
            return jsonify({"ok":True,"message":"اسکن در حال اجراست"})
        _state.update({"running":True,"done":False,"error":None,"results":[],"meta":{},"started":datetime.now().isoformat()})
    threading.Thread(target=do_scan,args=(mode,),daemon=True).start()
    return jsonify({"ok":True,"message":"اسکن شروع شد"})

@app.route("/health")
def health():
    return "OK",200

if __name__ == "__main__":
    app.run(host="0.0.0.0",port=int(os.environ.get("PORT",5000)))
