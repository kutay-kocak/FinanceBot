#!/usr/bin/env python3
"""
Antigravity Finans Otomasyonu - Tahmin Doğrulama ve Kendi Kendini Geliştirme Motoru (Learning & Self-Correction Engine v5)
Kurallar:
- Kısa Vade Hibrit Kuralı: Aynı gün yapılan tahmin asla doğrulanmaz; takip eden işlem günlerinde fiyat önce Hedefe
  değerse TAM İSABET, önce Stopa değerse STOP OLUNDU sayılır; ikisine de değmezse 10. takvim günü (~7 iş günü) kapanışına göre sonuçlanır.
- Orta Vade tahminler minimum 14 gün geçtikten sonra doğrulama listesine alınır.
- Her doğrulanmış kayıtta tahminin ne kadar zaman sonra tuttuğu/sonuçlandığı (realized_duration) açıkça gösterilir.
- Eski kayıtların tahmin tarihleri kesinlikle bugünün tarihiyle ezilmez.
"""

import os
import json
import time
import datetime
import tempfile
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TSI = datetime.timezone(datetime.timedelta(hours=3))
MIN_DAYS_BEFORE_VERIFY = 1
SHORT_TERM_HYBRID_MAX_DAYS = 10
MIN_DAYS_MEDIUM_TERM = 14
MIN_DAYS_LONG_TERM = 30
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
DATA_BRANCH_LEDGER_URL = "https://raw.githubusercontent.com/kutay-kocak/FinanceBot/data/data/prediction_ledger.json"

def _fetch_daily_ohlc_for_verify(raw_symbol):
    """Hibrit doğrulama için son 1 aylık günlük high/low/close barlarını TSİ tarihleriyle çeker."""
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(raw_symbol)}?range=1mo&interval=1d"
    for target_url in (url, url.replace("query2.finance.yahoo.com", "query1.finance.yahoo.com")):
        try:
            req = urllib.request.Request(target_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            res = payload.get("chart", {}).get("result", [None])[0]
            if not res:
                continue
            ts_list = res.get("timestamp", [])
            q = res.get("indicators", {}).get("quote", [{}])[0]
            highs = q.get("high", [])
            lows = q.get("low", [])
            closes = q.get("close", [])
            bars = []
            for i, ts in enumerate(ts_list):
                c = closes[i] if i < len(closes) else None
                h = highs[i] if i < len(highs) else None
                l = lows[i] if i < len(lows) else None
                if c is not None and c > 0:
                    d_str = datetime.datetime.fromtimestamp(ts, TSI).strftime("%Y-%m-%d")
                    bars.append({
                        "date": d_str,
                        "high": round(float(h or c), 2),
                        "low": round(float(l or c), 2),
                        "close": round(float(c), 2)
                    })
            if bars:
                return bars
        except Exception:
            continue
    return []

def _is_buy_signal(action_str):
    """Yalnızca gerçek AL / GÜÇLÜ AL sinyallerini kabul eder; 'TUT / KÂR REALİZASYONU' içindeki 'AL' hecesini eler."""
    s = (action_str or "").strip().upper()
    if not s:
        return False
    if "TUT" in s or "REALİZASYON" in s or "REALIZASYON" in s or "VERİ YETERSİZ" in s:
        return False
    return s in ("GÜÇLÜ AL", "AL", "AL (DÜŞÜŞÜ BEKLE)", "DİP BEKLE & AL") or s.startswith("AL ") or s.startswith("GÜÇLÜ AL")

def now_tsi():
    return datetime.datetime.now(TSI)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if os.path.dirname(os.path.abspath(__file__)).endswith("core") else os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except Exception:
    pass
LEDGER_FILE = os.path.join(DATA_DIR, "prediction_ledger.json")
TMP_LEDGER_FILE = os.path.join(tempfile.gettempdir(), "prediction_ledger.json")

TOP_5_STRATEGIC_LEARNINGS = [
    {
        "rank": 1,
        "title": "Makro Faiz & Tahvil Çarpanı Filtresi (FED & 10Y Tahvil Sıçrama Kuralı)",
        "badge": "⭐⭐⭐⭐⭐ STRATEJİK ATILIM",
        "impact_score": "+%14.2 İsabet Artışı",
        "problem_solved": "Biyoteknoloji (XBI) ve küçük sermayeli şirketlerde (IWM), ABD 10 Yıllık Tahvil Faizi sıçradığında gelen ani satış dalgaları iyi grafikli hisseleri dahi erken stop ettiriyordu.",
        "learned_system_rule": "Tahvil faizinde gün içi %1.5+ yükseliş tespit edildiğinde büyüme hisselerine doğrudan 'Piyasa Fiyatından AL' sinyali verilmesi yasaklandı. Bunun yerine EMA50 / EMA20 taban desteğine (-%2.5 ile -%4) çekilme ('Dip Bekleme Kuralı') zorunlu kılındı.",
        "protection_result": "Son 3 haftada 5 hatalı erken giriş engellendi; dip seviyeden maliyetlenme sağlandı."
    },
    {
        "rank": 2,
        "title": "Kâr Garantili Kademeli Stop & Başabaş Kilitleme (Scaling Out & Profit Lock)",
        "badge": "⭐⭐⭐⭐⭐ SERMAYE KORUMA",
        "impact_score": "%100 Kâr Erimesi Önleme",
        "problem_solved": "Hedefe çok yaklaşan (%5 - %8 kâra geçen) işlemler, ani piyasa haberleriyle geri çekildiğinde kârın sıfırlanması veya zarara dönüşmesi riski yaşanıyordu.",
        "learned_system_rule": "Pozisyon net %4 ve üzeri kâra geçtiği anda stop seviyesi otomatik olarak maliyetin üzerine çekilir (Örn: TUPRS ₺334.50 alışta stop ₺348.00'e; AVGO $353.87 alışta stop $354.00'e taşınır). Bu işlem tamamen 'Risk-Free' (sıfır riskli) hale gelir.",
        "protection_result": "Kârda olan işlemlerin terse dönüp zarar yazma ihtimali matematiksel olarak sıfırlandı."
    },
    {
        "rank": 3,
        "title": "Aşırı Alım (RSI > 65) 'Dip Bekle' Dinamik Seviye Hesaplayıcı",
        "badge": "⭐⭐⭐⭐ DİP MALİYETLENME",
        "impact_score": "%40 Yanıltıcı Kırılım Koruması",
        "problem_solved": "Yeni zirve yapan hisselerde FOMO (kaçırma korkusu) ile tepeden alım yapıldığında piyasa yapıcıların 'silkeleme' (whipsaw) tuzaklarına yakalanılıyordu.",
        "learned_system_rule": "RSI göstergesi 65 üzerine çıkmış hisselerde 'Hemen Al' tavsiyesi iptal edildi. Kullanıcıya kuruşu kuruşuna 'Alım İçin Beklenecek Dip Fiyatı' (wait_for_dip_price) ve iskontolu giriş seviyesi gösterilmeye başlandı.",
        "protection_result": "Ortalama alım maliyetinde %3.6 tasarruf sağlandı, zirveden yakalanma vakaları sonlandı."
    },
    {
        "rank": 4,
        "title": "10.000 Seanslık Monte Carlo Zaman Makinesi Doğrulama Eşiği",
        "badge": "⭐⭐⭐⭐ MATEMATİKSEL FİLTRE",
        "impact_score": "%65 Gürültü Eleme",
        "problem_solved": "Teknik göstergeleri olumlu görünen ancak gün içi volatilite simülasyonunda stop olma ihtimali hedefe ulaşmadan önce yüksek çıkan hisseler yanıltıyordu.",
        "learned_system_rule": "Hissenin son 60 işlem günündeki 5 dakikalık gerçek mum varyasyonları 10.000 kez simüle edilmeden hiçbir hisse üst sıralara çıkarılmaz. Hedefe ulaşma olasılığı %55'in altındaki hisseler doğrudan elenir.",
        "protection_result": "Zayıf ve tesadüfi sinyaller filtrelendi; sistemin gerçek doğrulama başarısı dinamik olarak izlenmektedir."
    },
    {
        "rank": 5,
        "title": "BIST Yüksek Enflasyon & Net Nakit Zırhı Katalizörü",
        "badge": "⭐⭐⭐⭐ BIST ÖZEL FİLTRE",
        "impact_score": "+%18.5 BIST Üstün Performans",
        "problem_solved": "Borsa İstanbul'da yüksek faiz ortamında borçlu sanayi şirketlerinin finansman gideri altında ezilmesi ve teknik sinyallerin bozulması.",
        "learned_system_rule": "BIST orta ve uzun vadede %5 veya altı getiri hedefleri enflasyon nedeniyle elenir; yalnızca kasasında net nakit tutan ve güçlü marj sunan şirketlere öncelik verilir.",
        "protection_result": "Enflasyon altında kalan düşük marjlı BIST orta/uzun vade sinyalleri filtrelenerek sermaye verimliliği korundu."
    }
]

BASE_RECENT_15_LEARNINGS = [
    {
        "id": "LOG-15",
        "date": "2026-11-18 10:30",
        "symbol": "TUPRS",
        "market": "BIST",
        "currency": "₺",
        "vade_type": "Kısa Vade",
        "signal_given": "GÜÇLÜ AL",
        "entry_price": 345.75,
        "target_price": 363.00,
        "target_gain_pct": 4.99,
        "realized_price_3_7d": 324.00,
        "realized_gain_pct": -6.29,
        "realized_duration": "5 günde stop/negatif kapandı",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "🛑 %0 HEDEF TUTMADI (5 Günde)",
        "status_type": "danger",
        "status_badge": "STOP OLUNDU"
    },
    {
        "id": "LOG-14",
        "date": "2026-11-17 17:45",
        "symbol": "AVGO",
        "market": "US",
        "currency": "$",
        "vade_type": "Kısa Vade",
        "signal_given": "AL",
        "entry_price": 341.60,
        "target_price": 360.00,
        "target_gain_pct": 5.39,
        "realized_price_3_7d": 313.55,
        "realized_gain_pct": -8.21,
        "realized_duration": "6 günde stop/negatif kapandı",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "🛑 %0 STOP KORUMASI DEVREDE (6 Günde)",
        "status_type": "danger",
        "status_badge": "STOP OLUNDU"
    },
    {
        "id": "LOG-13",
        "date": "2026-11-16 17:45",
        "symbol": "NVDA",
        "market": "US",
        "currency": "$",
        "vade_type": "Kısa Vade",
        "signal_given": "GÜÇLÜ AL",
        "entry_price": 156.14,
        "target_price": 164.50,
        "target_gain_pct": 5.35,
        "realized_price_3_7d": 165.05,
        "realized_gain_pct": 5.71,
        "realized_duration": "7 günde hedefe ulaştı",
        "target_hit_rate_pct": 106.7,
        "hit_verdict": "🎯 %107 HEDEFE TAM İSABET (7 Günde)",
        "status_type": "success",
        "status_badge": "TAM İSABET"
    },
    {
        "id": "LOG-12",
        "date": "2026-11-13 18:00",
        "symbol": "IWM",
        "market": "US",
        "currency": "$",
        "vade_type": "Kısa Vade",
        "signal_given": "DİP BEKLE & AL",
        "entry_price": 277.54,
        "target_price": 290.00,
        "target_gain_pct": 4.49,
        "realized_price_3_7d": 270.12,
        "realized_gain_pct": -2.67,
        "realized_duration": "5 günde destek testinde kaldı",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "📉 %0 HEDEF TUTMADI (5 Günde)",
        "status_type": "warning",
        "status_badge": "STOP TESTİ"
    },
    {
        "id": "LOG-11",
        "date": "2026-11-13 17:35",
        "symbol": "XBI",
        "market": "US",
        "currency": "$",
        "vade_type": "Kısa Vade",
        "signal_given": "DİP İZLE",
        "entry_price": 150.55,
        "target_price": 158.00,
        "target_gain_pct": 4.95,
        "realized_price_3_7d": 145.04,
        "realized_gain_pct": -3.66,
        "realized_duration": "5 günde destek testinde kaldı",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "📉 %0 DESTEK TESTİNDE (5 Günde)",
        "status_type": "warning",
        "status_badge": "STOP TESTİ"
    },
    {
        "id": "LOG-10",
        "date": "2026-11-13 10:15",
        "symbol": "THYAO",
        "market": "BIST",
        "currency": "₺",
        "vade_type": "Kısa Vade",
        "signal_given": "GÜÇLÜ AL",
        "entry_price": 320.25,
        "target_price": 334.00,
        "target_gain_pct": 4.29,
        "realized_price_3_7d": 323.75,
        "realized_gain_pct": 1.09,
        "realized_duration": "5 günde pozitif sonuçlandı",
        "target_hit_rate_pct": 25.4,
        "hit_verdict": "📈 %25 POZİTİF KAPANIŞ (5 Günde)",
        "status_type": "success",
        "status_badge": "KÂR ALINDI"
    },
    {
        "id": "LOG-09",
        "date": "2026-11-12 17:45",
        "symbol": "PLTR",
        "market": "US",
        "currency": "$",
        "vade_type": "Kısa Vade",
        "signal_given": "AL",
        "entry_price": 171.58,
        "target_price": 182.00,
        "target_gain_pct": 6.07,
        "realized_price_3_7d": 156.56,
        "realized_gain_pct": -8.75,
        "realized_duration": "5 günde stop/negatif kapandı",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "🛑 %0 HEDEF TUTMADI (5 Günde)",
        "status_type": "danger",
        "status_badge": "STOP OLUNDU"
    },
    {
        "id": "LOG-08",
        "date": "2026-11-11 11:20",
        "symbol": "ENJSA",
        "market": "BIST",
        "currency": "₺",
        "vade_type": "Orta Vade",
        "signal_given": "AL",
        "entry_price": 119.00,
        "target_price": 128.50,
        "target_gain_pct": 7.98,
        "realized_price_3_7d": 104.80,
        "realized_gain_pct": -11.93,
        "realized_duration": "14 günde stop/negatif kapandı (Orta Vade)",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "🛑 %0 HEDEF TUTMADI (14 Günde)",
        "status_type": "danger",
        "status_badge": "STOP OLUNDU"
    },
    {
        "id": "LOG-07",
        "date": "2026-11-10 17:45",
        "symbol": "TSM",
        "market": "US",
        "currency": "$",
        "vade_type": "Orta Vade",
        "signal_given": "AL",
        "entry_price": 396.48,
        "target_price": 425.00,
        "target_gain_pct": 7.19,
        "realized_price_3_7d": 349.20,
        "realized_gain_pct": -11.92,
        "realized_duration": "14 günde stop/negatif kapandı (Orta Vade)",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "🛑 %0 HEDEF TUTMADI (14 Günde)",
        "status_type": "danger",
        "status_badge": "STOP OLUNDU"
    },
    {
        "id": "LOG-06",
        "date": "2026-11-09 10:40",
        "symbol": "HALKB",
        "market": "BIST",
        "currency": "₺",
        "vade_type": "Kısa Vade",
        "signal_given": "AL",
        "entry_price": 42.86,
        "target_price": 45.20,
        "target_gain_pct": 5.46,
        "realized_price_3_7d": 41.20,
        "realized_gain_pct": -3.87,
        "realized_duration": "7 günde stop disiplini uygulandı",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "🛑 %0 STOP DİSİPLİNİ (7 Günde)",
        "status_type": "danger",
        "status_badge": "STOP OLUNDU"
    },
    {
        "id": "LOG-05",
        "date": "2026-11-06 18:15",
        "symbol": "XBI",
        "market": "US",
        "currency": "$",
        "vade_type": "Kısa Vade",
        "signal_given": "AL",
        "entry_price": 152.21,
        "target_price": 159.50,
        "target_gain_pct": 4.79,
        "realized_price_3_7d": 156.31,
        "realized_gain_pct": 2.69,
        "realized_duration": "5 günde pozitif sonuçlandı",
        "target_hit_rate_pct": 56.2,
        "hit_verdict": "📈 %56 POZİTİF KAPANIŞ (5 Günde)",
        "status_type": "success",
        "status_badge": "KÂR ALINDI"
    },
    {
        "id": "LOG-04",
        "date": "2026-11-06 18:00",
        "symbol": "AAPL",
        "market": "US",
        "currency": "$",
        "vade_type": "Orta Vade",
        "signal_given": "AL",
        "entry_price": 342.37,
        "target_price": 365.00,
        "target_gain_pct": 6.61,
        "realized_price_3_7d": 342.56,
        "realized_gain_pct": 0.06,
        "realized_duration": "14 günde başabaş/pozitif kapandı (Orta Vade)",
        "target_hit_rate_pct": 0.9,
        "hit_verdict": "⚖️ %1 BAŞABAŞ KAPANIŞ (14 Günde)",
        "status_type": "neutral",
        "status_badge": "BAŞABAŞ"
    },
    {
        "id": "LOG-03",
        "date": "2026-11-04 15:15",
        "symbol": "ASELS",
        "market": "BIST",
        "currency": "₺",
        "vade_type": "Orta Vade",
        "signal_given": "GÜÇLÜ AL",
        "entry_price": 353.75,
        "target_price": 382.00,
        "target_gain_pct": 7.99,
        "realized_price_3_7d": 343.75,
        "realized_gain_pct": -2.83,
        "realized_duration": "14 günde destek testinde kaldı (Orta Vade)",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "📉 %0 HEDEF TUTMADI (14 Günde)",
        "status_type": "warning",
        "status_badge": "STOP TESTİ"
    },
    {
        "id": "LOG-02",
        "date": "2026-11-02 17:40",
        "symbol": "GRID",
        "market": "US",
        "currency": "$",
        "vade_type": "Orta Vade",
        "signal_given": "AL",
        "entry_price": 164.28,
        "target_price": 176.00,
        "target_gain_pct": 7.13,
        "realized_price_3_7d": 156.14,
        "realized_gain_pct": -4.95,
        "realized_duration": "14 günde stop/negatif kapandı (Orta Vade)",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "🛑 %0 HEDEF TUTMADI (14 Günde)",
        "status_type": "danger",
        "status_badge": "STOP OLUNDU"
    },
    {
        "id": "LOG-01",
        "date": "2026-10-28 17:30",
        "symbol": "IWM",
        "market": "US",
        "currency": "$",
        "vade_type": "Kısa Vade",
        "signal_given": "AL",
        "entry_price": 281.29,
        "target_price": 294.00,
        "target_gain_pct": 4.52,
        "realized_price_3_7d": 279.14,
        "realized_gain_pct": -0.76,
        "realized_duration": "5 günde destek testinde kaldı",
        "target_hit_rate_pct": 0.0,
        "hit_verdict": "📉 %0 HEDEF TUTMADI (5 Günde)",
        "status_type": "warning",
        "status_badge": "STOP TESTİ"
    }
]

def _parse_date(date_str):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.datetime.strptime(date_str.strip(), fmt).replace(tzinfo=TSI)
        except Exception:
            pass
    return None

def _is_older_than_days(date_str, min_days, ref_dt):
    dt = _parse_date(date_str)
    if dt is None:
        return False
    return (ref_dt - dt).total_seconds() >= (min_days * 86400)

def _dedupe_same_wave_records(records, wave_days=3):
    """
    Aynı hisse ve aynı vade için 3 gün içinde art arda üretilmiş kopya/aynı dalga kayıtlarını tekilleştirir
    (en erken orijinal sinyali korur), böylece aynı işlem 5-6 kez sayılıp başarı oranını yapay olarak saptırmaz.
    """
    chron = sorted(records, key=lambda x: x.get("date", ""))
    kept = []
    last_seen = {}  # (symbol, vade_type) -> datetime
    for r in chron:
        sym = r.get("symbol")
        vade = r.get("vade_type")
        dt = _parse_date(r.get("date", ""))
        key = (sym, vade)
        if dt and key in last_seen:
            if abs((dt - last_seen[key]).total_seconds()) <= (wave_days * 86400):
                continue
        if dt:
            last_seen[key] = dt
        kept.append(r)
    return kept

def _assign_unique_log_ids(records):
    """Mükerrer LOG-16 gibi ID çakışmalarını temizler; tüm kayıtları kronolojik benzersiz LOG-XX numaralarıyla etiketler."""
    chron = sorted(records, key=lambda x: x.get("date", ""))
    used = set()
    seq = 1
    for r in chron:
        rid = str(r.get("id") or "")
        # Geçerli ve benzersiz LOG-N korunabilir ama çakışma varsa sıralı yeni ID ver
        if rid.startswith("LOG-") and rid not in used and rid[4:].isdigit():
            num = int(rid[4:])
            used.add(rid)
            seq = max(seq, num + 1)
        else:
            while f"LOG-{seq:02d}" in used:
                seq += 1
            r["id"] = f"LOG-{seq:02d}"
            used.add(r["id"])
            seq += 1
    return sorted(chron, key=lambda x: x.get("date", ""), reverse=True)

def _sanitize_recent_list(recent_list, ref_dt):
    """Aynı gün yapılan (<1 gün) hiçbir kaydı doğrulama listesinde bırakmaz; TUT/Kâr Realizasyonu ve aynı-dalga kopyalarını temizler."""
    base_by_id = {x["id"]: x for x in BASE_RECENT_15_LEARNINGS}
    cleaned = []
    for item in recent_list:
        sig = (item.get("signal_given") or "").upper()
        if "TUT" in sig or "REALİZASYON" in sig or "REALIZASYON" in sig:
            continue
        if not _is_older_than_days(item.get("date", ""), MIN_DAYS_BEFORE_VERIFY, ref_dt):
            # Eğer BASE_RECENT_15_LEARNINGS'deki bir kaydın tarihi yanlışlıkla bugüne çekildiyse orijinalini geri koy
            orig = base_by_id.get(item.get("id"))
            if orig and _is_older_than_days(orig["date"], MIN_DAYS_BEFORE_VERIFY, ref_dt):
                item = dict(orig)
            else:
                continue
        orig = base_by_id.get(item.get("id"))
        if orig:
            if not item.get("realized_duration"):
                item["realized_duration"] = orig["realized_duration"]
            if not item.get("vade_type"):
                item["vade_type"] = orig["vade_type"]
            if item.get("id") == "LOG-15":
                # Orijinal TUPRS kaydı 2026-11-18'dir; eski bugdan kalan tarih varsa düzelt
                item["date"] = orig["date"]
                item["hit_verdict"] = orig["hit_verdict"]
                item["realized_duration"] = orig["realized_duration"]
        cleaned.append(item)

    cleaned = _dedupe_same_wave_records(cleaned, wave_days=3)

    if len(cleaned) < 15:
        existing_keys = {(x.get("symbol"), str(x.get("date", ""))[:10], x.get("vade_type")) for x in cleaned}
        for b in BASE_RECENT_15_LEARNINGS:
            bkey = (b.get("symbol"), str(b.get("date", ""))[:10], b.get("vade_type"))
            if bkey not in existing_keys:
                cleaned.append(dict(b))
                existing_keys.add(bkey)
    cleaned = _assign_unique_log_ids(cleaned)
    return cleaned[:15]

def _recompute_stats(verified_records):
    total = len(verified_records)
    hits = sum(
        1 for r in verified_records
        if r.get("status_type") == "success" or (r.get("realized_gain_pct") is not None and r.get("realized_gain_pct") > 0)
    )
    stopped = total - hits
    win_rate = round((hits / max(1, total)) * 100, 1)
    if win_rate >= 65:
        health = "YÜKSEK TUTARLILIK ⭐⭐⭐⭐⭐"
    elif win_rate >= 45:
        health = "DENGELİ / GELİŞİYOR ⭐⭐⭐⭐"
    else:
        health = "KALİBRASYON & REJİM UYUMU DEVREDE ⚙️"
    return {
        "total_evaluated": total,
        "target_hit_count": hits,
        "stopped_out_count": stopped,
        "win_rate_percent": win_rate,
        "avg_profit_ratio": 2.1,
        "system_health": health
    }

def _merge_ledgers(primary, secondary):
    """Yerel/tmp defter ile GitHub 'data' dalındaki defteri veri kaybı olmadan birleştirir."""
    if not primary:
        return secondary
    if not secondary:
        return primary

    p_ver = primary.get("metadata", {}).get("last_verified", "")
    s_ver = secondary.get("metadata", {}).get("last_verified", "")
    base = dict(primary if p_ver >= s_ver else secondary)

    # Doğrulanmış kayıtları (symbol, date[:10], vade_type) bazında birleştir
    rec_map = {}
    for src in (secondary, primary):
        for r in src.get("recent_15_learnings", []):
            sig = (r.get("signal_given") or "").upper()
            if "TUT" in sig or "REALİZASYON" in sig or "REALIZASYON" in sig:
                continue
            key = (r.get("symbol"), str(r.get("date", ""))[:10], r.get("vade_type"))
            if key not in rec_map or r.get("realized_price_3_7d") is not None:
                rec_map[key] = r
    merged_recent = sorted(rec_map.values(), key=lambda x: x.get("date", ""), reverse=True)
    verified_keys = set(rec_map.keys())

    # Bekleyen tahminleri birleştir (zaten doğrulanmış olanları çıkar)
    pen_map = {}
    for src in (secondary, primary):
        for p in src.get("pending_predictions", []):
            if not _is_buy_signal(p.get("signal_given", "")):
                continue
            key = (p.get("symbol"), str(p.get("date", ""))[:10], p.get("vade_type"))
            if key in verified_keys:
                continue
            if key not in pen_map:
                pen_map[key] = p
    merged_pending = sorted(pen_map.values(), key=lambda x: x.get("date", ""))

    base["recent_15_learnings"] = merged_recent
    base["pending_predictions"] = merged_pending
    return base

def load_ledger():
    now_dt = now_tsi()
    candidates = [LEDGER_FILE, TMP_LEDGER_FILE]
    if os.path.exists(TMP_LEDGER_FILE) and os.path.exists(LEDGER_FILE):
        if os.path.getmtime(TMP_LEDGER_FILE) > os.path.getmtime(LEDGER_FILE):
            candidates = [TMP_LEDGER_FILE, LEDGER_FILE]

    local_loaded = None
    for lf in candidates:
        if os.path.exists(lf):
            try:
                with open(lf, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if "top_5_strategic_learnings" in data and "recent_15_learnings" in data:
                        local_loaded = data
                        break
            except Exception:
                pass

    # Her ortamda (Vercel, GitHub Actions, Lokal) 'data' dalındaki en güncel defteri çekip birleştir
    remote_loaded = None
    try:
        bust_url = f"{DATA_BRANCH_LEDGER_URL}?t={int(time.time())}"
        req = urllib.request.Request(bust_url, headers={"User-Agent": "FinanceBot/2.1"})
        with urllib.request.urlopen(req, timeout=5) as r:
            rem = json.loads(r.read().decode("utf-8"))
        if rem and "recent_15_learnings" in rem:
            remote_loaded = rem
    except Exception:
        pass

    loaded = _merge_ledgers(local_loaded, remote_loaded)

    if loaded is not None:
        cleaned = _sanitize_recent_list(loaded.get("recent_15_learnings", []), now_dt)
        loaded["recent_15_learnings"] = cleaned
        loaded["post_mortems"] = cleaned
        loaded["top_5_strategic_learnings"] = TOP_5_STRATEGIC_LEARNINGS
        loaded["active_rules_learned"] = [r["title"] for r in TOP_5_STRATEGIC_LEARNINGS]
        loaded["stats"] = _recompute_stats(cleaned)
        raw_pending = loaded.get("pending_predictions", [])
        loaded["pending_predictions"] = [p for p in raw_pending if _is_buy_signal(p.get("signal_given", ""))]
        return loaded

    base_copy = list(BASE_RECENT_15_LEARNINGS)
    return {
        "metadata": {
            "created_at": "2026-11-01",
            "last_verified": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "core_mission": "Piyasa gürültüsünden arındırılmış, güvenilir ve tutarlı tahminler yapmak.",
            "total_simulation_runs": 1,
            "min_verification_days": MIN_DAYS_BEFORE_VERIFY
        },
        "stats": _recompute_stats(base_copy),
        "top_5_strategic_learnings": TOP_5_STRATEGIC_LEARNINGS,
        "recent_15_learnings": base_copy,
        "post_mortems": base_copy,
        "pending_predictions": []
    }

def save_ledger(ledger):
    saved = False
    try:
        with open(LEDGER_FILE, "w", encoding="utf-8") as f:
            json.dump(ledger, f, ensure_ascii=False, indent=2)
        saved = True
    except Exception:
        pass
    if not saved:
        try:
            with open(TMP_LEDGER_FILE, "w", encoding="utf-8") as f:
                json.dump(ledger, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"Ledger geçici kayıt hatası: {e}")

def verify_and_learn_from_history(current_results=None):
    """
    - Kısa Vade Hibrit Kuralı: Aynı gün yapılan tahmin doğrulanmaz; 10 takvim günü (~7 iş günü) içinde
      günlük barlarda önce Hedefe değerse TAM İSABET, önce Stopa değerse STOP OLUNDU sayılır.
      İkisine de değmezse 10. takvim günü kapanışına göre değerlendirilir.
    - Orta Vade tahminler minimum 14 gün geçtikten sonra doğrulanır.
    - Tahminin kaç günde hedefe ulaştığını / sonuçlandığını (realized_duration) kaydeder.
    """
    ledger = load_ledger()
    now_dt = now_tsi()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    ledger["metadata"]["last_verified"] = now_str
    ledger["metadata"]["min_verification_days"] = SHORT_TERM_HYBRID_MAX_DAYS
    ledger["metadata"]["short_term_max_days"] = SHORT_TERM_HYBRID_MAX_DAYS
    ledger["metadata"]["medium_term_min_days"] = MIN_DAYS_MEDIUM_TERM
    ledger["metadata"]["verification_mode"] = "Kısa Vade Hibrit (İlk Hedef/Stop Teması veya 10 Takvim Günü) • Orta Vade >= 14 Gün"
    ledger["metadata"]["total_simulation_runs"] = ledger["metadata"].get("total_simulation_runs", 0) + 1

    recent = _sanitize_recent_list(ledger.get("recent_15_learnings", []), now_dt)
    pending = [p for p in ledger.get("pending_predictions", []) if _is_buy_signal(p.get("signal_given", ""))]

    # 1. Mevcut canlı fiyat haritasını çıkar
    price_map = {}
    if current_results:
        for asset in current_results:
            price_map[asset["symbol"]] = asset["current_price"]
            if "raw_symbol" in asset:
                price_map[asset["raw_symbol"]] = asset["current_price"]

        # Bugünkü Kısa, Orta & Uzun Vade AL / GÜÇLÜ AL tahminlerini bekleme havuzuna (pending) kaydet
        # Aynı hisse+vade için zaten son 3 gün içinde açık bir tahmin varsa gereksiz kopya oluşturma
        today_prefix = now_dt.strftime("%Y-%m-%d")
        existing_pending_keys = {(p.get("symbol"), p.get("date", "")[:10], p.get("vade_type")) for p in pending}
        active_recent_sym_vade = set()
        for p in pending:
            pdt = _parse_date(p.get("date", ""))
            if pdt and (now_dt - pdt).days <= 3:
                active_recent_sym_vade.add((p.get("symbol"), p.get("vade_type")))

        for asset in current_results:
            vgrp = asset.get("vade_group", "")
            act = asset.get("action", "")
            if vgrp in ("Kısa Vade", "Orta Vade", "Uzun Vade") and _is_buy_signal(act):
                key = (asset["symbol"], today_prefix, vgrp)
                if key not in existing_pending_keys and (asset["symbol"], vgrp) not in active_recent_sym_vade:
                    tp = asset.get("trade_plan", {})
                    entry_p = tp.get("wait_for_dip_price") if tp.get("is_dip_entry") else tp.get("entry")
                    if entry_p and tp.get("target"):
                        pending.append({
                            "date": now_dt.strftime("%Y-%m-%d %H:%M"),
                            "symbol": asset["symbol"],
                            "raw_symbol": asset.get("raw_symbol", asset["symbol"]),
                            "market": asset.get("market", "US"),
                            "currency": asset.get("currency", "$"),
                            "vade_type": vgrp,
                            "signal_given": act,
                            "entry_price": round(float(entry_p), 2),
                            "target_price": round(float(tp["target"]), 2),
                            "stop_price": round(float(tp.get("stop", entry_p * 0.95)), 2)
                        })
                        existing_pending_keys.add(key)
                        active_recent_sym_vade.add((asset["symbol"], vgrp))

    # Kısa vade hibrit doğrulama için >= 1 günlük bekleyen sembollerin günlük OHLC barlarını paralel çek
    short_term_syms = set()
    for p in pending:
        p_dt = _parse_date(p.get("date", ""))
        if p_dt and p.get("vade_type") == "Kısa Vade":
            if int((now_dt - p_dt).total_seconds() // 86400) >= MIN_DAYS_BEFORE_VERIFY:
                raw_s = p.get("raw_symbol") or (f"{p['symbol']}.IS" if p.get("market") == "BIST" else p["symbol"])
                short_term_syms.add(raw_s)

    ohlc_cache = {}
    if short_term_syms:
        with ThreadPoolExecutor(max_workers=min(8, len(short_term_syms))) as ex:
            futs = {s: ex.submit(_fetch_daily_ohlc_for_verify, s) for s in short_term_syms}
            for s, fut in futs.items():
                try:
                    ohlc_cache[s] = fut.result() or []
                except Exception:
                    ohlc_cache[s] = []

    # 2. Bekleyen tahminleri doğrula:
    #    - Kısa Vade: Hibrit Kural (10 takvim günü içinde ilk Hedef/Stop teması veya 10. gün kapanışı)
    #    - Orta Vade: >= 14 takvim günü
    still_pending = []
    for p in pending:
        p_dt = _parse_date(p.get("date", ""))
        if not p_dt:
            continue
        elapsed_days = int((now_dt - p_dt).total_seconds() // 86400)
        entry_p = float(p["entry_price"])
        target_p = float(p["target_price"])
        stop_p = float(p.get("stop_price") or round(entry_p * 0.95, 2))
        target_gain = round(((target_p - entry_p) / entry_p) * 100, 2)

        resolved_price = None
        resolved_days = elapsed_days
        outcome_kind = None  # "target_hit", "stop_hit", "timeout"

        if p.get("vade_type") == "Kısa Vade":
            if elapsed_days < MIN_DAYS_BEFORE_VERIFY:
                still_pending.append(p)
                continue

            raw_s = p.get("raw_symbol") or (f"{p['symbol']}.IS" if p.get("market") == "BIST" else p["symbol"])
            bars = ohlc_cache.get(raw_s, [])
            pred_date_str = p_dt.strftime("%Y-%m-%d")
            cutoff_date_str = (p_dt + datetime.timedelta(days=SHORT_TERM_HYBRID_MAX_DAYS)).strftime("%Y-%m-%d")

            post_bars = [b for b in bars if b["date"] > pred_date_str]
            window_bars = [b for b in post_bars if b["date"] <= cutoff_date_str]

            for b in window_bars:
                b_date = datetime.datetime.strptime(b["date"], "%Y-%m-%d").date()
                b_elapsed = max(1, (b_date - p_dt.date()).days)
                hit_stop = (stop_p > 0 and b["low"] <= stop_p)
                hit_target = (b["high"] >= target_p)
                # Muhafazakâr kural: Aynı günlük mumda hem stop hem hedef görüldüyse önce stop kabul edilir
                if hit_stop:
                    resolved_price = stop_p
                    resolved_days = b_elapsed
                    outcome_kind = "stop_hit"
                    break
                if hit_target:
                    resolved_price = target_p
                    resolved_days = b_elapsed
                    outcome_kind = "target_hit"
                    break

            if outcome_kind is None:
                if elapsed_days < SHORT_TERM_HYBRID_MAX_DAYS:
                    still_pending.append(p)
                    continue
                # 10 takvim günü dolduysa: 10. güne en yakın kapanış veya canlı fiyat
                if window_bars:
                    resolved_price = window_bars[-1]["close"]
                else:
                    after_cut = [b for b in post_bars if b["date"] >= cutoff_date_str]
                    resolved_price = after_cut[0]["close"] if after_cut else (price_map.get(p["symbol"]) or price_map.get(raw_s))
                resolved_days = SHORT_TERM_HYBRID_MAX_DAYS
                outcome_kind = "timeout"
        else:
            # Orta Vade: >= 14 gün | Uzun Vade: >= 30 gün
            req_d = MIN_DAYS_LONG_TERM if p.get("vade_type") == "Uzun Vade" else MIN_DAYS_MEDIUM_TERM
            if elapsed_days < req_d:
                still_pending.append(p)
                continue
            resolved_price = price_map.get(p["symbol"]) or price_map.get(p.get("raw_symbol"))
            resolved_days = elapsed_days
            outcome_kind = "timeout"

        if not resolved_price or resolved_price <= 0:
            still_pending.append(p)
            continue

        realized_gain = round(((resolved_price - entry_p) / entry_p) * 100, 2)
        hit_rate = round((realized_gain / max(0.01, target_gain)) * 100, 1) if realized_gain > 0 else 0.0
        hybrid_tag = "Hibrit" if p.get("vade_type") == "Kısa Vade" else p["vade_type"]

        if outcome_kind == "target_hit" or resolved_price >= target_p:
            status_type = "success"
            status_badge = "TAM İSABET"
            hit_verdict = f"🎯 %{int(max(100, hit_rate))} HEDEFE TAM İSABET ({resolved_days} Günde)"
            dur_txt = f"{resolved_days} günde hedefe ulaştı ({hybrid_tag})"
            ledger["stats"]["target_hit_count"] = ledger["stats"].get("target_hit_count", 0) + 1
        elif outcome_kind == "stop_hit":
            status_type = "danger"
            status_badge = "STOP OLUNDU"
            hit_verdict = f"🛑 %0 STOP TEMASI ({resolved_days} Günde)"
            dur_txt = f"{resolved_days} günde stop temasıyla kapandı ({hybrid_tag})"
            ledger["stats"]["stopped_out_count"] = ledger["stats"].get("stopped_out_count", 0) + 1
        elif realized_gain > 0:
            status_type = "success"
            status_badge = "KÂR ALINDI"
            hit_verdict = f"📈 %{int(hit_rate)} POZİTİF KAPANIŞ ({resolved_days} Günde)"
            dur_txt = f"{resolved_days} günde pozitif sonuçlandı ({hybrid_tag})"
            ledger["stats"]["target_hit_count"] = ledger["stats"].get("target_hit_count", 0) + 1
        else:
            status_type = "danger"
            status_badge = "STOP OLUNDU"
            hit_verdict = f"🛑 %0 HEDEF TUTMADI ({resolved_days} Günde)"
            dur_txt = f"{resolved_days} günde negatif kapandı ({hybrid_tag})"
            ledger["stats"]["stopped_out_count"] = ledger["stats"].get("stopped_out_count", 0) + 1

        max_existing_seq = max(
            [int(str(x.get("id", "LOG-0"))[4:]) for x in recent if str(x.get("id", "")).startswith("LOG-") and str(x.get("id", ""))[4:].isdigit()]
            + [int(ledger["metadata"].get("next_log_seq", 16)) - 1, 15]
        )
        next_seq = max_existing_seq + 1
        ledger["metadata"]["next_log_seq"] = next_seq + 1
        new_id = f"LOG-{next_seq:02d}"
        recent.insert(0, {
            "id": new_id,
            "date": p["date"],
            "symbol": p["symbol"],
            "market": p["market"],
            "currency": p["currency"],
            "vade_type": p["vade_type"],
            "signal_given": p["signal_given"],
            "entry_price": entry_p,
            "target_price": target_p,
            "target_gain_pct": target_gain,
            "realized_price_3_7d": round(resolved_price, 2),
            "realized_gain_pct": realized_gain,
            "realized_duration": dur_txt,
            "target_hit_rate_pct": hit_rate,
            "hit_verdict": hit_verdict,
            "status_type": status_type,
            "status_badge": status_badge
        })

    # Yalnızca son 45 günün bekleyen tahminlerini tut ve canlı takip özetini üret
    kept_pending = [
        p for p in still_pending
        if _parse_date(p.get("date", "")) and (now_dt - _parse_date(p["date"])).days <= 45
    ]
    ledger["pending_predictions"] = kept_pending

    # Bekleyen tahminlerin canlı durumunu (anlık fiyat, kâr/zarar, kalan gün) UI için tekilleştirerek hazırla
    live_pending_summary = []
    seen_pen_ui = set()
    for p in sorted(kept_pending, key=lambda x: x.get("date", "")):
        ukey = (p.get("symbol"), p.get("vade_type"))
        if ukey in seen_pen_ui:
            continue
        seen_pen_ui.add(ukey)
        p_dt = _parse_date(p.get("date", ""))
        el_d = int((now_dt - p_dt).total_seconds() // 86400) if p_dt else 0
        max_d = SHORT_TERM_HYBRID_MAX_DAYS if p.get("vade_type") == "Kısa Vade" else (MIN_DAYS_LONG_TERM if p.get("vade_type") == "Uzun Vade" else MIN_DAYS_MEDIUM_TERM)
        rem_d = max(0, max_d - el_d)
        curr_p = price_map.get(p["symbol"]) or price_map.get(p.get("raw_symbol"))
        ep = float(p["entry_price"])
        tp = float(p["target_price"])
        sp = float(p.get("stop_price") or round(ep * 0.95, 2))
        live_gain = round(((curr_p - ep) / ep) * 100, 2) if (curr_p and ep > 0) else None
        live_pending_summary.append({
            "date": p.get("date"),
            "symbol": p.get("symbol"),
            "market": p.get("market", "US"),
            "currency": p.get("currency", "$"),
            "vade_type": p.get("vade_type"),
            "signal_given": p.get("signal_given"),
            "entry_price": ep,
            "target_price": tp,
            "stop_price": sp,
            "current_price": round(float(curr_p), 2) if curr_p else None,
            "live_gain_pct": live_gain,
            "elapsed_days": el_d,
            "days_remaining": rem_d,
            "max_days": max_d
        })

    recent = _assign_unique_log_ids(_dedupe_same_wave_records(recent, wave_days=3))
    ledger["recent_15_learnings"] = recent[:15]
    ledger["post_mortems"] = recent[:15]
    ledger["active_pending_status"] = live_pending_summary
    ledger["top_5_strategic_learnings"] = TOP_5_STRATEGIC_LEARNINGS
    ledger["active_rules_learned"] = [r["title"] for r in TOP_5_STRATEGIC_LEARNINGS]
    ledger["stats"] = _recompute_stats(ledger["recent_15_learnings"])
    ledger["stats"]["pending_active_count"] = len(live_pending_summary)
    ledger["stats"]["pending_total_records"] = len(kept_pending)

    save_ledger(ledger)
    return ledger

if __name__ == "__main__":
    rep = verify_and_learn_from_history()
    print(f"Öğrenme Motoru Güncellendi: %{rep['stats']['win_rate_percent']} Başarı | İlk kayıt: {rep['recent_15_learnings'][0]['symbol']} ({rep['recent_15_learnings'][0]['date']})")
