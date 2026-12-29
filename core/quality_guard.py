#!/usr/bin/env python3
"""
Antigravity Finans Otomasyonu - Otomatik Kalite Kapısı & Hata Önleyici Zırh (core/quality_guard.py)

Bu modül, daha önce yaşanan tüm veri, haber, takvim, portföy, öğrenme defteri ve arayüz
hatalarının bir daha asla oluşmamasını sağlamak için iki katmanda çalışır:
  1) Çalışma Zamanı Öz-Onarım (validate_and_heal_payload): engine.py ve price_updater.py
     veriyi kaydetmeden önce otomatik olarak çalışır; HTML entity temizliği, alakasız/bayat
     haber elemesi, mükerrer LOG-XX tekilleştirmesi ve plan/fiyat güvenliğini zorlar.
  2) Katı Yayın Kapısı (CLI: python core/quality_guard.py --strict [--ci]):
     GitHub Actions (data dalına push öncesi & main push CI) ve yerel doğrulama için
     tüm kuralları denetler; kritik ihlal varsa çıkış kodu 1 ile bozuk yayını engeller.
"""

import argparse
import datetime
import html
import json
import os
import re
import subprocess
import sys
import tempfile

TSI = datetime.timezone(datetime.timedelta(hours=3))
BASE_DIR = (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.dirname(os.path.abspath(__file__)).endswith("core")
    else os.path.dirname(os.path.abspath(__file__))
)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
CORE_DIR = os.path.join(BASE_DIR, "core")
if CORE_DIR not in sys.path:
    sys.path.insert(0, CORE_DIR)

HEAVY_ML_PACKAGES = ("numpy", "pandas", "scikit-learn", "sklearn", "lightgbm", "catboost", "scipy", "torch", "tensorflow")


def _now_tsi():
    return datetime.datetime.now(TSI)


def _clean_text(s):
    if not isinstance(s, str):
        return ""
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def _parse_short_or_full_pub_dt(pub_str, ref_dt):
    if not pub_str:
        return None
    s = str(pub_str).replace(" TSİ", "").strip()
    for fmt in ("%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=TSI)
        except Exception:
            pass
    m = re.match(r"^(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})$", s)
    if m:
        d, mo, hh, mm = map(int, m.groups())
        yr = ref_dt.year
        try:
            cand = datetime.datetime(yr, mo, d, hh, mm, tzinfo=TSI)
            # Gelecekte 2 günden fazla görünüyorsa bir önceki yıla aittir (Ocak başında Aralık haberleri)
            if (cand - ref_dt).days > 2:
                cand = datetime.datetime(yr - 1, mo, d, hh, mm, tzinfo=TSI)
            return cand
        except Exception:
            return None
    return None


def validate_and_heal_payload(payload, strict=False):
    """
    Veri yükünü tüm güvenlik, tazelik, alaka ve tutarlılık kurallarından geçirir.
    Düzeltilebilir sorunları (HTML entity, bayat/alakasız haber, mükerrer LOG ID) otomatik temizler;
    kritik ihlalleri raporlar.
    """
    errors = []
    warnings = []
    healed = []
    checks_passed = 0
    now_dt = _now_tsi()

    if not isinstance(payload, dict):
        return {"status": "FAIL", "errors": ["Payload geçerli bir sözlük değil"], "warnings": [], "healed": [], "checks_passed": 0}

    try:
        from core import data_sources, learning_tracker
    except ImportError:
        import data_sources
        import learning_tracker

    us = payload.get("us_market") or []
    bist = payload.get("bist_market") or []
    all_assets = us + bist

    # 1. Fiyat, Plan, BIST %5 Enflasyon ve Ağırlık Kontrolleri
    if len(all_assets) < 30:
        errors.append(f"Analiz edilen hisse sayısı beklenenden düşük: {len(all_assets)}")
    else:
        checks_passed += 1

    bad_prices = []
    bad_plans = []
    bad_bist5 = []
    bad_weights = []
    missing_channel = []

    for item in all_assets:
        sym = item.get("symbol", "?")
        p = item.get("current_price")
        if p is None or p <= 0 or p == 100.0:
            bad_prices.append(f"{sym}={p}")

        tp = item.get("trade_plan") or {}
        eff = tp.get("wait_for_dip_price") if tp.get("is_dip_entry") else tp.get("entry")
        stop = tp.get("stop")
        target = tp.get("target")
        margin = tp.get("profit_margin_percent")
        if eff is None or stop is None or target is None or not (stop < eff < target) or (margin is not None and margin <= 0):
            bad_plans.append(f"{sym}(stop={stop},entry={eff},target={target},margin={margin})")

        if item.get("market") == "BIST" and item.get("vade_group") in ("Orta Vade", "Uzun Vade"):
            if (margin or 0) <= 5.0:
                bad_bist5.append(f"{sym}({margin}%)")

        sw = item.get("score_weights") or {}
        numeric_w = sum(v for k, v in sw.items() if isinstance(v, (int, float)))
        if sw and abs(numeric_w - 100) > 0.5:
            bad_weights.append(f"{sym}(sum={numeric_w})")

        if not item.get("price_channel"):
            missing_channel.append(sym)

        # Hisse bazlı haber öz-onarımı: HTML entity temizle, alakasız veya >45 gün bayat haberleri ayıkla
        raw_sn = item.get("stock_news") or []
        clean_sn = []
        removed_sn = 0
        for h in raw_sn:
            t = _clean_text(h.get("title", ""))
            if not t or "<" in t or ">" in t:
                removed_sn += 1
                continue
            if not data_sources._is_headline_relevant(t, sym.upper(), item.get("name", "")):
                removed_sn += 1
                continue
            pdt = _parse_short_or_full_pub_dt(h.get("published_at", ""), now_dt)
            if pdt and (now_dt - pdt).days > 45:
                removed_sn += 1
                continue
            h["title"] = t
            h["source"] = _clean_text(h.get("source", "Haber"))
            clean_sn.append(h)
        if removed_sn > 0:
            item["stock_news"] = clean_sn
            sc, lbl = data_sources.score_headlines_sentiment(clean_sn)
            item["news_sentiment"] = {"score": sc, "label": lbl, "headline_count": len(clean_sn)}
            healed.append(f"{sym}: {removed_sn} alakasız/bayat hisse haberi temizlendi")

    if bad_prices:
        errors.append(f"Geçersiz/uydurma fiyat tespit edildi: {bad_prices[:8]}")
    else:
        checks_passed += 1

    if bad_plans:
        errors.append(f"Stop < Giriş < Hedef kuralı ihlali: {bad_plans[:8]}")
    else:
        checks_passed += 1

    if bad_bist5:
        errors.append(f"BIST %5 enflasyon kuralı ihlali: {bad_bist5[:8]}")
    else:
        checks_passed += 1

    if bad_weights:
        errors.append(f"Faktör ağırlık toplamı 100 değil: {bad_weights[:8]}")
    else:
        checks_passed += 1

    if missing_channel:
        errors.append(f"Tavan/Taban kanalı eksik hisseler: {missing_channel[:8]}")
    else:
        checks_passed += 1

    # Hiyerarşi tutarlılığı (kisa + orta + uzun == us + bist)
    hier = payload.get("hierarchy") or {}
    h_total = sum(len(hier.get(k, [])) for k in ("kisa_vade", "orta_vade", "uzun_vade"))
    if h_total != len(all_assets):
        errors.append(f"Hiyerarşi hisse sayısı uyuşmuyor: hierarchy={h_total} vs us+bist={len(all_assets)}")
    else:
        checks_passed += 1

    # 2. Ana Piyasa Haberleri & 2027 Takvim Tazelik Kontrolü
    mo = payload.get("market_outlook") or {}
    for mkey in ("bist", "us"):
        sec = mo.get(mkey) or {}
        if not sec.get("market_trends"):
            errors.append(f"{mkey.upper()} market_trends eksik")
        raw_ln = sec.get("live_news") or []
        clean_ln = []
        for h in raw_ln:
            t = _clean_text(h.get("title", ""))
            if not t or "<" in t:
                continue
            h["title"] = t
            h["source"] = _clean_text(h.get("source", "Finans Haber"))
            pdt = _parse_short_or_full_pub_dt(h.get("published_at", ""), now_dt)
            if pdt and (now_dt - pdt).days > 14:
                warnings.append(f"{mkey.upper()} ana haberi 14 günden eski: {t[:50]}")
                continue
            clean_ln.append(h)
        if len(clean_ln) != len(raw_ln) and clean_ln:
            sec["live_news"] = clean_ln
            healed.append(f"{mkey.upper()} ana haberlerinden bayat kayıt ayıklandı")
        if not sec.get("live_news"):
            warnings.append(f"{mkey.upper()} canlı ana haber listesi boş")

        # Geçmişte kalmış eski 2026 Kasım/Aralık öncesi sabit metin kontrolü
        if now_dt.date() >= datetime.date(2026, 12, 15):
            blob = json.dumps({
                "regime": sec.get("current_regime"),
                "f7": sec.get("forecast_7d"),
                "f30": sec.get("forecast_30d")
            }, ensure_ascii=False)
            for stale_tok in ("Kasım Ayı TÜFE", "10 Aralık PPK Öncesi", "8-9 Aralık FOMC toplantısı öncesindeki", "Mevcut %3.75-%4.00"):
                if stale_tok in blob:
                    errors.append(f"{mkey.upper()} görünümünde geçmiş tarihli sabit metin tespit edildi: '{stale_tok}'")
    checks_passed += 1

    # 3. FED Faiz Radarı Matematik & Takvim Kontrolü
    fed = payload.get("fed_rate_decision") or (mo.get("us") or {}).get("fed_rate_decision") or {}
    if not fed:
        errors.append("fed_rate_decision eksik")
    else:
        cons = fed.get("consensus_percentages") or {}
        p_sum = float(cons.get("cut_percent", 0)) + float(cons.get("hold_percent", 0)) + float(cons.get("hike_percent", 0))
        if abs(p_sum - 100.0) > 0.3:
            errors.append(f"FED olasılık toplamı %100 değil: %{p_sum:.1f}")
        vc = fed.get("vote_counts") or {}
        v_sum = int(vc.get("hike_count", 0)) + int(vc.get("hold_count", 0)) + int(vc.get("cut_count", 0))
        if vc.get("total_sources") and v_sum != int(vc["total_sources"]):
            errors.append(f"FED oy toplamı tutarsız: {v_sum} != {vc['total_sources']}")
        di = fed.get("decision_info") or {}
        if di.get("days_remaining") is None or int(di.get("days_remaining", -1)) < 0:
            errors.append("FED kalan gün sayısı geçersiz/negatif")
        if not errors:
            checks_passed += 1

    # 4. Kutay'ın Portföyü Kural Kontrolü (Stop Yasağı + 3 Vade Hedefi + Kapanan Tutarlılık)
    kp = payload.get("kutay_portfolio") or {}
    kp_ok = True
    for pos in kp.get("positions", []):
        sym = pos.get("symbol", "?")
        if any("stop" in k.lower() for k in pos.keys()):
            errors.append(f"Kutay aktif pozisyonunda yasak STOP alanı bulundu: {sym}")
            kp_ok = False
        tgs = pos.get("targets") or {}
        if not all(k in tgs for k in ("short", "medium", "long")):
            errors.append(f"Kutay pozisyonunda 3 vade hedefi eksik: {sym}")
            kp_ok = False
        if pos.get("recommended_key") not in ("short", "medium", "long"):
            errors.append(f"Kutay pozisyonunda önerilen vade anahtarı geçersiz: {sym}")
            kp_ok = False
        if not pos.get("current_price") or pos["current_price"] <= 0 or pos["current_price"] == 100.0:
            errors.append(f"Kutay pozisyonunda geçersiz fiyat: {sym}={pos.get('current_price')}")
            kp_ok = False
    for cpos in kp.get("closed_positions", []):
        ec = float(cpos.get("entry_cost") or 0)
        ex = float(cpos.get("exit_price") or 0)
        if ec <= 0 or ex <= 0:
            errors.append(f"Eski pozisyon fiyatı geçersiz: {cpos.get('symbol')}")
            kp_ok = False
    if kp_ok:
        checks_passed += 1

    # 5. Kendi Kendini Geliştirme Defteri Bütünlüğü (Öz-Onarım + Doğrulama)
    lr = payload.get("learning_report") or {}
    r15 = lr.get("recent_15_learnings") or []
    ids = [r.get("id") for r in r15]
    has_dup_ids = len(set(ids)) != len(ids)
    has_bad_sig = any("TUT" in str(r.get("signal_given", "")).upper() or "REALİZASYON" in str(r.get("signal_given", "")).upper() for r in r15)
    if has_dup_ids or has_bad_sig:
        repaired = learning_tracker._sanitize_recent_list(r15, now_dt)
        lr["recent_15_learnings"] = repaired
        lr["post_mortems"] = repaired
        st = learning_tracker._recompute_stats(repaired)
        st["pending_active_count"] = lr.get("stats", {}).get("pending_active_count", len(lr.get("active_pending_status", [])))
        st["pending_total_records"] = lr.get("stats", {}).get("pending_total_records", len(lr.get("pending_predictions", [])))
        lr["stats"] = st
        r15 = repaired
        healed.append("learning_report mükerrer ID / hatalı sinyal kayıtları otomatik onarıldı")

    ids_after = [r.get("id") for r in r15]
    if len(set(ids_after)) != len(ids_after):
        errors.append(f"learning_report içinde hâlâ mükerrer ID var: {ids_after}")
    else:
        st = lr.get("stats") or {}
        if r15:
            expected_hits = sum(
                1 for r in r15
                if r.get("status_type") == "success" or (r.get("realized_gain_pct") is not None and r.get("realized_gain_pct") > 0)
            )
            expected_wr = round((expected_hits / len(r15)) * 100.0, 1)
            if abs(float(st.get("win_rate_percent", -1)) - expected_wr) > 0.2:
                errors.append(f"learning_report win_rate uyumsuz: kayıtlı={st.get('win_rate_percent')} vs gerçek={expected_wr}")
            else:
                checks_passed += 1

    # Kalite kapısı özetini metadata'ya işle
    status = "PASS" if not errors else "FAIL"
    meta = payload.setdefault("metadata", {})
    meta["quality_gate"] = {
        "status": status,
        "checks_passed": checks_passed,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "healed_count": len(healed),
        "checked_at": now_dt.strftime("%Y-%m-%d %H:%M:%S TSİ")
    }

    return {
        "status": status,
        "checks_passed": checks_passed,
        "errors": errors,
        "warnings": warnings,
        "healed": healed
    }


def audit_repository_integrity(check_js=True, check_html_sync=True):
    """
    Kod tabanı, haber takma ad kapsama oranı, takvim süreleri, Vercel konfigürasyonu,
    3 yönlü HTML senkronizasyonu, DOM ID bütünlüğü ve JS sözdizimini denetler.
    """
    errors = []
    warnings = []
    checks_passed = 0
    now_d = _now_tsi().date()

    # 1. Vercel & Requirements Kuralı
    vj_path = os.path.join(BASE_DIR, "vercel.json")
    if not os.path.exists(vj_path) or open(vj_path, "r", encoding="utf-8").read().strip() != "{}":
        errors.append("Root vercel.json boş '{}' olmalıdır!")
    else:
        checks_passed += 1

    req_path = os.path.join(BASE_DIR, "requirements.txt")
    if os.path.exists(req_path):
        req_lines = [
            ln.strip().lower() for ln in open(req_path, "r", encoding="utf-8")
            if ln.strip() and not ln.strip().startswith("#")
        ]
        bad_reqs = [ln for ln in req_lines if any(pkg in ln for pkg in HEAVY_ML_PACKAGES)]
        if bad_reqs:
            errors.append(f"Root requirements.txt ağır ML paketi içeremez: {bad_reqs}")
        else:
            checks_passed += 1

    # 2. Tüm 51+ Hisse için STOCK_NEWS_ALIASES Kapsama Denetimi
    try:
        from core import engine, data_sources, fed_rate_tracker, market_outlook
        all_syms = (
            [t["symbol"] for t in engine.CORE_US_TICKERS + engine.OPPORTUNITY_US_TICKERS]
            + [t["display"] for t in engine.CORE_BIST_TICKERS + engine.OPPORTUNITY_BIST_TICKERS]
        )
        missing_aliases = [s for s in all_syms if s not in data_sources.STOCK_NEWS_ALIASES]
        if missing_aliases:
            errors.append(f"STOCK_NEWS_ALIASES eksik hisseler (haber filtresi için şart): {missing_aliases}")
        else:
            checks_passed += 1

        # Takvim bitiş uyarısı (FOMC & TCMB PPK son tarihinden < 30 gün kaldıysa uyar)
        last_fomc = fed_rate_tracker.FOMC_SCHEDULE[-1][0]
        if (last_fomc - now_d).days < 30:
            errors.append(f"FOMC_SCHEDULE takvimi dolmak üzere (son tarih: {last_fomc}) — yeni yıl tarihlerini ekleyin!")
        else:
            checks_passed += 1

        last_ppk = market_outlook.TCMB_PPK_SCHEDULE_2027[-1][0]
        if (last_ppk - now_d).days < 30:
            errors.append(f"TCMB_PPK_SCHEDULE_2027 takvimi dolmak üzere (son tarih: {last_ppk}) — yeni yıl tarihlerini ekleyin!")
        else:
            checks_passed += 1

        # OpenMP / C++ Segfault (exit 139) önleyici iş parçacığı güvenliği kontrolü
        qm_src = open(os.path.join(CORE_DIR, "quant_model.py"), "r", encoding="utf-8").read()
        missing_ts = [tok for tok in ("_ML_FIT_LOCK", "n_jobs=1", "thread_count=1", "allow_writing_files=False") if tok not in qm_src]
        if missing_ts:
            errors.append(f"core/quant_model.py OpenMP/CatBoost iş parçacığı güvenlik kilidi eksik: {missing_ts}")
        else:
            checks_passed += 1
    except Exception as e:
        errors.append(f"Modül içe aktarma hatası: {e}")

    # 3. 3 Yönlü HTML Senkronizasyonu + Modal/DOM ID/JS Sözdizimi Güvenliği
    w_path = os.path.join(BASE_DIR, "web", "index.html")
    r_path = os.path.join(BASE_DIR, "index.html")
    p_path = os.path.join(BASE_DIR, "public", "index.html")
    if os.path.exists(w_path):
        h_web = open(w_path, "r", encoding="utf-8").read()
        if check_html_sync:
            h_root = open(r_path, "r", encoding="utf-8").read() if os.path.exists(r_path) else ""
            h_pub = open(p_path, "r", encoding="utf-8").read() if os.path.exists(p_path) else ""
            if not (h_web == h_root == h_pub):
                errors.append("web/index.html, index.html ve public/index.html birbirinden sapmış (senkronize değil)!")
            else:
                checks_passed += 1

        # DOM ID bütünlüğü
        html_no_json = re.sub(r'<script[^>]*type="application/json"[^>]*>.*?</script>', "", h_web, flags=re.DOTALL | re.IGNORECASE)
        defined_ids = set(re.findall(r'\bid=["\']([^"\']+)["\']', h_web))
        used_ids = set(re.findall(r'getElementById\(\s*["\']([^"\']+)["\']\s*\)', html_no_json))
        missing_ids = sorted(used_ids - defined_ids)
        if missing_ids:
            errors.append(f"JS tarafından çağrılan ama HTML'de olmayan DOM ID'leri: {missing_ids}")
        else:
            checks_passed += 1

        # Inline JS blokları: <script> içinde çıplak modal kontrolü & node --check
        if check_js:
            script_re = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.DOTALL | re.IGNORECASE)
            node_available = True
            js_idx = 0
            for m in script_re.finditer(h_web):
                attrs = m.group("attrs") or ""
                body = (m.group("body") or "").strip()
                if not body or "application/json" in attrs.lower() or "src=" in attrs.lower():
                    continue
                js_idx += 1
                if node_available:
                    tpath = None
                    try:
                        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                            tf.write(body)
                            tpath = tf.name
                        res = subprocess.run(["node", "--check", tpath], capture_output=True, text=True, timeout=15)
                        if res.returncode != 0:
                            errors.append(f"JS blok #{js_idx} node --check hatası (çıplak HTML/sözdizimi): {res.stderr.strip()[:200]}")
                    except FileNotFoundError:
                        node_available = False
                        warnings.append("node kurulu değil; JS sözdizimi kontrolü atlandı")
                    finally:
                        if tpath and os.path.exists(tpath):
                            try:
                                os.unlink(tpath)
                            except Exception:
                                pass
            if js_idx > 0 and not any("node --check hatası" in e for e in errors):
                checks_passed += 1

    return {
        "status": "PASS" if not errors else "FAIL",
        "checks_passed": checks_passed,
        "errors": errors,
        "warnings": warnings
    }


def main():
    parser = argparse.ArgumentParser(description="Antigravity Quality Guard")
    parser.add_argument("--strict", action="store_true", help="Kritik hata varsa çıkış kodu 1 ile dur")
    parser.add_argument("--ci", action="store_true", help="GitHub Actions data-dalı tarama kapısı (sadece veri + repo kuralları)")
    parser.add_argument("--repo-only", action="store_true", help="Yalnızca kod tabanı, HTML senkronizasyonu ve JS kontrolü")
    args = parser.parse_args()

    all_errors = []
    all_warnings = []

    if not args.repo_only:
        data_file = os.path.join(BASE_DIR, "data", "latest_analysis.json")
        if os.path.exists(data_file):
            with open(data_file, "r", encoding="utf-8") as f:
                payload = json.load(f)
            d_res = validate_and_heal_payload(payload, strict=args.strict)
            print(f"[QUALITY-GATE DATA] {d_res['status']} | Kontroller: {d_res['checks_passed']} | Onarılan: {len(d_res['healed'])} | Uyarı: {len(d_res['warnings'])} | Hata: {len(d_res['errors'])}")
            for h in d_res["healed"]:
                print(f"  [HEALED] {h}")
            for w in d_res["warnings"]:
                print(f"  [WARN]   {w}")
            for e in d_res["errors"]:
                print(f"  [ERROR]  {e}")
            all_errors.extend(d_res["errors"])
            all_warnings.extend(d_res["warnings"])
        else:
            all_errors.append("data/latest_analysis.json bulunamadı")

    r_res = audit_repository_integrity(check_js=not args.ci, check_html_sync=not args.ci)
    print(f"[QUALITY-GATE REPO] {r_res['status']} | Kontroller: {r_res['checks_passed']} | Uyarı: {len(r_res['warnings'])} | Hata: {len(r_res['errors'])}")
    for w in r_res["warnings"]:
        print(f"  [WARN]   {w}")
    for e in r_res["errors"]:
        print(f"  [ERROR]  {e}")
    all_errors.extend(r_res["errors"])
    all_warnings.extend(r_res["warnings"])

    if args.strict and all_errors:
        print(f"\n[BLOCKED] Kalite kapısı {len(all_errors)} kritik hata nedeniyle yayını durdurdu!")
        sys.exit(1)

    print("\n[PASS] Tüm önleyici kalite kapıları başarıyla geçildi.")


if __name__ == "__main__":
    main()
