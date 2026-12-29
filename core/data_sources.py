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
import html
import json
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

TSI = datetime.timezone(datetime.timedelta(hours=3))
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if os.path.dirname(os.path.abspath(__file__)).endswith("core") else os.path.dirname(os.path.abspath(__file__))

SEC_USER_AGENT = "FinanceBotResearch/2.0 (kutay1kocak@gmail.com)"
WEB_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# Resmi SEC EDGAR CIK Numaraları (Doğrulanmış 29 ABD Hissesi)
SEC_CIK_MAP = {
    "NVDA": "0001045810",
    "AVGO": "0001730168",
    "TSM":  "0001046179",
    "AMD":  "0000002488",
    "AEP":  "0000004904",
    "ASML": "0000937966",
    "VIAV": "0000912093",
    "AAPL": "0000320193",
    "PLTR": "0001321655",
    "MSFT": "0000789019",
    "AMZN": "0001018724",
    "META": "0001326801",
    "GOOGL": "0001652044",
    "CRWD": "0001535527",
    "PANW": "0001327567",
    "MU":   "0000723125",
    "ANET": "0001596532",
    "MRVL": "0001835632",
    "LLY":  "0000059478",
    "UNH":  "0000731766",
    "VRT":  "0001674101",
    "GEV":  "0001996810",
    "CEG":  "0001868275",
    "ETN":  "0001551182",
    "UBER": "0001543151",
    "NOW":  "0001373715",
    "ORCL": "0001341439",
    "INTU": "0000896878",
    "MPWR": "0001280452",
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
    market_kws = (
        "fed", "fomc", "powell", "rate", "interest", "s&p", "nasdaq", "dow", "wall street",
        "stock", "stocks", "market", "markets", "treasury", "yield", "bond", "inflation",
        "cpi", "pce", "gdp", "jobs", "payroll", "unemployment", "earnings", "ai ", "chip",
        "semiconductor", "nvidia", "apple", "microsoft", "tech", "tariff", "oil", "crude",
        "economy", "recession", "rally", "selloff", "equity", "equities", "bank"
    )
    noise_kws = ("spy sheikh", "trump family", "crypto bank", "memecoin", "celebrity", "netflix show", "divorce")
    items = []
    seen = set()
    now_ts = datetime.datetime.now(TSI).timestamp()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
        with urllib.request.urlopen(req, timeout=5) as resp:
            news = json.loads(resp.read().decode("utf-8"))
        for n in news[:35]:
            title = (n.get("headline") or "").strip()
            if not title or title in seen:
                continue
            tl = title.lower()
            if any(nk in tl for nk in noise_kws):
                continue
            if not any(mk in tl for mk in market_kws):
                continue
            ts = n.get("datetime") or 0
            if ts and (now_ts - ts) > (7 * 86400):
                continue
            seen.add(title)
            pub_str = datetime.datetime.fromtimestamp(ts, TSI).strftime("%d.%m.%Y %H:%M TSİ") if ts else ""
            items.append({
                "title": title,
                "source": n.get("source") or "Finnhub",
                "published_at": pub_str,
                "published_ts": ts,
                "link": n.get("url") or "#"
            })
            if len(items) >= limit:
                break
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
        with urllib.request.urlopen(req, timeout=8) as resp:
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

# ---------------------------------------------------------------------------
# 6. HİSSE BAZLI HABER AKIŞI & FİNANSAL DUYGU (SENTIMENT) ANALİZİ (BIST + US)
# ---------------------------------------------------------------------------
_POS_WORDS = (
    "rekor", "yükseliş", "yükseldi", "artırdı", "artış", "al tavsiyesi", "hedef fiyat yüksel",
    "büyüme", "kâr art", "temettü", "sözleşme", "ihale", "anlaşma", "geri alım", "güçlü bilanço",
    "beat", "upgrade", "raises", "raise", "outperform", "overweight", "buy", "bullish", "surge",
    "rally", "record", "strong", "growth", "profit", "contract", "approval", "top pick", "upside",
    "expands", "breakout", "gains", "soars", "boost", "positive"
)
_NEG_WORDS = (
    "düşüş", "düştü", "zarar", "geriledi", "sat tavsiyesi", "hedef fiyat düş", "daralma",
    "soruşturma", "ceza", "dava", "iflas", "risk", "baskı", "satış baskısı", "zayıf bilanço",
    "downgrade", "cut", "cuts", "miss", "misses", "lawsuit", "probe", "investigation", "weak",
    "sell", "underperform", "bearish", "slump", "drop", "plunge", "warning", "recall", "tariff",
    "decline", "loss", "delay", "shortfall", "grilled", "scrutiny", "headwind"
)

def score_headlines_sentiment(headlines):
    """Haber başlıklarından 0-100 arası (50=Nötr) finansal duygu skoru üretir."""
    if not headlines:
        return 50.0, "Nötr (Veri Yok)"
    pos_hits = 0
    neg_hits = 0
    for h in headlines:
        txt = (h.get("title") or "").lower()
        p_match = sum(1 for w in _POS_WORDS if w in txt)
        n_match = sum(1 for w in _NEG_WORDS if w in txt)
        pos_hits += min(p_match, 3)
        neg_hits += min(n_match, 3)
    raw = 50.0 + (pos_hits - neg_hits) * 6.5
    score = round(max(20.0, min(85.0, raw)), 1)
    if score >= 60.0:
        label = "Pozitif"
    elif score <= 40.0:
        label = "Negatif"
    else:
        label = "Nötr"
    return score, label

# Hisse bazlı haber alaka filtresi için sembol/şirket takma ad sözlüğü (51 Hisse/ETF)
STOCK_NEWS_ALIASES = {
    # US
    "NVDA": ("nvda", "nvidia"),
    "AVGO": ("avgo", "broadcom"),
    "ASML": ("asml",),
    "TSM": ("tsm", "tsmc", "taiwan semiconductor"),
    "AAPL": ("aapl", "apple", "iphone", "tim cook"),
    "AMD": ("amd", "advanced micro", "lisa su"),
    "PLTR": ("pltr", "palantir"),
    "AEP": ("aep", "american electric power"),
    "VIAV": ("viav", "viavi"),
    "BBH": ("bbh", "biotech", "biotechnology", "amgen", "gilead", "vertex"),
    "IBB": ("ibb", "biotech", "biotechnology", "pharma"),
    "KOID": ("koid", "humanoid", "robotics", "robot"),
    "IWM": ("iwm", "russell 2000", "small-cap", "small cap"),
    "XBI": ("xbi", "biotech", "biotechnology"),
    "GRID": ("grid", "smart grid", "power grid", "grid equipment", "eaton", "schneider", "abb"),
    "MSFT": ("msft", "microsoft", "azure", "satya nadella"),
    "AMZN": ("amzn", "amazon", "aws", "andy jassy"),
    "META": ("meta", "facebook", "instagram", "whatsapp", "zuckerberg"),
    "GOOGL": ("googl", "goog", "alphabet", "google", "waymo", "gemini"),
    "CRWD": ("crwd", "crowdstrike"),
    "PANW": ("panw", "palo alto networks", "palo alto"),
    "MU": ("mu", "micron"),
    "ANET": ("anet", "arista"),
    "MRVL": ("mrvl", "marvell"),
    "LLY": ("lly", "eli lilly", "lilly", "zepbound", "mounjaro"),
    "UNH": ("unh", "unitedhealth", "optum"),
    "VRT": ("vrt", "vertiv"),
    "GEV": ("gev", "ge vernova", "vernova"),
    "CEG": ("ceg", "constellation energy"),
    "ETN": ("etn", "eaton"),
    "UBER": ("uber",),
    "NOW": ("now", "servicenow"),
    "ORCL": ("orcl", "oracle"),
    "INTU": ("intu", "intuit", "turbotax", "quickbooks"),
    "MPWR": ("mpwr", "monolithic power"),
    # BIST
    "ASELS": ("asels", "aselsan"),
    "TCELL": ("tcell", "turkcell"),
    "TUPRS": ("tuprs", "tüpraş", "tupras"),
    "THYAO": ("thyao", "türk hava yolları", "turk hava yollari", "thy "),
    "HALKB": ("halkb", "halkbank", "halk bank"),
    "ENJSA": ("enjsa", "enerjisa"),
    "AKBNK": ("akbnk", "akbank"),
    "GARAN": ("garan", "garanti bbva", "garanti bank"),
    "KCHOL": ("kchol", "koç holding", "koc holding"),
    "SAHOL": ("sahol", "sabancı holding", "sabanci holding"),
    "BIMAS": ("bimas", "bim ", "b.i.m", "bim birleşik"),
    "MGROS": ("mgros", "migros"),
    "FROTO": ("froto", "ford otosan", "ford otomotiv"),
    "TAVHL": ("tavhl", "tav havaliman", "tav "),
    "YKBNK": ("ykbnk", "yapı kredi", "yapi kredi"),
    "AKSEN": ("aksen", "aksa enerji"),
}

_SPAM_NEWS_PATTERNS = (
    "tahmini — 2027 için fiyat hedefi",
    "tahmini - 2027 için fiyat hedefi",
    "tahmini — 2026 için fiyat hedefi",
)

def _is_headline_relevant(title, clean_sym, company_name=""):
    """Haber başlığının gerçekten ilgili hisse/şirket hakkında olduğunu doğrular; genel gürültü, toplu KAP dökümü ve SEO spamını eler."""
    import re
    if not title:
        return False
    tl = title.lower()
    if any(sp in tl for sp in _SPAM_NEWS_PATTERNS):
        return False
    # Yıldızlı toplu sembol dökümü başlıklarını ele (örn. ***AGESA* *ASELS* *BIMAS* ...)
    if title.strip().startswith("***") or len(re.findall(r"\*[a-z0-9]{3,6}\*", tl)) >= 3:
        return False

    aliases = list(STOCK_NEWS_ALIASES.get(clean_sym, (clean_sym.lower(),)))
    if company_name:
        first_w = company_name.split()[0].lower().strip(".,()")
        if len(first_w) >= 4 and first_w not in ("türkiye", "turkiye", "american", "first", "ishares", "spdr", "vaneck", "kraneshares"):
            aliases.append(first_w)

    for alias in aliases:
        a = alias.strip().lower()
        if not a:
            continue
        # Kısa sembollerde (<=4 karakter, örn. MU, NOW, AMD, AEP, TSM, LLY, UNH, VRT, GEV, CEG, ETN) tam kelime sınırı kontrolü
        if len(a) <= 4 and " " not in a:
            if a == "now":
                # İngilizce "now" kelimesi her başlıkta geçer; yalnızca "(NOW)" veya "ServiceNow" eşleşsin
                if re.search(r"\(\s*now\s*\)|\bservicenow\b", tl):
                    return True
            elif re.search(rf"(?<![a-z0-9çğıöşü]){re.escape(a)}(?![a-z0-9çğıöşü])", tl):
                return True
        else:
            if a in tl:
                return True
    return False

def _fetch_finnhub_company_news(symbol, company_name="", limit=3, max_age_days=21):
    api_key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not api_key or ".IS" in symbol:
        return []
    end_d = datetime.datetime.now(TSI).date()
    start_d = end_d - datetime.timedelta(days=max_age_days)
    url = (
        f"https://finnhub.io/api/v1/company-news?symbol={urllib.parse.quote(symbol)}"
        f"&from={start_d.isoformat()}&to={end_d.isoformat()}&token={urllib.parse.quote(api_key)}"
    )
    items = []
    now_ts = datetime.datetime.now(TSI).timestamp()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
        with urllib.request.urlopen(req, timeout=8) as resp:
            arr = json.loads(resp.read().decode("utf-8"))
        for n in arr[:30]:
            title = (n.get("headline") or "").strip()
            if not _is_headline_relevant(title, symbol.upper(), company_name):
                continue
            ts = n.get("datetime") or 0
            if ts and (now_ts - ts) > (max_age_days * 86400):
                continue
            pub_str = datetime.datetime.fromtimestamp(ts, TSI).strftime("%d.%m %H:%M TSİ") if ts else ""
            items.append({
                "title": title,
                "source": n.get("source") or "Finnhub",
                "published_at": pub_str,
                "published_ts": ts,
                "link": n.get("url") or "#"
            })
            if len(items) >= limit:
                break
    except Exception:
        pass
    return items

def _fetch_yahoo_ticker_news(symbol, company_name="", limit=3, max_age_days=21):
    url = f"https://query2.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(symbol)}&quotesCount=0&newsCount=12"
    items = []
    seen = set()
    now_ts = datetime.datetime.now(TSI).timestamp()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
        with urllib.request.urlopen(req, timeout=8) as resp:
            arr = json.loads(resp.read().decode("utf-8")).get("news", [])
        for n in arr:
            title = (n.get("title") or "").strip()
            if not title or title in seen:
                continue
            if not _is_headline_relevant(title, symbol.replace(".IS", "").upper(), company_name):
                continue
            ts = n.get("providerPublishTime") or 0
            if ts and (now_ts - ts) > (max_age_days * 86400):
                continue
            seen.add(title)
            pub_str = datetime.datetime.fromtimestamp(ts, TSI).strftime("%d.%m %H:%M TSİ") if ts else ""
            items.append({
                "title": title,
                "source": n.get("publisher") or "Yahoo Finance",
                "published_at": pub_str,
                "published_ts": ts,
                "link": n.get("link") or "#"
            })
            if len(items) >= limit:
                break
    except Exception:
        pass
    return items

def _fetch_google_stock_rss(query, clean_sym="", company_name="", is_bist=False, limit=3, max_age_days=21):
    q_fresh = f"{query} when:{max_age_days}d"
    if is_bist:
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q_fresh)}&hl=tr&gl=TR&ceid=TR:tr"
    else:
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q_fresh)}&hl=en-US&gl=US&ceid=US:en"
    items = []
    seen = set()
    now_ts = datetime.datetime.now(TSI).timestamp()
    try:
        import email.utils
        req = urllib.request.Request(url, headers={"User-Agent": WEB_USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as resp:
            root = ET.fromstring(resp.read())
        for it in root.findall(".//item")[:20]:
            raw_title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "#").strip()
            pub_raw = (it.findtext("pubDate") or "").strip()
            src_el = it.find("source")
            src = src_el.text.strip() if (src_el is not None and src_el.text) else ""
            title = raw_title
            if " - " in raw_title:
                parts = raw_title.rsplit(" - ", 1)
                title = parts[0].strip()
                if not src:
                    src = parts[1].strip()
            if not title or title in seen:
                continue
            if clean_sym and not _is_headline_relevant(title, clean_sym, company_name):
                continue
            pub_str = ""
            pub_ts = 0.0
            if pub_raw:
                try:
                    dt = email.utils.parsedate_to_datetime(pub_raw).astimezone(TSI)
                    pub_ts = dt.timestamp()
                    if (now_ts - pub_ts) > (max_age_days * 86400):
                        continue
                    pub_str = dt.strftime("%d.%m %H:%M TSİ")
                except Exception:
                    pub_str = pub_raw[:16]
            seen.add(title)
            items.append({
                "title": title,
                "source": src or ("BIST Haber" if is_bist else "US Market News"),
                "published_at": pub_str,
                "published_ts": pub_ts,
                "link": link
            })
            if len(items) >= limit:
                break
    except Exception:
        pass
    return items

def fetch_stock_news_and_sentiment(symbol, company_name="", is_bist=False, limit=3):
    """
    Hisse bazlı son haberleri (BIST: Google News TR; US: Finnhub + Yahoo + Google News US) çeker,
    alaka & tazelik filtresinden geçirir (<=21 gün, spam temizliği) ve 0-100 duygu skoru döndürür.
    """
    clean_sym = symbol.replace(".IS", "").upper()
    headlines = []
    seen = set()

    def _add(rows):
        for r in rows:
            t = (r.get("title") or "").strip()
            if t and t not in seen:
                seen.add(t)
                headlines.append(r)

    if is_bist:
        aliases = STOCK_NEWS_ALIASES.get(clean_sym, ())
        primary_name = aliases[1] if len(aliases) > 1 else (company_name.split()[0] if company_name else clean_sym)
        q = f'"{clean_sym}" OR "{primary_name}" hisse OR bilanço OR hedef fiyat OR borsa'
        _add(_fetch_google_stock_rss(q, clean_sym=clean_sym, company_name=company_name, is_bist=True, limit=limit, max_age_days=21))
        if len(headlines) < limit:
            # Son 21 günde yeterli başlık bulunamadıysa pencereyi 45 güne genişlet (hâlâ alaka filtreli, spam hariç)
            _add(_fetch_google_stock_rss(q, clean_sym=clean_sym, company_name=company_name, is_bist=True, limit=limit, max_age_days=45))
    else:
        _add(_fetch_finnhub_company_news(clean_sym, company_name=company_name, limit=limit, max_age_days=21))
        if len(headlines) < limit:
            _add(_fetch_yahoo_ticker_news(clean_sym, company_name=company_name, limit=limit, max_age_days=21))
        if len(headlines) < limit:
            aliases = STOCK_NEWS_ALIASES.get(clean_sym, ())
            brand = aliases[1] if len(aliases) > 1 else clean_sym
            q = f'"{clean_sym}" OR "{brand}" stock OR earnings OR analyst'
            _add(_fetch_google_stock_rss(q, clean_sym=clean_sym, company_name=company_name, is_bist=False, limit=limit, max_age_days=21))

    # En yeniden en eskiye sırala ve iç zaman damgası anahtarını temizle
    headlines.sort(key=lambda x: x.get("published_ts", 0), reverse=True)
    top_news = []
    for h in headlines[:limit]:
        top_news.append({
            "title": html.unescape(h["title"]).strip(),
            "source": html.unescape(h["source"]).strip(),
            "published_at": h["published_at"],
            "link": h["link"]
        })
    score, label = score_headlines_sentiment(top_news)
    return {
        "news": top_news,
        "sentiment_score": score,
        "sentiment_label": label,
        "headline_count": len(top_news)
    }
