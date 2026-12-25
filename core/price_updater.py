#!/usr/bin/env python3
"""
Hafif ve Hızlı Fiyat & Haber Güncelleme Motoru (core/price_updater.py v3)
- ThreadPoolExecutor ile tüm BIST & ABD hisselerini paralel olarak ~1 saniyede çeker.
- Her sunucuda (Windows, GitHub Actions, Vercel) sabit Türkiye Saati (TSİ / UTC+3) kullanır.
- Yazılabilir ortamlarda tüm JSON kopyalarını + HTML gömülü veriyi günceller;
  Vercel salt-okunur bulut ortamında /tmp önbelleğine yazar ve güncel veriyi doğrudan döndürür.
"""

import os
import sys
import json
import math
import time
import random
import datetime
import tempfile
import urllib.request
import urllib.parse
import types
from concurrent.futures import ThreadPoolExecutor

TSI = datetime.timezone(datetime.timedelta(hours=3))

def now_tsi():
    return datetime.datetime.now(TSI)

here = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.dirname(here) if here.endswith("core") else here

if "core" not in sys.modules:
    core_pkg = types.ModuleType("core")
    core_dir = os.path.join(root_dir, "core")
    core_pkg.__path__ = [core_dir] if os.path.exists(core_dir) else [root_dir]
    sys.modules["core"] = core_pkg

for p in (os.path.join(root_dir, "core"), root_dir):
    if os.path.exists(p) and p not in sys.path:
        sys.path.insert(0, p)

from core import kutay_portfolio

TMP_DATA_FILE = os.path.join(tempfile.gettempdir(), "latest_analysis.json")
DATA_BRANCH_RAW_URL = "https://raw.githubusercontent.com/kutay-kocak/FinanceBot/data/data/latest_analysis.json"

def get_best_data_file():
    candidates = [
        os.path.join(root_dir, "data", "latest_analysis.json"),
        os.path.join(root_dir, "latest_analysis.json"),
        TMP_DATA_FILE
    ]
    existing = [c for c in candidates if os.path.exists(c)]
    if not existing:
        return candidates[0]
    existing.sort(key=lambda x: os.path.getmtime(x), reverse=True)
    return existing[0]

def _load_freshest_base_data():
    """Yerel/tmp dosyası ile GitHub 'data' dalını karşılaştırır; en güncel ML analizini temel alır."""
    source_file = get_best_data_file()
    data = None
    if os.path.exists(source_file):
        try:
            with open(source_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = None

    # Bulut (Vercel) veya yerel dosya eskiyse 'data' dalındaki en son ML taramasını çek (CDN cache-busting ile)
    try:
        bust_url = f"{DATA_BRANCH_RAW_URL}?t={int(time.time())}"
        req = urllib.request.Request(bust_url, headers={"User-Agent": "FinanceBot/2.1"})
        with urllib.request.urlopen(req, timeout=5) as r:
            rem = json.loads(r.read().decode("utf-8"))
        if rem and rem.get("metadata"):
            loc_sim = (data or {}).get("metadata", {}).get("last_simulation_run", "")
            rem_sim = rem.get("metadata", {}).get("last_simulation_run", "")
            loc_upd = (data or {}).get("metadata", {}).get("last_price_update", "")
            rem_upd = rem.get("metadata", {}).get("last_price_update", "")
            if data is None or rem_sim > loc_sim or (rem_sim == loc_sim and rem_upd > loc_upd):
                data = rem
    except Exception:
        pass
    return data

def _parse_tsi_ts(ts_str):
    if not ts_str:
        return None
    try:
        clean = str(ts_str).replace(" TSİ", "").strip()
        return datetime.datetime.strptime(clean, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TSI)
    except Exception:
        return None

def _refresh_monte_carlo_for_item(item, replays=2500):
    """
    Ağır ML kütüphanesi gerektirmeden (Vercel'de %100 uyumlu), güncel fiyat + GARCH oynaklığına göre
    Zaman Makinesi (Monte Carlo) hedef/stop olasılıklarını canlı tazeler.
    """
    plan = item.get("trade_plan") or {}
    curr_p = float(item.get("current_price") or 0.0)
    target = float(plan.get("target") or 0.0)
    stop = float(plan.get("stop") or 0.0)
    if curr_p <= 0 or target <= curr_p or stop <= 0 or stop >= curr_p:
        return False

    q = item.get("quant_model") or {}
    ann_vol = float(q.get("garch_annual_vol_pct") or 32.0) / 100.0
    daily_vol = max(0.008, min(0.08, ann_vol / math.sqrt(252.0)))
    vade = item.get("vade_group") or "Kısa Vade"
    days = 7 if "Kısa" in vade else (15 if "Orta" in vade else 25)
    # 5 dakikalık adım eşdeğeri yerine günlük 2 alt-adım (hızlı & tutarlı)
    steps = days * 2
    step_vol = daily_vol / math.sqrt(2.0)

    rng = random.Random(hash((item.get("symbol"), round(curr_p, 2), days)) & 0xFFFFFFFF)
    target_hits = 0
    stop_hits = 0
    open_hits = 0

    for _ in range(replays):
        p = curr_p
        done = False
        for _ in range(steps):
            z = rng.gauss(0.0, step_vol)
            p_next = p * math.exp(z)
            low_w = min(p, p_next) * (1.0 - step_vol * 0.35)
            high_w = max(p, p_next) * (1.0 + step_vol * 0.35)
            p = p_next
            if low_w <= stop:
                stop_hits += 1
                done = True
                break
            if high_w >= target:
                target_hits += 1
                done = True
                break
        if not done:
            if p >= curr_p:
                target_hits += 1
            else:
                open_hits += 1

    t_rate = round((target_hits / replays) * 100, 1)
    s_rate = round((stop_hits / replays) * 100, 1)
    o_rate = round(max(0.0, 100.0 - t_rate - s_rate), 1)
    if t_rate >= 65:
        verdict = "Kuvvetle Hedefe Meyilli (İstatistiksel Üstünlük)"
    elif t_rate >= 52:
        verdict = "Hedefe Meyilli (Pozitif Beklenti)"
    elif abs(t_rate - s_rate) <= 6:
        verdict = "Yazı-Tura Düzeyi (Dengeli / Nötr)"
    else:
        verdict = "Stopa Meyilli (Yüksek Risk)"

    sim = item.get("simulation") or {}
    sim["target_rate"] = t_rate
    sim["stop_rate"] = s_rate
    sim["open_rate"] = o_rate
    sim["verdict"] = verdict
    sim["live_recalibrated"] = True
    item["simulation"] = sim
    return True

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"

def fetch_fast_quote(symbol):
    # Finnhub API anahtarı tanımlıysa ABD hisselerinde gerçek zamanlı Finnhub'ı önceliklendir
    if ".IS" not in symbol and os.environ.get("FINNHUB_API_KEY"):
        try:
            from core import data_sources
            fp, fch = data_sources.fetch_finnhub_quote(symbol)
            if fp is not None:
                return fp, fch
        except Exception:
            pass
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=1d&interval=5m"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            meta = data["chart"]["result"][0]["meta"]
            curr_price = meta.get("regularMarketPrice")
            prev_close = meta.get("chartPreviousClose")
            if curr_price and curr_price > 0 and curr_price != 100.0:
                if prev_close and prev_close > 0:
                    ch_p = round(((curr_price - prev_close) / prev_close) * 100, 2)
                else:
                    ch_p = 0.0
                return round(curr_price, 2), ch_p
    except Exception:
        pass
    return None, None

def update_prices_only(refresh_news=True):
    data = _load_freshest_base_data()
    if not data:
        return None

    now_dt = now_tsi()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now_dt.strftime('%H:%M:%S')} TSİ] Hızlı Fiyat Güncellemesi Başladı...")

    # Tüm benzersiz sembolleri topla ve paralel çek
    unique_symbols = set()
    for grp in (data.get("us_market", []), data.get("bist_market", [])):
        for it in grp:
            raw_sym = it.get("raw_symbol", it.get("symbol"))
            if raw_sym:
                unique_symbols.add(raw_sym)
    hier = data.get("hierarchy", {})
    for k in ("kisa_vade", "orta_vade", "uzun_vade"):
        for it in hier.get(k, []):
            raw_sym = it.get("raw_symbol", it.get("symbol"))
            if raw_sym:
                unique_symbols.add(raw_sym)
    # Kutay aktif pozisyon sembollerini de garanti altına al
    for pos in kutay_portfolio.KUTAY_POSITIONS_DEF:
        unique_symbols.add(pos.get("raw_symbol", pos["symbol"]))

    price_cache = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        fut_map = {sym: ex.submit(fetch_fast_quote, sym) for sym in unique_symbols}
        for sym, fut in fut_map.items():
            try:
                p, ch = fut.result()
                if p is not None:
                    price_cache[sym] = (p, ch)
            except Exception:
                pass

    sim_dt = _parse_tsi_ts(data.get("metadata", {}).get("last_simulation_run") or data.get("metadata", {}).get("last_run"))
    sim_is_stale = (sim_dt is None) or ((now_dt - sim_dt).total_seconds() > 7200)
    recalibrated_count = 0

    def update_item_price(item):
        nonlocal recalibrated_count
        raw_sym = item.get("raw_symbol", item.get("symbol"))
        if raw_sym in price_cache:
            old_p = float(item.get("current_price") or 0.0)
            new_p, new_ch = price_cache[raw_sym]
            item["current_price"] = new_p
            item["change_percent"] = new_ch
            target = item["trade_plan"]["target"]
            item["trade_plan"]["profit_margin_percent"] = round(((target - new_p) / new_p) * 100, 2)
            item["updated_at"] = now_str
            # Simülasyon 2 saatten eskiyse veya fiyat >= %1.5 oynadıysa Zaman Makinesi olasılıklarını tazele
            price_moved = (old_p > 0 and abs(new_p - old_p) / old_p >= 0.015)
            if sim_is_stale or price_moved:
                if _refresh_monte_carlo_for_item(item):
                    recalibrated_count += 1

    for it in data.get("us_market", []):
        update_item_price(it)
    for it in data.get("bist_market", []):
        update_item_price(it)
    for k in ("kisa_vade", "orta_vade", "uzun_vade"):
        for it in hier.get(k, []):
            update_item_price(it)

    # BIST Enflasyon Kuralı: Orta ve Uzun vadede %5 veya altı kâr hedefli BIST tahminleri siteden gizlenir
    def _bist_margin_ok(item):
        if item.get("market") == "BIST" and item.get("vade_group") in ("Orta Vade", "Uzun Vade"):
            if item.get("trade_plan", {}).get("profit_margin_percent", 0) <= 5.0:
                return False
        return True

    data["bist_market"] = [it for it in data.get("bist_market", []) if _bist_margin_ok(it)]
    for k in ("orta_vade", "uzun_vade"):
        if k in hier:
            hier[k] = [it for it in hier.get(k, []) if _bist_margin_ok(it)]

    # Kutay'ın Pozisyonlarını güncel fiyatlarla yeniden hesapla (price_cache yedekli)
    all_assets = list(data.get("us_market", [])) + list(data.get("bist_market", []))
    existing_syms = {a.get("raw_symbol", a.get("symbol")) for a in all_assets}
    for sym, (p_val, _) in price_cache.items():
        if sym not in existing_syms:
            all_assets.append({"symbol": sym.replace(".IS", ""), "raw_symbol": sym, "current_price": p_val})

    data["kutay_portfolio"] = kutay_portfolio.evaluate_kutay_positions(all_assets)

    # Öğrenme raporunu her fiyat güncellemesinde (5+ gün / 14+ gün kuralıyla) canlı doğrula ve yenile
    try:
        from core import learning_tracker
        data["learning_report"] = learning_tracker.verify_and_learn_from_history(all_assets)
    except Exception as e:
        print(f"Learning report senkronizasyon hatası: {e}")

    # Piyasa Görünümü, Canlı Haberler ve FED Radarını yenile
    if refresh_news or "market_outlook" not in data or "fed_rate_decision" not in data:
        try:
            from core import market_outlook
            from core import fed_rate_tracker
            outlook = market_outlook.get_market_outlook()
            data["market_outlook"] = outlook
            data["fed_rate_decision"] = outlook.get("us", {}).get("fed_rate_decision") or fed_rate_tracker.get_fed_rate_forecast()
        except Exception as e:
            print(f"Market outlook senkronizasyon hatası: {e}")

    if "metadata" not in data:
        data["metadata"] = {}

    if "last_simulation_run" not in data["metadata"]:
        data["metadata"]["last_simulation_run"] = data["metadata"].get("last_run", now_str)
    elif sim_is_stale and recalibrated_count > 0:
        data["metadata"]["last_simulation_run"] = now_str

    data["metadata"]["last_price_update"] = now_str
    data["metadata"]["simulation_recalibrated_assets"] = recalibrated_count
    data["metadata"]["timezone"] = "TSİ (UTC+3)"

    # Canlı fiyat/haber tazelemesi sonrası otomatik Kalite Kapısı & Öz-Onarım
    try:
        from core import quality_guard
        quality_guard.validate_and_heal_payload(data, strict=False)
    except Exception as e:
        print(f"Kalite kapısı notu: {e}")

    save_targets = [
        os.path.join(root_dir, "data", "latest_analysis.json"),
    ]
    wrote_project_disk = False
    for target_path in save_targets:
        try:
            parent_d = os.path.dirname(target_path)
            if os.path.exists(parent_d):
                with open(target_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                wrote_project_disk = True
        except Exception:
            pass

    # Vercel / bulut salt-okunur dosya sistemi için /tmp önbelleği
    try:
        with open(TMP_DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

    # 0ms Gömülü Veri Zırhı: Yazılabilir ortamda HTML dosyalarına göm
    if wrote_project_disk:
        try:
            from core import embed_data
            embed_data.embed()
        except Exception as e:
            print(f"Gömülü veri zırhı notu: {e}")

    # Kısa vadeli GÜÇLÜ AL sinyallerini kontrol et ve Telegram bildirimi gönder
    try:
        from core import telegram_notifier
        telegram_notifier.check_and_notify_strong_buys()
    except Exception as e:
        print(f"Telegram bildirim kontrolü hatası: {e}")

    print(f"[{now_tsi().strftime('%H:%M:%S')} TSİ] [OK] Fiyatlar, portföy kârları ve haber verileri güncellendi!")
    return data

if __name__ == "__main__":
    update_prices_only(refresh_news=True)
