# -*- coding: utf-8 -*-
"""
IRAN STOCK HUNTER V3 - Multi-factor technical market scanner
Windows 7 / Python 3.8 / 32-bit. Standard library only.
Research tool only. No broker login and no order placement.
"""
from __future__ import division
import os, sys, json, csv, time, math, threading, urllib.request, urllib.error, concurrent.futures
from datetime import datetime

APP = "IRAN STOCK HUNTER"
VERSION = "V7.0 CROSS-MARKET PATTERN ENGINE"
HOME = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HOME, "output")
CACHE = os.path.join(HOME, "cache")
os.makedirs(OUT, exist_ok=True)
os.makedirs(CACHE, exist_ok=True)

API = "https://cdn.tsetmc.com/api/"
UA = "Mozilla/5.0 (Windows NT 6.1; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"

# ---------- API / resilient data layer ----------
def fnum(v, default=0.0):
    try:
        if v is None or v == "" or v == "-": return default
        return float(str(v).replace(",", ""))
    except Exception:
        return default

def pick(d, keys, default=""):
    if isinstance(d, dict):
        for k in keys:
            if k in d and d[k] not in (None, ""): return d[k]
    return default

def unwrap_list(obj, keys):
    if isinstance(obj, list): return obj
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if isinstance(v, list): return v
            if isinstance(v, dict):
                for kk in keys:
                    if isinstance(v.get(kk), list): return v[kk]
    return []

def api_json(path, timeout=30, tries=3):
    last = None
    for attempt in range(tries):
        try:
            req = urllib.request.Request(API + path, headers={
                "User-Agent": UA, "Accept": "application/json, text/plain, */*",
                "Referer": "https://www.tsetmc.com/"
            })
            with urllib.request.urlopen(req, timeout=timeout) as res:
                raw = res.read().decode("utf-8-sig", "replace")
            if not raw.strip().startswith(("{", "[")):
                raise RuntimeError("پاسخ غیر JSON از TSETMC؛ احتمال محدودیت دسترسی")
            return json.loads(raw)
        except Exception as e:
            last = e
            if attempt < tries - 1: time.sleep(1.0 + attempt * 1.8)
    raise last

def get_market_watch():
    q = ("market=0&industrialGroup=&paperTypes%5B0%5D=1&paperTypes%5B1%5D=2"
         "&paperTypes%5B2%5D=3&paperTypes%5B3%5D=4&paperTypes%5B4%5D=5"
         "&paperTypes%5B5%5D=6&paperTypes%5B6%5D=7&paperTypes%5B7%5D=8"
         "&paperTypes%5B8%5D=9&showTraded=false&withBestLimits=false&hEven=0&RefID=0")
    obj = api_json("ClosingPrice/GetMarketWatch?" + q, 45)
    rows = unwrap_list(obj, ["marketwatch", "marketWatch", "data", "items"])
    if not rows:
        raise RuntimeError("دیده‌بان کل بازار خالی است؛ ممکن است TSETMC یا ساختار API تغییر کرده باشد.")
    return rows

def get_history(ins_code):
    """Read a short-lived local cache first; refresh in the background on expiry.
    Cache is deliberately brief so today's scan does not rely on stale market data.
    """
    cache_path = os.path.join(CACHE, "history_{}.json".format(ins_code))
    now = time.time()
    try:
        if os.path.isfile(cache_path) and now - os.path.getmtime(cache_path) < 480:
            with open(cache_path, "r", encoding="utf-8") as cf:
                cached = json.load(cf)
            if isinstance(cached, list) and len(cached) >= 60:
                return cached
    except Exception:
        pass
    obj = api_json("ClosingPrice/GetClosingPriceDailyList/{}/0".format(ins_code), 35)
    rows = unwrap_list(obj, ["closingPriceDaily", "data", "items"])
    out = []
    for r in rows:
        if not isinstance(r, dict): continue
        c = fnum(pick(r, ["pClosing", "pc", "close"]))
        if c <= 0: continue
        out.append({
            "date": str(pick(r, ["dEven", "date"], "")),
            "close": c,
            "last": fnum(pick(r, ["pDrCotVal", "pl"]), c),
            "open": fnum(pick(r, ["priceFirst", "pf", "open"]), c),
            "low": fnum(pick(r, ["priceMin", "pmin", "low"]), c),
            "high": fnum(pick(r, ["priceMax", "pmax", "high"]), c),
            "prev": fnum(pick(r, ["priceYesterday", "py", "prev"]), 0),
            "volume": fnum(pick(r, ["qTotTran5J", "tvol", "volume"])),
            "trades": fnum(pick(r, ["zTotTran", "ntr", "trades"])),
        })
    out.sort(key=lambda x: x["date"])
    if out:
        try:
            tmp = cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as cf: json.dump(out, cf, separators=(",", ":"))
            os.replace(tmp, cache_path)
        except Exception:
            pass
    return out

def get_client_type(ins_code):
    try:
        obj = api_json("ClientType/GetClientType/{}/1/0".format(ins_code), 12, 1)
        rows = unwrap_list(obj, ["clientType", "clientTypes", "data"])
        if rows: return rows[-1]
        if isinstance(obj, dict):
            if isinstance(obj.get("clientType"), dict): return obj["clientType"]
            return obj
    except Exception:
        pass
    return {}

# ---------- Indicator calculations ----------
def sma(a, n):
    if len(a) < n: return None
    return sum(a[-n:]) / float(n)

def ema_series(a, n):
    if not a: return []
    k = 2.0 / (n + 1.0)
    out = [a[0]]
    for x in a[1:]: out.append(x*k + out[-1]*(1-k))
    return out

def rsi_series(closes, period=14):
    if len(closes) < period + 1: return []
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i-1]
        gains.append(max(d, 0)); losses.append(max(-d, 0))
    ag = sum(gains[:period])/period
    al = sum(losses[:period])/period
    vals = [50.0] * period
    def calc(g, l):
        if l == 0: return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0/(1.0 + g/l)
    vals.append(calc(ag, al))
    for i in range(period, len(gains)):
        ag = (ag*(period-1)+gains[i])/period
        al = (al*(period-1)+losses[i])/period
        vals.append(calc(ag, al))
    return vals

def macd_pack(closes, fast=12, slow=26, signal=9):
    if len(closes) < slow + signal + 2: return None
    ef, es = ema_series(closes, fast), ema_series(closes, slow)
    line = [a-b for a,b in zip(ef,es)]
    sig = ema_series(line, signal)
    hist = [a-b for a,b in zip(line,sig)]
    return {"line":line, "signal":sig, "hist":hist}

def atr_series(high, low, close, period=14):
    tr = []
    for i in range(len(close)):
        if i == 0: tr.append(high[i]-low[i])
        else: tr.append(max(high[i]-low[i], abs(high[i]-close[i-1]), abs(low[i]-close[i-1])))
    return ema_series(tr, period)

def adx_pack(high, low, close, period=14):
    n=len(close)
    if n < period*2+2: return None
    plus_dm=[0.0]; minus_dm=[0.0]; tr=[high[0]-low[0]]
    for i in range(1,n):
        up=high[i]-high[i-1]; dn=low[i-1]-low[i]
        plus_dm.append(up if up>dn and up>0 else 0.0)
        minus_dm.append(dn if dn>up and dn>0 else 0.0)
        tr.append(max(high[i]-low[i],abs(high[i]-close[i-1]),abs(low[i]-close[i-1])))
    atr=ema_series(tr,period)
    pdi=[]; mdi=[]
    for i in range(n):
        if atr[i] == 0: pdi.append(0); mdi.append(0)
        else:
            pdi.append(100*ema_series(plus_dm,period)[i]/atr[i])
            mdi.append(100*ema_series(minus_dm,period)[i]/atr[i])
    dx=[100*abs(p-m)/(p+m) if p+m else 0 for p,m in zip(pdi,mdi)]
    adx=ema_series(dx,period)
    return {"adx":adx,"pdi":pdi,"mdi":mdi}

def stoch_pack(high, low, close, period=14, smooth=3):
    k=[]
    for i in range(len(close)):
        if i+1 < period: k.append(50.0); continue
        hh=max(high[i+1-period:i+1]); ll=min(low[i+1-period:i+1])
        k.append(100*(close[i]-ll)/(hh-ll) if hh!=ll else 50.0)
    d=[]
    for i in range(len(k)):
        d.append(sum(k[max(0,i+1-smooth):i+1])/len(k[max(0,i+1-smooth):i+1]))
    return k,d

def bollinger(closes, period=20, mult=2.0):
    if len(closes)<period: return None
    m=sma(closes,period)
    vals=closes[-period:]
    variance=sum((x-m)**2 for x in vals)/period
    sd=math.sqrt(variance)
    return {"mid":m,"upper":m+mult*sd,"lower":m-mult*sd,
            "width":(4*sd/m*100) if m else 0,
            "percent_b":(closes[-1]-(m-mult*sd))/(4*sd) if sd else 0.5}

def obv_series(close, volume):
    out=[0.0]
    for i in range(1,len(close)):
        if close[i]>close[i-1]: out.append(out[-1]+volume[i])
        elif close[i]<close[i-1]: out.append(out[-1]-volume[i])
        else: out.append(out[-1])
    return out

def mfi_value(high, low, close, volume, period=14):
    if len(close)<period+1: return 50.0
    pos=neg=0.0
    for i in range(len(close)-period,len(close)):
        tp=(high[i]+low[i]+close[i])/3.0
        prev=(high[i-1]+low[i-1]+close[i-1])/3.0
        flow=tp*volume[i]
        if tp>prev: pos+=flow
        elif tp<prev: neg+=flow
    if neg==0: return 100.0 if pos else 50.0
    return 100-100/(1+pos/neg)

def cci_value(high, low, close, period=20):
    if len(close)<period: return 0.0
    tp=[(high[i]+low[i]+close[i])/3.0 for i in range(len(close))]
    win=tp[-period:]; avg=sum(win)/period
    md=sum(abs(x-avg) for x in win)/period
    return (tp[-1]-avg)/(0.015*md) if md else 0.0

def cmf_value(high, low, close, volume, period=20):
    if len(close)<period: return 0.0
    mfv=0.0; vs=0.0
    for i in range(len(close)-period,len(close)):
        rng=high[i]-low[i]
        mfm=((close[i]-low[i])-(high[i]-close[i]))/rng if rng else 0
        mfv+=mfm*volume[i]; vs+=volume[i]
    return mfv/vs if vs else 0.0

def ichimoku_pack(high, low, close):
    def mid(n):
        if len(close)<n: return None
        return (max(high[-n:])+min(low[-n:]))/2.0
    tenkan=mid(9); kijun=mid(26)
    span_b=mid(52)
    span_a=(tenkan+kijun)/2.0 if tenkan is not None and kijun is not None else None
    return {"tenkan":tenkan,"kijun":kijun,"span_a":span_a,"span_b":span_b}

def client_flow(ct, price):
    # Public endpoint schema fields may vary. Return None if not confidently parsed.
    if not isinstance(ct,dict): return None
    bi=fnum(pick(ct,["buy_I_Volume","buyIVolume","buy_i_volume"]),-1)
    si=fnum(pick(ct,["sell_I_Volume","sellIVolume","sell_i_volume"]),-1)
    bn=fnum(pick(ct,["buy_N_Volume","buyNVolume","buy_n_volume"]),-1)
    sn=fnum(pick(ct,["sell_N_Volume","sellNVolume","sell_n_volume"]),-1)
    if min(bi,si,bn,sn)<0: return None
    return {"net_individual_value":(bi-si)*price,
            "net_legal_value":(bn-sn)*price,
            "individual_buy_vol":bi,"individual_sell_vol":si,
            "legal_buy_vol":bn,"legal_sell_vol":sn}

# ---------- Multi-factor score ----------
def analyze(hist, ct=None):
    if len(hist)<60: return None
    c=[x["close"] for x in hist]; h=[x["high"] for x in hist]
    l=[x["low"] for x in hist]; v=[x["volume"] for x in hist]
    n=len(c); p=c[-1]
    rsi14s=rsi_series(c,14); rsi7s=rsi_series(c,7); rsi21s=rsi_series(c,21)
    r14=rsi14s[-1] if rsi14s else 50
    r7=rsi7s[-1] if rsi7s else 50
    r21=rsi21s[-1] if rsi21s else 50
    macd=macd_pack(c,12,26,9); macd_fast=macd_pack(c,6,13,5)
    st_k,st_d=stoch_pack(h,l,c,14,3)
    atr=atr_series(h,l,c,14)
    atrp=(atr[-1]/p*100) if p else 0
    adx=adx_pack(h,l,c,14)
    adxv=adx["adx"][-1] if adx else 0
    bb=bollinger(c,20,2)
    ichi=ichimoku_pack(h,l,c)
    obv=obv_series(c,v)
    mfi=mfi_value(h,l,c,v,14); cci=cci_value(h,l,c,20); cmf=cmf_value(h,l,c,v,20)

    ma10=sma(c,10); ma20=sma(c,20); ma50=sma(c,50)
    ema9=ema_series(c,9)[-1]; ema21=ema_series(c,21)[-1]
    low20=min(l[-20:]); low60=min(l[-60:]); low90=min(l[-90:])
    high20=max(h[-20:]); high55=max(h[-55:-1]) if len(h)>55 else max(h[:-1])
    high60=max(h[-60:])
    dist60=(p/low60-1)*100 if low60 else 999
    dist90=(p/low90-1)*100 if low90 else 999
    base_range=(max(c[-15:])/min(c[-15:])-1)*100 if min(c[-15:]) else 999
    res_gap=(high20/p-1)*100 if p else 999
    avg20=sum(v[-20:])/20.0 if len(v)>=20 else 0
    vol_ratio=v[-1]/avg20 if avg20 else 0
    upv=[]; downv=[]
    for i in range(max(1,n-20),n):
        (upv if c[i]>=c[i-1] else downv).append(v[i])
    up_down=(sum(upv)/len(upv))/(sum(downv)/len(downv)) if upv and downv and sum(downv)>0 else 1.0
    recent_low=min(l[-10:]); prior_low=min(l[-20:-10])
    higher_low=recent_low>prior_low*1.002
    ret5=(p/c[-6]-1)*100 if c[-6] else 0
    ret20=(p/c[-21]-1)*100 if c[-21] else 0
    breakout=p>high55
    near_break=res_gap<=2.5
    macd_bull=bool(macd and macd["line"][-1]>macd["signal"][-1] and macd["hist"][-1]>macd["hist"][-2])
    macd_cross=bool(macd and macd["line"][-2]<=macd["signal"][-2] and macd["line"][-1]>macd["signal"][-1])
    macd_fast_bull=bool(macd_fast and macd_fast["line"][-1]>macd_fast["signal"][-1])
    obv_up=len(obv)>=6 and obv[-1]>obv[-6]
    ichi_bull=bool(ichi["tenkan"] and ichi["kijun"] and ichi["tenkan"]>ichi["kijun"])
    above_cloud=bool(ichi["span_a"] and ichi["span_b"] and p>max(ichi["span_a"],ichi["span_b"]))
    kijun_reclaim=bool(ichi["kijun"] and c[-2]<=ichi["kijun"] and p>ichi["kijun"])
    bb_squeeze=bool(bb and bb["width"]<max(8, (sum([bollinger(c[:-i],20,2)["width"] for i in range(1,6) if len(c[:-i])>=20])/5.0 if len(c)>25 else 12)*0.85))
    flow=client_flow(ct or {},p)

    # Score is deliberately divided by signal families to reduce double-counting.
    score=0; trend=0; base=0; momentum=0; volume_score=0; breakout_score=0; money=0
    reasons=[]; risks=[]
    # Base formation / location (max 25)
    if dist60<=6: base+=10; reasons.append("نزدیک کف ۶۰روزه")
    elif dist60<=10: base+=6
    if base_range<=6: base+=8; reasons.append("تراکم قیمت ۱۵روزه")
    elif base_range<=9: base+=4
    if higher_low: base+=7; reasons.append("کف بالاتر کوتاه‌مدت")
    if ret20<-15: base-=8; risks.append("افت ۲۰روزه شدید")
    base=max(0,min(25,base))
    # Trend / Ichimoku / ADX (max 20)
    if ma10 and ma20 and ma50 and ma10>ma20 and p>ma10: trend+=7; reasons.append("چیدمان صعودی میانگین‌ها")
    if ema9>ema21: trend+=4
    if ichi_bull: trend+=4; reasons.append("تنکان بالای کیجون")
    if kijun_reclaim: trend+=3; reasons.append("بازپس‌گیری کیجون‌سن")
    if above_cloud: trend+=2; reasons.append("قیمت بالای ابر کومو")
    if adxv>=18 and adx and adx["pdi"][-1]>adx["mdi"][-1]: trend+=3; reasons.append("قدرت روند مثبت ADX")
    trend=min(20,trend)
    # Momentum (max 20)
    if 45<=r14<=65: momentum+=5; reasons.append("RSI14 سالم")
    elif 38<=r14<45: momentum+=3
    if r7>rsi7s[-2] if len(rsi7s)>1 else False: momentum+=2
    if macd_bull: momentum+=5; reasons.append("MACD صعودی")
    if macd_cross: momentum+=3; reasons.append("تقاطع صعودی MACD")
    if macd_fast_bull: momentum+=2
    if st_k[-1]>st_d[-1] and st_k[-1]<85: momentum+=2; reasons.append("استوکاستیک صعودی")
    if mfi>=55: momentum+=2; reasons.append("MFI مثبت")
    if cci>0: momentum+=2
    if r14>75: momentum-=7; risks.append("RSI در محدوده داغ")
    momentum=max(0,min(20,momentum))
    # Volume / accumulation (max 15)
    if vol_ratio>=1.8 and ret5>0: volume_score+=5; reasons.append("حجم غیرعادی در رشد")
    elif vol_ratio>=1.25 and ret5>=0: volume_score+=3
    if up_down>=1.35: volume_score+=3; reasons.append("حجم روزهای مثبت قوی‌تر")
    if obv_up: volume_score+=3; reasons.append("روند OBV صعودی")
    if cmf>0.08: volume_score+=2; reasons.append("CMF مثبت")
    if mfi>55: volume_score+=2
    if vol_ratio>=2 and ret5<0: volume_score-=4; risks.append("حجم سنگین در افت")
    volume_score=max(0,min(15,volume_score))
    # Breakout / squeeze (max 15)
    if breakout: breakout_score+=10; reasons.append("شکست سقف ۵۵روزه")
    elif near_break: breakout_score+=5; reasons.append("نزدیک مقاومت ۲۰روزه")
    if bb_squeeze: breakout_score+=3; reasons.append("فشردگی باند بولینگر")
    if res_gap<=4: breakout_score+=2
    breakout_score=min(15,breakout_score)
    # Money flow (max 5, only if endpoint fields are confidently available)
    if flow:
        net=flow["net_individual_value"]
        if net>0: money+=3; reasons.append("خالص خرید حقیقی مثبت")
        if flow["individual_buy_vol"]>0 and flow["individual_sell_vol"]>0:
            power=(flow["individual_buy_vol"]/max(1,flow["individual_buy_vol"]*0+1)) # placeholder-safe
            if flow["individual_buy_vol"]>flow["individual_sell_vol"]: money+=2
        if net<0: risks.append("خالص فروش حقیقی")
    score=max(0,min(100,base+trend+momentum+volume_score+breakout_score+money))
    # Explicit penalty / no false positive on collapsing or illiquid issues.
    if ret5<-7: score=max(0,score-12); risks.append("فشار فروش هفتگی")
    if ret20<-22: score=max(0,score-10)
    if atrp>12: score=max(0,score-5); risks.append("نوسان بسیار بالا")
    if v[-1]<=0: score=0; risks.append("حجم نامعتبر")
    if score>=78 and (breakout or (macd_bull and higher_low and base_range<=8)) and ret5>-5:
        label="فرصت ممتاز"
    elif score>=64 and ret5>-6:
        label="آماده حرکت"
    elif score>=48:
        label="زیرنظر"
    else:
        label="رد شده"
    return {
        "score":int(score),"label":label,"price":p,"low60":low60,"low90":low90,
        "high20":high20,"dist60":round(dist60,2),"dist90":round(dist90,2),
        "base_range":round(base_range,2),"res_gap":round(res_gap,2),
        "rsi7":round(r7,1),"rsi14":round(r14,1),"rsi21":round(r21,1),
        "macd":round(macd["line"][-1],4) if macd else 0,
        "macd_signal":round(macd["signal"][-1],4) if macd else 0,
        "macd_hist":round(macd["hist"][-1],4) if macd else 0,
        "macd_cross":"بله" if macd_cross else "خیر",
        "stoch_k":round(st_k[-1],1),"stoch_d":round(st_d[-1],1),
        "adx":round(adxv,1),"atr_pct":round(atrp,2),
        "bb_width":round(bb["width"],2) if bb else 0,
        "mfi":round(mfi,1),"cci":round(cci,1),"cmf":round(cmf,3),
        "tenkan":round(ichi["tenkan"],2) if ichi["tenkan"] else 0,
        "kijun":round(ichi["kijun"],2) if ichi["kijun"] else 0,
        "vol_ratio":round(vol_ratio,2),"obv_up":"بله" if obv_up else "خیر",
        "higher_low":"بله" if higher_low else "خیر",
        "breakout":"بله" if breakout else "خیر",
        "ret5":round(ret5,2),"ret20":round(ret20,2),
        "base_score":base,"trend_score":trend,"momentum_score":momentum,
        "volume_score":volume_score,"breakout_score":breakout_score,
        "money_score":money,"reasons":"، ".join(reasons) or "امتیاز کافی ندارد",
        "risks":"، ".join(risks) or "ریسک برجسته‌ای در فیلتر اولیه ثبت نشد",
        "flow_net":round(flow["net_individual_value"],0) if flow else ""
    }


# ---------- Historical recurring-pattern discovery ----------
def pattern_tags(a):
    """Compact, interpretable conditions calculated only from bars available at signal time."""
    tags=set()
    if 45 <= a.get('rsi14',50) <= 65: tags.add('RSI در محدوده ۴۵ تا ۶۵')
    if a.get('macd_hist',0)>0: tags.add('هیستوگرام MACD مثبت')
    if a.get('macd_cross')=='بله': tags.add('تقاطع صعودی MACD')
    if a.get('tenkan',0)>a.get('kijun',0)>0: tags.add('تنکان بالای کیجون')
    if a.get('price',0)>a.get('kijun',0)>0: tags.add('قیمت بالای کیجون')
    if a.get('vol_ratio',0)>=1.5: tags.add('حجم حداقل ۱.۵ برابر')
    if a.get('higher_low')=='بله': tags.add('تشکیل کف بالاتر')
    if a.get('base_range',99)<=7: tags.add('تراکم قیمت حداکثر ۷٪')
    if a.get('breakout')=='بله': tags.add('شکست سقف ۵۵روزه')
    if a.get('res_gap',99)<=2: tags.add('فاصله تا مقاومت حداکثر ۲٪')
    if a.get('cmf',0)>0.05: tags.add('جریان پول CMF مثبت')
    if a.get('adx',0)>=18: tags.add('قدرت روند ADX')
    return tags

def historical_pattern_match(hist, current_analysis, horizon=10, target=8.0, stop=5.0):
    """Mine recurring 2/3-condition setups on prior bars, then match today's conditions.
    A win requires +target% to be touched before -stop%; same-bar touches count as loss.
    Historical samples are spaced to reduce duplicate consecutive-day observations.
    """
    import itertools
    n=len(hist)
    today=pattern_tags(current_analysis)
    if len(today)<2 or n<100:
        return {'pattern_count':0,'pattern_wins':0,'pattern_rate':0.0,'pattern_avg':0.0,'pattern_text':'الگوی تاریخی معتبر کافی نیست','pattern_grade':'شواهد ناکافی'}
    start=max(65,n-300)
    samples=[]
    for t in range(start,n-horizon,3):
        try:
            a=analyze(hist[:t+1],{})
            if not a: continue
            tags=pattern_tags(a)
            if len(tags)<2: continue
            entry=hist[t+1]['open'] or hist[t+1]['close']
            if entry<=0: continue
            won=False; decided=False
            for j in range(t+1,min(t+1+horizon,n)):
                b=hist[j]
                hit_up=b['high']>=entry*(1+target/100.0)
                hit_dn=b['low']<=entry*(1-stop/100.0)
                if hit_dn: decided=True; won=False; break
                if hit_up: decided=True; won=True; break
            if not decided:
                final=hist[min(t+horizon,n-1)]['close']
                won=(final/entry-1)*100 >= 3.0
            samples.append((tags,won,(hist[min(t+horizon,n-1)]['close']/entry-1)*100))
        except Exception:
            continue
    best=None
    # Only combinations active today can be a current alert.
    for size in (3,2):
        for combo in itertools.combinations(sorted(today),size):
            cs=set(combo)
            matched=[x for x in samples if cs.issubset(x[0])]
            count=len(matched)
            if count<6: continue
            wins=sum(1 for x in matched if x[1])
            rate=100.0*wins/count
            avg=sum(x[2] for x in matched)/count
            # Favor repeated evidence and a positive average, not just a high percentage on tiny samples.
            rank=(rate + min(count,20)*0.45 + max(-10,min(10,avg))*0.35)
            item={'pattern_count':count,'pattern_wins':wins,'pattern_rate':round(rate,1),
                  'pattern_avg':round(avg,2),'pattern_text':' + '.join(combo),
                  'pattern_grade':('شواهد قوی' if count>=12 and rate>=65 and avg>0 else
                                   'شواهد متوسط' if count>=8 and rate>=55 else 'شواهد محدود')}
            if best is None or rank>best[0]: best=(rank,item)
    if best: return best[1]
    return {'pattern_count':0,'pattern_wins':0,'pattern_rate':0.0,'pattern_avg':0.0,
            'pattern_text':'ترکیب امروز در تاریخچه نمونه کافی با معیارهای تعیین‌شده نداشت',
            'pattern_grade':'بدون تأیید تاریخی'}


# ---------- Cross-symbol historical pattern intelligence ----------
def _pattern_outcome(hist, t, horizon=10, target=8.0, stop=5.0):
    entry_bar = hist[t+1]
    entry = entry_bar.get('open', 0) or entry_bar.get('close', 0)
    if entry <= 0: return None
    end = min(t+horizon, len(hist)-1)
    won = False; decided = False
    for j in range(t+1, end+1):
        b = hist[j]
        hit_up = b.get('high', 0) >= entry*(1+target/100.0)
        hit_dn = b.get('low', 0) <= entry*(1-stop/100.0)
        if hit_dn: decided=True; won=False; break
        if hit_up: decided=True; won=True; break
    final_ret = (hist[end]['close']/entry-1)*100.0
    if not decided: won = final_ret >= 3.0
    return won, final_ret

def build_market_pattern_model(rows, max_samples_per_symbol=30):
    """Learn only from past bars, aggregate interpretable pairs/triples across symbols.
    Sampling is capped per symbol to bound CPU time and reduce duplicate observations.
    """
    import itertools
    aggregate = {}
    used_symbols = 0; sample_total = 0
    for row in rows:
        hist = row.get('history') or []
        sym = row.get('symbol', '')
        n = len(hist)
        if n < 125: continue
        start = max(65, n-270)
        last = n-11
        if last <= start: continue
        step = max(5, int(math.ceil((last-start)/float(max_samples_per_symbol))))
        symbol_samples = 0
        for t in range(start, last, step):
            try:
                a = analyze(hist[:t+1], {})
                if not a: continue
                tags = sorted(pattern_tags(a))
                if len(tags) < 2: continue
                outcome = _pattern_outcome(hist, t)
                if outcome is None: continue
                won, final_ret = outcome
                # Pairs and triples only: interpretable and bounded search space.
                for size in (2, 3):
                    for combo in itertools.combinations(tags, size):
                        rec = aggregate.get(combo)
                        if rec is None:
                            rec = [0, 0, 0.0, set()]
                            aggregate[combo] = rec
                        rec[0] += 1
                        rec[1] += 1 if won else 0
                        rec[2] += final_ret
                        rec[3].add(sym)
                symbol_samples += 1
            except Exception:
                continue
        if symbol_samples:
            used_symbols += 1; sample_total += symbol_samples
    return {'aggregate': aggregate, 'symbols': used_symbols, 'samples': sample_total}

def _wilson_lower(wins, count, z=1.96):
    if count <= 0: return 0.0
    p = wins/float(count); den = 1.0 + z*z/count
    center = p + z*z/(2*count)
    margin = z*math.sqrt((p*(1-p)+z*z/(4*count))/count)
    return max(0.0, (center-margin)/den)*100.0

def cross_market_pattern_match(model, current_analysis, min_count=20, min_symbols=5):
    import itertools
    today = sorted(pattern_tags(current_analysis))
    agg = model.get('aggregate', {})
    best = None
    for size in (3, 2):
        for combo in itertools.combinations(today, size):
            rec = agg.get(tuple(combo))
            if not rec: continue
            count, wins, total_ret, symbols = rec
            unique = len(symbols)
            if count < min_count or unique < min_symbols: continue
            rate = 100.0*wins/count
            avg = total_ret/count
            lower = _wilson_lower(wins, count)
            # Confidence bound and breadth matter more than raw hit-rate alone.
            rank = lower + min(unique, 25)*0.55 + max(-8.0, min(8.0, avg))*0.30
            grade = ('شواهد گسترده' if count >= 60 and unique >= 15 and lower >= 45 and avg > 0 else
                     'شواهد قابل‌توجه' if count >= 35 and unique >= 10 and lower >= 35 else
                     'شواهد اولیه')
            item = {'pattern_count':count, 'pattern_wins':wins,
                    'pattern_rate':round(rate,1), 'pattern_avg':round(avg,2),
                    'pattern_text':' + '.join(combo), 'pattern_grade':grade,
                    'pattern_symbols':unique, 'pattern_lower':round(lower,1),
                    'pattern_market_samples':model.get('samples',0),
                    'pattern_market_symbols':model.get('symbols',0),
                    'pattern_scope':'الگوی مشترک بین نمادهای بازار'}
            if best is None or rank > best[0]: best=(rank,item)
    if best: return best[1]
    return {'pattern_count':0,'pattern_wins':0,'pattern_rate':0.0,'pattern_avg':0.0,
            'pattern_text':'الگوی مشترک با نمونه کافی پیدا نشد',
            'pattern_grade':'شواهد ناکافی','pattern_symbols':0,'pattern_lower':0.0,
            'pattern_market_samples':model.get('samples',0),
            'pattern_market_symbols':model.get('symbols',0),
            'pattern_scope':'الگوی مشترک بین نمادهای بازار'}

