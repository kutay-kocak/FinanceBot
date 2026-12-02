#!/usr/bin/env python3
"""
Antigravity Finans Otomasyonu - Çoklu Resmi Veri Kaynağı Modülü (core/data_sources.py)
- SEC EDGAR API (Anahtarsız, resmi ABD 10-Q/10-K XBRL bilanço ve 8-K bildirimleri)
- KAP Bildirim Akışı (Anahtarsız, resmi BIST şirket bildirimleri)
- TCMB EVDS 3 API (TCMB_EVDS_API_KEY env/secret ile resmi kur, faiz ve enflasyon)
- Finnhub API (FINNHUB_API_KEY env/secret ile gerçek zamanlı ABD fiyat ve hisse haberleri)
- FRED API (FRED_API_KEY env/secret ile resmi ABD 10Y tahvil ve Fed Funds verisi)
"""

import datetime
import json
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

TSI = datetime.timezone(datetime.timedelta(hours=3))
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if os.path.dirname(os.path.abspath(__file__)).endswith("core") else os.path.dirname(os.path.abspath(__file__))

SEC_USER_AGENT = "FinanceBotResearch/2.0 (kutay1kocak@gmail.com)"
WEB_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# Resmi SEC EDGAR CIK Numaraları (ABD Hisseleri)
SEC_CIK_MAP = {
    "NVDA": "0001045810",
    "AVGO": "0001730168",
    "AAPL": "0000320193",
    "MSFT": "0000789019",
    "AMD":  "0000002488",
    "PLTR": "0001321655",
    "TSM":  "0001046179",
}

def load_local_env():
    """Yerel .env dosyası varsa ortam değişkenlerine yükler (Git'e asla commit edilmez)."""
    env_path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and v and k not in os.environ:
                    os.environ[k] = v
    except Exception:
        pass

load_local_env()

def get_active_sources_status():
    return {
        "sec_edgar": True,
        "kap_rss": True,
        "yahoo_finance": True,
        "tcmb_evds": bool(os.environ.get("TCMB_EVDS_API_KEY")),
        "finnhub": bool(os.environ.get("FINNHUB_API_KEY")),
        "fred": bool(os.environ.get("FRED_API_KEY")),
    }

# ---------------------------------------------------------------------------
# 1. SEC EDGAR API (ANAHTARSIZ - ABD Resmi Bilanço & 8-K Bildirimleri)
# ---------------------------------------------------------------------------
def fetch_sec_edgar_fundamentals(symbol):
    cik = SEC_CIK_MAP.get(symbol.upper())
    if not cik:
        return None
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=7) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        us_gaap = data.get("facts", {}).get("us-gaap", {})

        def latest_two_annual_or_q(tags):
            for tag in tags:
                units = us_gaap.get(tag, {}).get("units", {}).get("USD", [])
                if not units:
                    continue
                # 10-K veya 10-Q kayıtlarını al, tarihe göre sırala
                filtered = [u for u in units if u.get("form") in ("10-K", "10-Q") and u.get("val") is not None]
                if not filtered:
                    continue
                filtered.sort(key=lambda x: x.get("end", ""), reverse=True)
                # Aynı dönem tekrarlarını temizle
                uniq = []
                seen_end = set()
                for u in filtered:
                    end_d = u.get("end", "")
                    if end_d not in seen_end:
                        seen_end.add(end_d)
                        uniq.append(u)
                    if len(uniq) >= 5:
                        break
                if uniq:
                    return uniq
            return []

        rev_list = latest_two_annual_or_q([
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet"
        ])
        ni_list = latest_two_annual_or_q(["NetIncomeLoss"])
        cash_list = latest_two_annual_or_q(["CashAndCashEquivalentsAtCarryingValue"])

        rev_growth_pct = None
        if len(rev_list) >= 2 and rev_list[1]["val"] and rev_list[1]["val"] > 0:
            rev_growth_pct = round(((rev_list[0]["val"] - rev_list[1]["val"]) / abs(rev_list[1]["val"])) * 100, 1)

        net_margin_pct = None
        if rev_list and ni_list and rev_list[0]["val"] and rev_list[0]["val"] > 0:
            net_margin_pct = round((ni_list[0]["val"] / rev_list[0]["val"]) * 100, 1)

        # Fundamental kalite puanı (0-100)
        score = 65
        if rev_growth_pct is not None:
            if rev_growth_pct >= 15:
                score += 18
            elif rev_growth_pct >= 5:
                score += 10
            elif rev_growth_pct < 0:
                score -= 12
        if net_margin_pct is not None:
            if net_margin_pct >= 20:
                score += 14
            elif net_margin_pct >= 10:
                score += 8
            elif net_margin_pct < 0:
                score -= 15
        score = max(25, min(98, score))

        last_period = rev_list[0].get("end", "--") if rev_list else (ni_list[0].get("end", "--") if ni_list else "--")
        return {
            "source": "SEC EDGAR XBRL",
            "last_period": last_period,
            "revenue_growth_pct": rev_growth_pct,
            "net_margin_pct": net_margin_pct,
            "cash_usd_b": round(cash_list[0]["val"] / 1e9, 2) if cash_list else None,
            "fundamental_score": score
        }
    except Exception:
        return None

# ---------------------------------------------------------------------------
# 2. TCMB EVDS 3 API (Resmi Türkiye Makro: Kur, Politika Faizi, Enflasyon)
# ---------------------------------------------------------------------------
def fetch_tcmb_evds_macro():
    api_key = os.environ.get("TCMB_EVDS_API_KEY", "").strip()
    if not api_key:
        return None

    end_dt = datetime.datetime.now(TSI)
    start_dt = end_dt - datetime.timedelta(days=45)
    s_str = start_dt.strftime("%d-%m-%Y")
    e_str = end_dt.strftime("%d-%m-%Y")

    # EVDS 3: TP.DK.USD.A.YTL (USD/TRY), TP.FG.J0 (TÜFE Endeks)
    series = "TP.DK.USD.A.YTL-TP.FG.J0"
    urls = [
        f"https://evds3.tcmb.gov.tr/igmevdsms-dis/series={series}&startDate={s_str}&endDate={e_str}&type=json",
        f"https://evds2.tcmb.gov.tr/service/evds/series={series}&startDate={s_str}&endDate={e_str}&type=json",
    ]
    payload = None
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"key": api_key, "User-Agent": WEB_USER_AGENT})
            with urllib.request.urlopen(req, timeout=6) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if payload and payload.get("items"):
                break
        except Exception:
            continue
    if not payload:
        return None
    try:
        items = payload.get("items", [])
        usd_val = None
        cpi_val = None
        for row in reversed(items):
            if usd_val is None and row.get("TP_DK_USD_A_YTL"):
                try:
                    usd_val = round(float(row["TP_DK_USD_A_YTL"]), 2)
                except Exception:
                    pass
            if cpi_val is None and row.get("TP_FG_J0"):
                try:
                    cpi_val = round(float(row["TP_FG_J0"]), 2)
                except Exception:
                    pass
            if usd_val is not None and cpi_val is not None:
                break
        return {
            "source": "TCMB EVDS 3 (Resmi API)",
            "usd_try": usd_val,
            "cpi_index": cpi_val,
            "fetched_at": end_dt.strftime("%Y-%m-%d %H:%M TSİ")
        }
    except Exception:
        return None

# ---------------------------------------------------------------------------
# 3. FRED API (Resmi ABD 10Y Tahvil & Fed Funds)
# ---------------------------------------------------------------------------
def fetch_fred_macro():
    api_key = os.environ.get("FRED_API_KEY", "").strip()
    if not api_key:
        return None

    out = {"source": "FRED (St. Louis Fed)"}
    for label, sid in (("us_10y", "DGS10"), ("fed_funds", "DFF")):
        url = (
            f"https://api.stlouisfed.org/fred/series/observations"
            f"?series_id={sid}&api_key={urllib.parse.quote(api_key)}&file_type=json&sort_order=desc&limit=5"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
            with urllib.request.urlopen(req, timeout=5) as resp:
                obs = json.loads(resp.read().decode("utf-8")).get("observations", [])
            for o in obs:
                val = o.get("value", ".")
                if val != ".":
                    out[label] = round(float(val), 2)
                    break
        except Exception:
            pass
    return out if len(out) > 1 else None

# ---------------------------------------------------------------------------
# 4. FINNHUB API (Gerçek Zamanlı ABD Fiyat & Hisse Bazlı Haberler)
# ---------------------------------------------------------------------------
def fetch_finnhub_quote(symbol):
    api_key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not api_key or ".IS" in symbol:
        return None, None
    url = f"https://finnhub.io/api/v1/quote?symbol={urllib.parse.quote(symbol)}&token={urllib.parse.quote(api_key)}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
        with urllib.request.urlopen(req, timeout=4) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        c = d.get("c")
        dp = d.get("dp")
        if c and c > 0 and c != 100.0:
            return round(float(c), 2), round(float(dp or 0.0), 2)
    except Exception:
        pass
    return None, None

def fetch_finnhub_market_news(limit=4):
    api_key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not api_key:
        return []
    url = f"https://finnhub.io/api/v1/news?category=general&token={urllib.parse.quote(api_key)}"
    items = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
        with urllib.request.urlopen(req, timeout=4) as resp:
            news = json.loads(resp.read().decode("utf-8"))
        for n in news[:limit]:
            ts = n.get("datetime")
            pub_str = datetime.datetime.fromtimestamp(ts, TSI).strftime("%d.%m.%Y %H:%M TSİ") if ts else ""
            items.append({
                "title": (n.get("headline") or "").strip(),
                "source": n.get("source") or "Finnhub",
                "published_at": pub_str,
                "link": n.get("url") or "#"
            })
    except Exception:
        pass
    return items

# ---------------------------------------------------------------------------
# 5. KAP (Kamuyu Aydınlatma Platformu) BIST Bildirim Akışı
# ---------------------------------------------------------------------------
def fetch_kap_disclosures(limit=4):
    url = "https://www.kap.org.tr/tr/rss/sirket-bildirim-rss"
    items = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
        with urllib.request.urlopen(req, timeout=4) as resp:
            root = ET.fromstring(resp.read())
        for it in root.findall(".//item")[:limit]:
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "https://www.kap.org.tr").strip()
            pub = (it.findtext("pubDate") or "").strip()[:16]
            if title:
                items.append({
                    "title": title,
                    "source": "KAP (Resmi)",
                    "published_at": pub,
                    "link": link
                })
    except Exception:
        pass
    return items
