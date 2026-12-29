#!/usr/bin/env python3
"""
Antigravity Finans Otomasyonu - Telegram Sinyal Botu (core/telegram_notifier.py)
Herhangi bir vadede (Kısa, Orta veya Uzun Vade) 'GÜÇLÜ AL' veya 'AL' (AL / AL (Düşüşü Bekle))
sinyali tespit edildiğinde — özellikle 2-3-4 aylık taban fiyat bölgesine yaklaştığında —
kullanıcıya anlık Telegram bildirimi gönderir.
"""

import os
import sys
import json
import datetime
import urllib.request
import urllib.parse
import urllib.error

TSI = datetime.timezone(datetime.timedelta(hours=3))

def now_tsi():
    return datetime.datetime.now(TSI)

try:
    from core import data_sources as _ds
    _ds.load_local_env()
except Exception:
    try:
        import data_sources as _ds
        _ds.load_local_env()
    except Exception:
        pass

def find_data_file(filename):
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, filename),
        os.path.join(here, "data", filename),
        os.path.join(os.path.dirname(here), "data", filename),
        os.path.join(os.path.dirname(here), filename)
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return candidates[1] if os.path.exists(os.path.join(here, "data")) else candidates[0]

CONFIG_FILE = find_data_file("telegram_config.json")
DATA_FILE = find_data_file("latest_analysis.json")

def load_config():
    default_config = {
        "bot_token": os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
        "chat_id": os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        "enabled": bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")),
        "alert_on_strong_buy_only": True,
        "sent_signals": {}
    }
    cfg_file = find_data_file("telegram_config.json")
    if not os.path.exists(cfg_file):
        return default_config
    try:
        with open(cfg_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            for k, v in default_config.items():
                if k not in cfg or not cfg[k]:
                    cfg[k] = v
            if os.environ.get("TELEGRAM_BOT_TOKEN"):
                cfg["bot_token"] = os.environ["TELEGRAM_BOT_TOKEN"].strip()
            if os.environ.get("TELEGRAM_CHAT_ID"):
                cfg["chat_id"] = os.environ["TELEGRAM_CHAT_ID"].strip()
            return cfg
    except Exception:
        return default_config

def save_config(cfg):
    cfg_file = find_data_file("telegram_config.json")
    os.makedirs(os.path.dirname(os.path.abspath(cfg_file)), exist_ok=True)
    with open(cfg_file, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

def send_telegram_message(text, bot_token=None, chat_id=None, parse_mode="HTML"):
    cfg = load_config()
    token = bot_token or cfg.get("bot_token")
    cid = chat_id or cfg.get("chat_id")

    if not token or not cid:
        return False, "Bot Token veya Chat ID tanımlanmamış."

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": cid,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True
    }

    try:
        data_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, 
            data=data_bytes, 
            headers={"Content-Type": "application/json; charset=utf-8"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            res_data = json.loads(resp.read().decode("utf-8"))
            if res_data.get("ok"):
                return True, "Mesaj başarıyla iletildi."
            return False, f"Telegram hatası: {res_data}"
    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf-8")
        return False, f"HTTP Hatası {e.code}: {err_msg}"
    except Exception as e:
        return False, f"Bağlantı hatası: {str(e)}"

def _classify_buy_action(action_str):
    """
    Telegram tetikleme seviyesini sınıflandırır:
      - 'STRONG_BUY': GÜÇLÜ AL
      - 'BUY': AL, AL (Düşüşü Bekle), DİP BEKLE & AL
      - None: TUT / KÂR REALİZASYONU, İZLE / DİP BEKLE, VERİ YETERSİZ (asla gönderilmez)
    """
    s = str(action_str or "").strip().upper()
    if not s or "TUT" in s or "REALİZASYON" in s or "REALIZASYON" in s or "VERİ YETERSİZ" in s:
        return None
    if s == "GÜÇLÜ AL" or s.startswith("GÜÇLÜ AL"):
        return "STRONG_BUY"
    if s == "AL" or s.startswith("AL ") or s.startswith("AL(") or "DİP BEKLE & AL" in s:
        return "BUY"
    return None

def _extract_floor_2_4m_info(item):
    """Hissenin 2-3-4 aylık taban fiyat yakınlığını price_channel verisinden çıkarır."""
    pc = item.get("price_channel") or {}
    f = pc.get("floor_2_4m")
    if isinstance(f, dict) and f.get("avg_pos_pct") is not None:
        return f
    # Eski JSON uyumluluğu: yalnızca m3 varsa 3 aylık kanalı baz al
    m3 = pc.get("m3") or {}
    if m3.get("pos_pct") is not None:
        pos3 = float(m3["pos_pct"])
        return {
            "avg_pos_pct": pos3,
            "min_pos_pct": pos3,
            "low_2m": m3.get("low"),
            "low_3m": m3.get("low"),
            "low_4m": m3.get("low"),
            "dist_2m_pct": m3.get("dist_low_pct", 0.0),
            "dist_3m_pct": m3.get("dist_low_pct", 0.0),
            "dist_4m_pct": m3.get("dist_low_pct", 0.0),
            "is_near_floor": pos3 <= 28.0
        }
    return None

def format_strong_buy_alert(item):
    tier = _classify_buy_action(item.get("action", ""))
    if not tier:
        return None

    plan = item.get("trade_plan", {})
    sim = item.get("simulation", {})
    curr = item.get("currency", (item.get("market") == "BIST" and "₺" or "$"))
    sym = item.get("symbol", "")
    market = item.get("market", "")
    name = item.get("name", "")
    action_label = str(item.get("action", "")).strip()

    curr_price = item.get("current_price")
    is_dip = bool(plan.get("is_dip_entry") and plan.get("wait_for_dip_price"))
    entry_price = plan.get("wait_for_dip_price") if is_dip else plan.get("entry", curr_price)
    target_price = plan.get("target", "--")
    profit_pct = plan.get("profit_margin_percent", "--")
    stop_price = plan.get("stop", "--")
    risk_pct = plan.get("loss_risk_percent", 2.5)
    target_days = item.get("vade_sure") or item.get("vade") or "3 - 7 İş Günü"
    confidence = item.get("confidence", 70)
    sim_win_rate = sim.get("target_rate", 50.0)
    sim_verdict = sim.get("verdict", "Dengeli")
    ch_pct = item.get("change_percent", 0.0)
    ch_str = f"+%{ch_pct}" if ch_pct >= 0 else f"%{ch_pct}"

    if curr_price is None or entry_price is None or curr_price == 100.0 or entry_price == 100.0 or curr_price <= 0:
        return None

    floor_info = _extract_floor_2_4m_info(item)
    is_near_floor = bool(floor_info and floor_info.get("is_near_floor"))

    if tier == "STRONG_BUY" and is_near_floor:
        header = "🚨🔥 <b>GÜÇLÜ AL + 2-3-4 AYLIK TABAN FIRSATI!</b> 🔥🚨"
    elif tier == "STRONG_BUY":
        header = "🚨 <b>GÜÇLÜ AL SİNYALİ ONAYLANDI!</b> 🚨"
    elif is_near_floor:
        header = f"🔥📈 <b>{action_label.upper()} — 2-3-4 AYLIK TABAN YAKLAŞIMI!</b> 📈🔥"
    else:
        header = f"📈 <b>{action_label.upper()} SİNYALİ TETİKLENDİ!</b> 📈"

    floor_block = ""
    if floor_info:
        avg_pos = floor_info.get("avg_pos_pct", "--")
        l2 = floor_info.get("low_2m")
        l3 = floor_info.get("low_3m")
        l4 = floor_info.get("low_4m")
        d2 = floor_info.get("dist_2m_pct", 0)
        d3 = floor_info.get("dist_3m_pct", 0)
        d4 = floor_info.get("dist_4m_pct", 0)
        badge_txt = "🔥 TABANA ÇOK YAKIN (ALIM BÖLGESİ)" if is_near_floor else "Kanal Konumu"
        floor_block = (
            f"\n📐 <b>2-3-4 Aylık Taban Analizi ({badge_txt} • %{avg_pos}):</b>\n"
            f"   • 2A Taban: <b>{curr}{l2}</b> (+%{d2}) | 3A: <b>{curr}{l3}</b> (+%{d3}) | 4A: <b>{curr}{l4}</b> (+%{d4})"
        )

    dip_note = ""
    if is_dip:
        dip_note = f"\n💡 <i>Dip Giriş Planı: {curr}{entry_price} destek seviyesine çekilmede kademeli alım (-%{plan.get('dip_discount_percent', 0)} iskontolu).</i>"

    now_str = now_tsi().strftime("%d.%m.%Y • %H:%M TSİ")
    vade_group = item.get("vade_group") or "Kısa Vade"
    rr_str = plan.get("risk_reward") or "1:1.8"
    q = item.get("quant_model", {})
    ml_line = f"\n🧠 <b>ML Ensemble:</b> <b>%{q.get('calibrated_prob_pct')}</b> ({q.get('hmm_regime_label', 'Aktif')})" if q.get("calibrated_prob_pct") is not None else ""

    msg = (
        f"{header}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📈 <b>Hisse:</b> <code>{sym}</code> ({market} • {name})\n"
        f"🏷️ <b>Sinyal:</b> <b>{action_label}</b> | <b>{vade_group}</b> ({target_days})\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 <b>Anlık Piyasa Fiyatı:</b> <b>{curr}{curr_price}</b> ({ch_str})\n"
        f"💵 <b>{'Beklenen Dip Girişi' if is_dip else 'Önerilen Giriş'}:</b> <b>{curr}{entry_price}</b>\n"
        f"🎯 <b>Kâr Hedefi:</b> <b>{curr}{target_price}</b> (<b>+%{profit_pct}</b>)\n"
        f"🛑 <b>Zarar Kes (Stop-Loss):</b> <b>{curr}{stop_price}</b> (-%{risk_pct})"
        f"{floor_block}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ <b>Model Güven Yüzdesi:</b> <b>%{confidence}</b>{ml_line}\n"
        f"🎲 <b>10.000x Monte Carlo:</b> <b>%{sim_win_rate}</b> ({sim_verdict})\n"
        f"📊 <b>Risk / Ödül Oranı:</b> {rr_str}"
        f"{dip_note}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⏰ <i>{now_str} • Antigravity Trade Masası</i>"
    )
    return msg

def check_and_notify_strong_buys():
    cfg = load_config()
    if not cfg.get("enabled"):
        return {"status": "skipped", "message": "Telegram bildirimleri kapalı."}

    data_file = find_data_file("latest_analysis.json")
    if not os.path.exists(data_file):
        return {"status": "no_data", "message": "Analiz verisi bulunamadı."}

    try:
        with open(data_file, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        return {"status": "error", "message": str(e)}

    # Tüm vadeler (Kısa, Orta ve Uzun Vade) taranır — tekilleştirilmiş liste
    hier = data.get("hierarchy", {})
    raw_candidates = (
        list(hier.get("kisa_vade", []))
        + list(hier.get("orta_vade", []))
        + list(hier.get("uzun_vade", []))
    )
    if not raw_candidates:
        raw_candidates = list(data.get("us_market", [])) + list(data.get("bist_market", []))

    seen_keys = set()
    candidates = []
    for it in raw_candidates:
        k = (it.get("symbol"), it.get("vade_group"))
        if k not in seen_keys:
            seen_keys.add(k)
            candidates.append(it)

    # Öncelik sıralaması: GÜÇLÜ AL -> AL + 2-3-4 Aylık Taban Fırsatı -> Normal AL (en yüksek güvenden düşüğe)
    def _prio(it):
        t = _classify_buy_action(it.get("action", ""))
        fi = _extract_floor_2_4m_info(it)
        near = 1 if (fi and fi.get("is_near_floor")) else 0
        tier_rank = 2 if t == "STRONG_BUY" else (1 if t == "BUY" else 0)
        return (tier_rank, near, int(it.get("confidence") or 0))

    candidates.sort(key=_prio, reverse=True)

    sent_signals = cfg.get("sent_signals", {})
    now = now_tsi()
    alerts_sent = []

    for item in candidates:
        sym = item.get("symbol", "")
        vade_group = item.get("vade_group", "Kısa Vade")
        plan = item.get("trade_plan", {})
        sim = item.get("simulation", {})

        # TETİKLEME SEVİYESİ: GÜÇLÜ AL + AL / AL (Düşüşü Bekle) (TUT / İZLE / VERİ YETERSİZ asla gönderilmez)
        tier = _classify_buy_action(item.get("action", ""))
        if not tier:
            continue

        floor_info = _extract_floor_2_4m_info(item)
        is_near_floor = bool(floor_info and floor_info.get("is_near_floor"))
        tier_tag = f"{tier}_FLOOR" if is_near_floor else tier
        cooldown_key = f"{sym}|{vade_group}|{tier_tag}"

        # 1. GÜVENLİK FİLTRESİ: Sahte 100.0 veya 0/negatif fiyat kontrolü
        try:
            curr_p = float(item.get("current_price") or 0.0)
            is_dip = bool(plan.get("is_dip_entry") and plan.get("wait_for_dip_price"))
            eff_entry = float((plan.get("wait_for_dip_price") if is_dip else plan.get("entry")) or 0.0)
            target_p = float(plan.get("target") or 0.0)
            stop_p = float(plan.get("stop") or 0.0)
        except (ValueError, TypeError):
            continue

        if curr_p <= 0 or eff_entry <= 0 or curr_p == 100.0 or eff_entry == 100.0:
            print(f"[Telegram Güvenlik Filtresi] {sym} için geçersiz/sahte 100.0 fiyat tespit edildi, bildirim ENGELLENDİ.")
            continue

        # Mantık Testi: Stop Loss < Giriş (veya Dip Giriş) < Kâr Hedefi
        if not (stop_p < eff_entry < target_p):
            print(f"[Telegram Güvenlik Filtresi] {sym} için hatalı stop/hedef hiyerarşisi ({stop_p} / {eff_entry} / {target_p}), bildirim ENGELLENDİ.")
            continue

        # 2. KALİTE FİLTRESİ:
        #    - GÜÇLÜ AL: Güven >= %80 ve Monte Carlo >= %55
        #    - AL / AL (Düşüşü Bekle): Güven >= %68 ve (Monte Carlo >= %45 VEYA 2-3-4 aylık tabana yakın)
        conf = int(item.get("confidence") or 0)
        target_rate = float(sim.get("target_rate") or 0.0)
        if tier == "STRONG_BUY":
            if conf < 80 or target_rate < 55.0:
                print(f"[Telegram Güvenlik Filtresi] {sym} GÜÇLÜ AL kalite eşiğini aşamadı (Güven: %{conf}, MC: %{target_rate}), ENGELLENDİ.")
                continue
        else:
            if conf < 68 or (target_rate < 45.0 and not is_near_floor):
                print(f"[Telegram Güvenlik Filtresi] {sym} AL kalite eşiğini aşamadı (Güven: %{conf}, MC: %{target_rate}, 2-4A Taban: {is_near_floor}), ENGELLENDİ.")
                continue

        # 3. SPAM ÖNLEME: Son 12 saat içinde aynı seviye/hisse/vade için bildirim gönderildi mi?
        last_sent_str = sent_signals.get(cooldown_key)
        if last_sent_str:
            try:
                last_sent = datetime.datetime.strptime(last_sent_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TSI)
                if (now - last_sent).total_seconds() < 43200:  # 12 saat soğuma süresi
                    continue
            except Exception:
                pass

        text = format_strong_buy_alert(item)
        if not text:
            continue

        ok, resp_msg = send_telegram_message(text)
        if ok:
            sent_signals[cooldown_key] = now.strftime("%Y-%m-%d %H:%M:%S")
            alerts_sent.append(f"{sym} ({vade_group} • {tier_tag})")
            print(f"[Telegram Bildirimi İletildi]: {sym} ({vade_group} • {tier_tag})")

    cfg["sent_signals"] = sent_signals
    try:
        save_config(cfg)
    except Exception:
        pass
    return {"status": "ok", "alerts_sent": alerts_sent}

if __name__ == "__main__":
    cfg = load_config()
    print("Mevcut Telegram Yapılandırması:", {
        "enabled": cfg.get("enabled"),
        "has_token": bool(cfg.get("bot_token")),
        "has_chat_id": bool(cfg.get("chat_id"))
    })
    res = check_and_notify_strong_buys()
    print("AL / GÜÇLÜ AL (+ 2-3-4 Aylık Taban) Bildirim Kontrolü:", res)
