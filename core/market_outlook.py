#!/usr/bin/env python3
"""
Antigravity Finans Otomasyonu - Canlı Piyasa Görünümü, Makro Göstergeler & Haber Akışı (core/market_outlook.py)
- BIST 100 (XU100.IS), USD/TRY (TRY=X), VIX (^VIX), ABD 10Y Tahvil (^TNX), S&P 500 (^GSPC) ve NASDAQ (^IXIC)
  canlı piyasa verilerini çeker.
- BIST ve ABD piyasaları için canlı Türkçe finans haber başlıklarını (Google News Finans RSS) derler.
- Resmi TCMB PPK (10 Aralık 2026) ve FED FOMC (8-9 Aralık 2026) takvimleriyle 7/30 günlük görünüm üretir.
"""

import datetime
import email.utils
import html
import json
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

try:
    from core import fed_rate_tracker
    from core import data_sources
    from core import quant_model
except ImportError:
    import fed_rate_tracker
    import data_sources
    import quant_model

TSI = datetime.timezone(datetime.timedelta(hours=3))
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"

def _fetch_macro_quote(symbol):
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=1d&interval=5m"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=8) as r:
            meta = json.loads(r.read().decode("utf-8"))["chart"]["result"][0]["meta"]
            p = meta.get("regularMarketPrice")
            pc = meta.get("chartPreviousClose")
            ch = round(((p - pc) / pc) * 100, 2) if (p and pc) else 0.0
            return round(p, 2) if p else None, ch
    except Exception:
        return None, 0.0

def _fetch_index_daily_bars(symbol):
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=1y&interval=1d"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as r:
            res = json.loads(r.read().decode("utf-8"))["chart"]["result"][0]
        ts = res.get("timestamp", [])
        q = res.get("indicators", {}).get("quote", [{}])[0]
        closes = q.get("close", [])
        highs = q.get("high", [])
        lows = q.get("low", [])
        bars = []
        for i in range(len(ts)):
            c = closes[i] if i < len(closes) else None
            if c is not None and c > 0:
                bars.append({
                    "time": ts[i],
                    "close": round(float(c), 2),
                    "high": round(float(highs[i] or c), 2) if i < len(highs) else round(float(c), 2),
                    "low": round(float(lows[i] or c), 2) if i < len(lows) else round(float(c), 2)
                })
        return bars
    except Exception:
        return []

def _build_trend_summary(symbol_label, bars):
    prof = quant_model.compute_trend_profile(bars, vade="Orta Vade")
    return {
        "benchmark": symbol_label,
        "short": {
            "window": "Kısa Vade (5-20g)",
            "label": prof["short_label"],
            "score": prof["short_score"],
            "ret_pct": prof["ret_20d_pct"],
            "ret_5d_pct": prof["ret_5d_pct"]
        },
        "medium": {
            "window": "Orta Vade (20-60g)",
            "label": prof["medium_label"],
            "score": prof["medium_score"],
            "ret_pct": prof["ret_60d_pct"]
        },
        "long": {
            "window": "Uzun Vade (60-200g)",
            "label": prof["long_label"],
            "score": prof["long_score"],
            "ret_pct": prof["ret_120d_pct"]
        }
    }

def _fetch_yahoo_news_fallback(symbols, limit=4):
    items = []
    seen = set()
    for sym in symbols:
        url = f"https://query2.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(sym)}&quotesCount=0&newsCount=3"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=4) as r:
                news_list = json.loads(r.read().decode("utf-8")).get("news", [])
                for n in news_list:
                    title = (n.get("title") or "").strip()
                    if not title or title in seen:
                        continue
                    seen.add(title)
                    ts = n.get("providerPublishTime")
                    pub_str = datetime.datetime.fromtimestamp(ts, TSI).strftime("%d.%m.%Y %H:%M TSİ") if ts else ""
                    items.append({
                        "title": title,
                        "source": n.get("publisher") or "Yahoo Finance",
                        "published_at": pub_str,
                        "link": n.get("link") or "#"
                    })
                    if len(items) >= limit:
                        return items
        except Exception:
            pass
    return items

_MARKET_NOISE_PATTERNS = (
    "police", "blast", "building collapse", "murder", "shooting", "homicide",
    "prediction markets", "wagers", "betting", "gambling", "k-pop", "celebrity",
    "spy sheikh", "trump family", "crypto bank", "memecoin", "divorce", "horoscope",
    "siber saldırı teyakkuzunda", "cinayet", "depremde", "magazin"
)

def _is_market_noise(title):
    tl = (title or "").lower()
    return any(nk in tl for nk in _MARKET_NOISE_PATTERNS)

def _fetch_direct_rss(url, source_label, keywords=None, limit=3, timeout=10):
    items = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            root = ET.fromstring(r.read())
        for item in root.findall(".//item"):
            title = html.unescape((item.findtext("title") or "").strip())
            if not title or _is_market_noise(title):
                continue
            link = (item.findtext("link") or "#").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()
            pub_str = ""
            if pub_raw:
                try:
                    dt = email.utils.parsedate_to_datetime(pub_raw).astimezone(TSI)
                    pub_str = dt.strftime("%d.%m.%Y %H:%M TSİ")
                except Exception:
                    pub_str = pub_raw[:16]
            entry = {
                "title": title,
                "source": source_label,
                "published_at": pub_str,
                "link": link
            }
            if not keywords or any(kw in title.lower() for kw in keywords):
                items.append(entry)
                if len(items) >= limit:
                    return items
    except Exception:
        pass
    return items[:limit]

def _fetch_bloomberght_bist_fallback(limit=3):
    """BIST ve Türkiye ekonomisi için güvenilir doğrudan Türkçe RSS kaynakları (Bloomberg HT + Ekonomim + Dünya)."""
    keywords = ("borsa", "bist", "tcmb", "faiz", "enflasyon", "dolar", "hisse", "banka", "ekonomi", "sanayi", "thy", "tüpraş", "aselsan", "koç", "turkcell")
    merged = []
    seen = set()
    for url, lbl in (
        ("https://www.bloomberght.com/rss", "Bloomberg HT"),
        ("https://www.ekonomim.com/rss", "Ekonomim"),
        ("https://www.dunya.com/rss", "Dünya"),
    ):
        for it in _fetch_direct_rss(url, lbl, keywords=keywords, limit=2, timeout=10):
            if it["title"] not in seen:
                seen.add(it["title"])
                merged.append(it)
            if len(merged) >= limit:
                return merged
    return merged[:limit]

def _fetch_us_direct_rss(limit=3):
    """ABD piyasaları için doğrudan CNBC & MarketWatch RSS akışları."""
    keywords = ("fed", "rate", "stock", "s&p", "nasdaq", "dow", "market", "yield", "treasury", "inflation", "ai", "chip", "earnings", "nvidia", "apple")
    merged = []
    seen = set()
    for url, lbl in (
        ("https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258", "CNBC"),
        ("https://feeds.content.dowjones.io/public/rss/mw_topstories", "MarketWatch"),
    ):
        for it in _fetch_direct_rss(url, lbl, keywords=keywords, limit=2, timeout=10):
            if it["title"] not in seen:
                seen.add(it["title"])
                merged.append(it)
            if len(merged) >= limit:
                return merged
    return merged[:limit]

def _parse_pub_ts(pub_str):
    if not pub_str:
        return 0.0
    for fmt in ("%d.%m.%Y %H:%M TSİ", "%d.%m.%Y %H:%M"):
        try:
            return datetime.datetime.strptime(pub_str.strip(), fmt).replace(tzinfo=TSI).timestamp()
        except Exception:
            pass
    try:
        return email.utils.parsedate_to_datetime(pub_str).astimezone(TSI).timestamp()
    except Exception:
        return 0.0

def _fetch_rss_headlines(query, fallback_symbols=None, limit=3, is_bist=False, max_age_days=7):
    q_fresh = f"{query} when:{max_age_days}d"
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q_fresh)}&hl=tr&gl=TR&ceid=TR:tr"
    headlines = []
    now_ts = datetime.datetime.now(TSI).timestamp()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10) as r:
            root = ET.fromstring(r.read())
            for item in root.findall(".//item")[:20]:
                raw_title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_raw = (item.findtext("pubDate") or "").strip()
                source_el = item.find("source")
                source_name = source_el.text.strip() if (source_el is not None and source_el.text) else ""

                clean_title = raw_title
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    clean_title = parts[0].strip()
                    if not source_name:
                        source_name = parts[1].strip()

                pub_str = ""
                pub_ts = 0.0
                if pub_raw:
                    try:
                        dt = email.utils.parsedate_to_datetime(pub_raw).astimezone(TSI)
                        pub_ts = dt.timestamp()
                        if (now_ts - pub_ts) > (max_age_days * 86400):
                            continue
                        pub_str = dt.strftime("%d.%m.%Y %H:%M TSİ")
                    except Exception:
                        pub_str = pub_raw[:16]

                if clean_title:
                    headlines.append({
                        "title": clean_title,
                        "source": source_name or "Finans Haber",
                        "published_at": pub_str,
                        "published_ts": pub_ts,
                        "link": link
                    })
                if len(headlines) >= limit * 2:
                    break
    except Exception:
        pass

    headlines.sort(key=lambda x: x.get("published_ts", 0), reverse=True)
    headlines = headlines[:limit]

    if not headlines and is_bist:
        headlines = _fetch_bloomberght_bist_fallback(limit=limit)
    if not headlines and not is_bist:
        headlines = _fetch_us_direct_rss(limit=limit)
    if not headlines and fallback_symbols:
        headlines = _fetch_yahoo_news_fallback(fallback_symbols, limit=limit)
    return headlines

TCMB_PPK_SCHEDULE_2027 = [
    (datetime.date(2027, 1, 21), "21 Ocak 2027 (Perşembe) • 14:00 TSİ"),
    (datetime.date(2027, 3, 18), "18 Mart 2027 (Perşembe) • 14:00 TSİ"),
    (datetime.date(2027, 4, 22), "22 Nisan 2027 (Perşembe) • 14:00 TSİ"),
    (datetime.date(2027, 6, 10), "10 Haziran 2027 (Perşembe) • 14:00 TSİ"),
    (datetime.date(2027, 7, 22), "22 Temmuz 2027 (Perşembe) • 14:00 TSİ"),
    (datetime.date(2027, 9, 16), "16 Eylül 2027 (Perşembe) • 14:00 TSİ"),
    (datetime.date(2027, 10, 21), "21 Ekim 2027 (Perşembe) • 14:00 TSİ"),
    (datetime.date(2027, 12, 16), "16 Aralık 2027 (Perşembe) • 14:00 TSİ"),
]

def _get_next_ppk_str(today_d):
    for d, lbl in TCMB_PPK_SCHEDULE_2027:
        if d >= today_d:
            days_left = (d - today_d).days
            return lbl, days_left
    return TCMB_PPK_SCHEDULE_2027[-1][1], 0

def get_market_outlook():
    now_tsi = datetime.datetime.now(TSI)
    now_str = now_tsi.strftime("%Y-%m-%d %H:%M TSİ")

    macro_symbols = ["XU100.IS", "TRY=X", "^VIX", "^TNX", "^GSPC", "^IXIC"]
    quotes = {}
    bist_news = []
    us_news = []

    with ThreadPoolExecutor(max_workers=12) as ex:
        q_futures = {sym: ex.submit(_fetch_macro_quote, sym) for sym in macro_symbols}
        bist_bars_fut = ex.submit(_fetch_index_daily_bars, "XU100.IS")
        sp_bars_fut = ex.submit(_fetch_index_daily_bars, "^GSPC")
        bist_news_fut = ex.submit(_fetch_rss_headlines, "Borsa İstanbul OR BIST 100 OR TCMB faiz", ["THYAO.IS", "TUPRS.IS", "GARAN.IS"], 3, True)
        bist_direct_fut = ex.submit(_fetch_bloomberght_bist_fallback, 2)
        us_news_fut = ex.submit(_fetch_rss_headlines, "Fed faiz OR Wall Street OR Nasdaq OR ABD borsaları", ["SPY", "NVDA", "AVGO", "IWM"], 3, False)
        us_direct_fut = ex.submit(_fetch_us_direct_rss, 2)
        evds_fut = ex.submit(data_sources.fetch_tcmb_evds_macro)
        fred_fut = ex.submit(data_sources.fetch_fred_macro)
        fh_news_fut = ex.submit(data_sources.fetch_finnhub_market_news, 2)
        kap_fut = ex.submit(data_sources.fetch_kap_disclosures, 1)

        for sym, fut in q_futures.items():
            try:
                quotes[sym] = fut.result()
            except Exception:
                quotes[sym] = (None, 0.0)
        try:
            bist_bars = bist_bars_fut.result()
        except Exception:
            bist_bars = []
        try:
            sp_bars = sp_bars_fut.result()
        except Exception:
            sp_bars = []
        try:
            bist_news = bist_news_fut.result()
        except Exception:
            bist_news = []
        try:
            b_direct = bist_direct_fut.result()
            if b_direct:
                seen_b = {x["title"] for x in bist_news}
                for it in b_direct:
                    if it["title"] not in seen_b:
                        bist_news.append(it)
                        seen_b.add(it["title"])
        except Exception:
            pass
        try:
            us_news = us_news_fut.result()
        except Exception:
            us_news = []
        try:
            u_direct = us_direct_fut.result()
            if u_direct:
                seen_u = {x["title"] for x in us_news}
                for it in u_direct:
                    if it["title"] not in seen_u:
                        us_news.append(it)
                        seen_u.add(it["title"])
        except Exception:
            pass
        try:
            evds_data = evds_fut.result()
        except Exception:
            evds_data = None
        try:
            fred_data = fred_fut.result()
        except Exception:
            fred_data = None
        try:
            fh_news = fh_news_fut.result()
            if fh_news:
                us_news = (fh_news + us_news)
        except Exception:
            pass
        try:
            kap_items = kap_fut.result()
            if kap_items:
                bist_news = (kap_items + bist_news)
        except Exception:
            pass

    # En taze ve alakasız gürültüden arındırılmış en önemli 3 başlık (<= 7 gün öncelikli, en yeniden eskiye)
    now_ts = now_tsi.timestamp()
    def _rank_fresh_news(items, max_days=7):
        uniq = {}
        for it in items:
            t = html.unescape((it.get("title") or "").strip())
            if not t or t in uniq or _is_market_noise(t):
                continue
            ts = it.get("published_ts") or _parse_pub_ts(it.get("published_at", ""))
            uniq[t] = {
                "title": t,
                "source": html.unescape(it.get("source") or "Finans Haber").strip(),
                "published_at": it.get("published_at") or "",
                "link": it.get("link") or "#",
                "_ts": ts
            }
        all_rows = sorted(uniq.values(), key=lambda x: x["_ts"], reverse=True)
        fresh = [r for r in all_rows if r["_ts"] == 0 or (now_ts - r["_ts"]) <= (max_days * 86400)]
        chosen = fresh[:3] if len(fresh) >= 2 else all_rows[:3]
        return [{k: v for k, v in r.items() if k != "_ts"} for r in chosen]

    bist_news = _rank_fresh_news(bist_news, max_days=7)
    us_news = _rank_fresh_news(us_news, max_days=7)

    next_ppk_str, next_ppk_days = _get_next_ppk_str(now_tsi.date())
    fed_forecast = fed_rate_tracker.get_fed_rate_forecast()
    fed_info = fed_forecast.get("decision_info", {})
    fed_next_str = fed_info.get("target_date_str", "27 Ocak 2027 (Çarşamba) • 22:00 TSİ")
    fed_curr_band = fed_info.get("current_rate_range", "%4.00 - %4.25")
    fed_exp_band = fed_info.get("expected_rate_range", "%4.25 - %4.50 (+25 bps)")

    bist_trends = _build_trend_summary("BIST 100", bist_bars)
    us_trends = _build_trend_summary("S&P 500", sp_bars)

    xu100_p, xu100_ch = quotes.get("XU100.IS", (None, 0.0))
    usdtry_p, usdtry_ch = quotes.get("TRY=X", (None, 0.0))
    if evds_data and evds_data.get("usd_try"):
        usdtry_p = evds_data["usd_try"]
    vix_p, vix_ch = quotes.get("^VIX", (None, 0.0))
    tnx_p, tnx_ch = quotes.get("^TNX", (None, 0.0))
    if fred_data and fred_data.get("us_10y"):
        tnx_p = fred_data["us_10y"]
    sp500_p, sp500_ch = quotes.get("^GSPC", (None, 0.0))
    ndx_p, ndx_ch = quotes.get("^IXIC", (None, 0.0))

    # BIST Dinamik Özet
    bist_level_txt = f"{xu100_p:,.2f} (%{'+' if xu100_ch >= 0 else ''}{xu100_ch})" if xu100_p else "11.000 bandı"
    usd_txt = f"₺{usdtry_p:.2f}" if usdtry_p else "dengeli bant"
    bist_mood = "GÜÇLÜ YÜKSELİŞ MOMENTUMU" if (xu100_ch and xu100_ch >= 1.5) else ("TEMKİNLİ İYİMSER" if (xu100_ch is not None and xu100_ch >= -0.5) else "DÜZELTME / DESTEK ARAYIŞI")

    # US Dinamik Özet
    vix_val = vix_p if vix_p else 20.0
    vix_label = f"YÜKSEK (VIX: {vix_p} • %{'+' if vix_ch >= 0 else ''}{vix_ch})" if vix_val >= 22 else (f"ORTA (VIX: {vix_p})" if vix_val >= 16 else f"DÜŞÜK (VIX: {vix_p})")
    tnx_txt = f"%{tnx_p:.2f}" if tnx_p else "%4.85"
    sp_txt = f"{sp500_p:,.2f} (%{'+' if sp500_ch >= 0 else ''}{sp500_ch})" if sp500_p else "--"
    ndx_txt = f"{ndx_p:,.2f} (%{'+' if ndx_ch >= 0 else ''}{ndx_ch})" if ndx_p else "--"
    us_mood = "YÜKSEK VOLATİLİTE & ŞAHİN FED BASKISI" if vix_val >= 22 else ("SEÇİCİ BOĞA / DENGELENME" if (sp500_ch is not None and sp500_ch >= -0.5) else "DALGALI SEYİR")

    bist_outlook = {
        "market": "BIST",
        "last_updated": now_str,
        "market_trends": bist_trends,
        "live_indicators": {
            "BIST 100": bist_level_txt,
            "USD/TRY": usd_txt,
            "TCMB Politika Faizi": "%36.00"
        },
        "live_news": bist_news,
        "current_regime": {
            "title": f"BIST 100: {bist_level_txt} • TCMB %36 Faiz & Seçici Kurumsal Akım",
            "mood": bist_mood,
            "summary": (
                f"BIST 100 endeksi anlık olarak {bist_level_txt} seviyesinde, USD/TRY kuru ise {usd_txt} düzeyinde işlem görüyor. "
                f"TCMB 10 Aralık 2026 toplantısında politika faizini %36 seviyesinde sabit tuttu; gözler yıl sonu fon kapanışları ve 2027 para politikası patikasına çevrildi."
            ),
            "volatility_index": f"BIST 100: {bist_level_txt} | USD/TRY: {usd_txt}"
        },
        "forecast_7d": {
            "period": "Önümüzdeki 7 Gün",
            "net_bias": "SEÇİCİ POZİTİF & VERİ ODAKLI",
            "expected_swing": "+%3.0 / -%2.2",
            "catalysts": [
                {
                    "event": "Yıl Sonu Fon Kapanışları & Aylık TÜFE Enflasyon Beklentileri",
                    "date": "Önümüzdeki Hafta",
                    "expectation": f"Aralık ayı enflasyon beklentilerinin ve yıl sonu fon dengelenmelerinin {next_ppk_str} PPK fiyatlamasını şekillendirmesi.",
                    "impact_range": "+%2.5 ile -%2.0 arası endeks hareketi"
                },
                {
                    "event": "Haftalık Yabancı Takas & Hisse Geri Alım Programları",
                    "date": "Haftalık Periyodik",
                    "expectation": "BIST şirketlerinin geri alım hamleleri ve yabancı kurumsal giriş/çıkış istatistikleri.",
                    "impact_range": "+%1.2 ile -%1.5 arası hisse bazlı ayrışma"
                }
            ]
        },
        "forecast_30d": {
            "period": "Önümüzdeki 30 Gün",
            "net_bias": "OCAK 2027 PPK & 2027 BÜTÇE/ENFLASYON FİYATLAMASI",
            "expected_swing": "+%6.0 / -%4.5",
            "catalysts": [
                {
                    "event": "TCMB Para Politikası Kurulu (PPK) Faiz Kararı",
                    "date": f"{next_ppk_str} ({next_ppk_days} gün kaldı)",
                    "expectation": "%36.00 seviyesindeki politika faizinde 2027 yılının ilk PPK kararı ve dezenflasyon yönlendirmesi.",
                    "impact_range": "+%3.5 ile -%3.0 arası banka ve sanayi fiyatlaması"
                },
                {
                    "event": "2027 Yılı 1. Çeyrek Kurumsal Portföy Rotasyonu & Bilanço Beklentileri",
                    "date": "Ocak Ayı Boyunca",
                    "expectation": "Yurt içi ve yabancı fonların 2027 model portföy güncellemeleri ile net nakitli liderlere odaklanması.",
                    "impact_range": "+%3.0 ile -%2.5 arası sektörel rotasyon"
                }
            ]
        }
    }

    us_outlook = {
        "market": "US",
        "last_updated": now_str,
        "market_trends": us_trends,
        "live_indicators": {
            "S&P 500": sp_txt,
            "NASDAQ": ndx_txt,
            "VIX": f"{vix_p}" if vix_p else "--",
            "ABD 10Y Tahvil": tnx_txt
        },
        "live_news": us_news,
        "current_regime": {
            "title": f"S&P 500: {sp_txt} • ABD 10Y Tahvil: {tnx_txt}",
            "mood": us_mood,
            "summary": (
                f"ABD piyasalarında S&P 500 {sp_txt}, Nasdaq {ndx_txt} seviyesinde seyrederken, korku endeksi {vix_label} ve "
                f"ABD 10 Yıllık Tahvil getirisi {tnx_txt} düzeyinde bulunuyor. FED'in mevcut {fed_curr_band} faiz bandının ardından gözler {fed_next_str} toplantısına çevrildi."
            ),
            "volatility_index": vix_label
        },
        "forecast_7d": {
            "period": "Önümüzdeki 7 Gün",
            "net_bias": "TAHVİL DUYARLI & YIL SONU LİKİDİTESİ",
            "expected_swing": "+%2.6 / -%2.8",
            "catalysts": [
                {
                    "event": "ABD Tahvil Faizleri (10Y) & Yıl Sonu Fon Dengelemesi",
                    "date": "Önümüzdeki Hafta",
                    "expectation": f"ABD 10Y tahvil getirisinin ({tnx_txt}) yönü ve {fed_next_str} FOMC öncesi pozisyon ayarlamaları.",
                    "impact_range": "+%2.0 ile -%2.5 arası Nasdaq / Russell 2000 hareketi"
                },
                {
                    "event": "Haftalık İşsizlik Başvuruları & ISM Öncü Verileri",
                    "date": "Hafta İçi",
                    "expectation": "İstihdam ve üretim verilerinin FED faiz patikası üzerindeki anlık etkisi.",
                    "impact_range": "+%1.5 ile -%2.0 arası teknoloji rotasyonu"
                }
            ]
        },
        "forecast_30d": {
            "period": "Önümüzdeki 30 Gün",
            "net_bias": "27 OCAK FOMC KARARI & Q4 BİLANÇO SEZONU",
            "expected_swing": "+%6.5 / -%5.5",
            "catalysts": [
                {
                    "event": "FED (FOMC) Faiz Kararı & Powell Basın Toplantısı",
                    "date": fed_next_str,
                    "expectation": f"Mevcut {fed_curr_band} politika faizine karşı piyasanın {fed_exp_band} beklentisi ve 2027 yol haritası.",
                    "impact_range": "+%4.5 ile -%5.0 arası tüm küresel piyasaları yönlendirecek ana karar"
                },
                {
                    "event": "ABD 4. Çeyrek (Q4 2026) Mega-Cap Teknoloji & Banka Bilançoları",
                    "date": "Ocak Ortası - Sonu",
                    "expectation": "Yüksek nakitli AI, bulut ve yarı iletken liderlerinin 2027 gelir ve yatırım (CAPEX) rehberlikleri.",
                    "impact_range": "+%6.0 ile -%6.0 arası hisse bazlı güçlü ayrışma"
                }
            ]
        },
        "fed_rate_decision": fed_forecast
    }

    return {
        "bist": bist_outlook,
        "us": us_outlook
    }

if __name__ == "__main__":
    out = get_market_outlook()
    print("BIST:", out["bist"]["current_regime"]["title"], "| Haber:", len(out["bist"]["live_news"]))
    print("US:", out["us"]["current_regime"]["title"], "| Haber:", len(out["us"]["live_news"]))
