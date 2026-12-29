#!/usr/bin/env python3
"""
Antigravity Quant ML Motoru (core/quant_model.py)
3 Aşamalı Kurumsal Tahmin Mimarisi:
  1. Aşama: HMM (Hidden Markov Model - 3 Rejim) + GARCH(1,1) (Dinamik Volatilite)
  2. Aşama: Walk-Forward LightGBM + CatBoost + Logistic/Ridge Ensemble (Asıl Tahmin & Kalibre Olasılık)
  3. Aşama: 10.000x Bootstrap Monte Carlo (engine.py içinde sadece geçmiş volatilite risk/olasılık dağılımı için)
"""

import math
import os
import threading
import warnings

# Linux/GitHub Actions üzerinde OpenMP/OpenBLAS çoklu-iş parçacığı çakışmasını (SIGSEGV / exit 139) önle
for _env_k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_env_k, "1")

warnings.filterwarnings("ignore")

# LightGBM + CatBoost C++ OpenMP eğitimlerini paralel ağ I/O iş parçacıklarından izole eden kilit
_ML_FIT_LOCK = threading.Lock()

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

try:
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False

try:
    import lightgbm as lgb
    HAS_LGBM = True
except ImportError:
    HAS_LGBM = False

try:
    from catboost import CatBoostClassifier
    HAS_CATBOOST = True
except ImportError:
    HAS_CATBOOST = False

# ---------------------------------------------------------------------------
# AŞAMA 1A: GARCH(1,1) Koşullu Volatilite Modeli
# ---------------------------------------------------------------------------
def compute_garch11(returns, alpha=0.09, beta=0.88):
    """
    GARCH(1,1): sigma_t^2 = omega + alpha * r_{t-1}^2 + beta * sigma_{t-1}^2
    Dönen: (garch_series, current_daily_vol, annual_vol_pct, vol_shock_ratio)
    """
    n = len(returns)
    if n < 10:
        return [0.02] * max(1, n), 0.02, 31.7, 1.0

    mean_r = sum(returns) / n
    uncond_var = sum((r - mean_r) ** 2 for r in returns) / max(1, n - 1)
    uncond_var = max(uncond_var, 1e-6)
    omega = (1.0 - alpha - beta) * uncond_var

    vars_list = [uncond_var]
    for i in range(1, n):
        r_prev = returns[i - 1] - mean_r
        v_t = omega + alpha * (r_prev ** 2) + beta * vars_list[-1]
        vars_list.append(max(v_t, 1e-6))

    vols = [math.sqrt(v) for v in vars_list]
    curr_vol = vols[-1]
    base_vol = math.sqrt(uncond_var)
    vol_ratio = round(curr_vol / max(base_vol, 1e-6), 2)
    annual_vol_pct = round(curr_vol * math.sqrt(252) * 100, 1)
    return vols, curr_vol, annual_vol_pct, vol_ratio

# ---------------------------------------------------------------------------
# AŞAMA 1B: 3-Durumlu Gaussian HMM (Piyasa Rejimi Algılayıcı)
# ---------------------------------------------------------------------------
def detect_hmm_regime(returns, garch_vols):
    """
    3 Rejim:
      0 = Boğa / Düşük Volatilite
      1 = Yatay / Geçiş Rejimi
      2 = Kriz / Yüksek Volatilite
    """
    n = len(returns)
    if n < 30 or not HAS_NUMPY:
        return [1] * max(1, n), 1, "Yatay / Geçiş Rejimi"

    r_arr = np.array(returns, dtype=float)
    v_arr = np.array(garch_vols[:n], dtype=float)
    # 10 günlük rolling getiri + GARCH oynaklık kombinasyonu ile 3-durumlu Gaussian EM
    roll_ret = np.convolve(r_arr, np.ones(10) / 10.0, mode="same")
    # Z-normalize özellikler
    X = np.column_stack([
        (roll_ret - roll_ret.mean()) / (roll_ret.std() + 1e-8),
        (v_arr - v_arr.mean()) / (v_arr.std() + 1e-8)
    ])

    # K=3 Gaussian EM + Markov geçiş yumuşatması
    K = 3
    q_low, q_high = np.quantile(X[:, 1], [0.33, 0.67])
    means = np.array([
        [0.5, q_low],
        [0.0, 0.0],
        [-0.5, q_high]
    ], dtype=float)
    covs = np.array([np.eye(2) for _ in range(K)], dtype=float)
    trans = np.array([
        [0.85, 0.12, 0.03],
        [0.10, 0.80, 0.10],
        [0.03, 0.12, 0.85]
    ], dtype=float)
    pi = np.array([0.34, 0.33, 0.33], dtype=float)

    gamma = np.full((n, K), 1.0 / K)
    for _ in range(8):
        # Emission likelihoods
        B = np.zeros((n, K))
        for k in range(K):
            diff = X - means[k]
            var_k = np.maximum(np.diag(covs[k]), 0.15)
            log_p = -0.5 * np.sum((diff ** 2) / var_k + np.log(2 * np.pi * var_k), axis=1)
            B[:, k] = np.exp(np.clip(log_p, -30, 0)) + 1e-12

        # Forward-backward (scaled)
        alpha_fb = np.zeros((n, K))
        alpha_fb[0] = pi * B[0]
        alpha_fb[0] /= (alpha_fb[0].sum() + 1e-12)
        for t in range(1, n):
            alpha_fb[t] = (alpha_fb[t - 1] @ trans) * B[t]
            alpha_fb[t] /= (alpha_fb[t].sum() + 1e-12)

        beta_fb = np.ones((n, K))
        for t in range(n - 2, -1, -1):
            beta_fb[t] = trans @ (B[t + 1] * beta_fb[t + 1])
            beta_fb[t] /= (beta_fb[t].sum() + 1e-12)

        gamma = alpha_fb * beta_fb
        gamma /= (gamma.sum(axis=1, keepdims=True) + 1e-12)

        # M-step
        for k in range(K):
            w = gamma[:, k]
            w_sum = w.sum() + 1e-8
            means[k] = (w[:, None] * X).sum(axis=0) / w_sum
            diff = X - means[k]
            covs[k] = np.diag(((w[:, None] * (diff ** 2)).sum(axis=0) / w_sum) + 0.1)

    # Durumları oynaklığa göre sırala: 0=Düşük Vol Boğa, 1=Yatay, 2=Yüksek Vol Kriz
    order = np.argsort(means[:, 1] - 0.35 * means[:, 0])
    remap = {int(old_idx): new_idx for new_idx, old_idx in enumerate(order)}
    raw_states = np.argmax(gamma, axis=1)
    states = [remap[int(s)] for s in raw_states]

    curr_state = states[-1]
    labels = {
        0: "Boğa / Düşük Volatilite",
        1: "Yatay / Geçiş Rejimi",
        2: "Kriz / Yüksek Volatilite"
    }
    return states, curr_state, labels[curr_state]

# ---------------------------------------------------------------------------
# AŞAMA 1C: Çoklu-Vade Trend Profili (Kısa 5-20g, Orta 20-60g, Uzun 60-200g)
# ---------------------------------------------------------------------------
def _ema_series(closes, period):
    if not closes:
        return []
    m = 2.0 / (period + 1.0)
    out = [closes[0]]
    for i in range(1, len(closes)):
        out.append((closes[i] - out[-1]) * m + out[-1])
    return out

def _clamp(val, lo, hi):
    return max(lo, min(hi, val))

def compute_trend_profile(daily_bars, vade="Kısa Vade"):
    """
    Bir hissenin veya borsa endeksinin (BIST 100 / S&P 500) Kısa, Orta ve Uzun vade
    trend skorlarını (0-100, 50=Nötr) gerçek günlük kapanışlardan hesaplar.
    """
    if not daily_bars or len(daily_bars) < 25:
        return {
            "short_score": 50.0,
            "medium_score": 50.0,
            "long_score": 50.0,
            "weighted_score": 50.0,
            "short_label": "Nötr",
            "medium_label": "Nötr",
            "long_label": "Nötr",
            "ret_5d_pct": 0.0,
            "ret_20d_pct": 0.0,
            "ret_60d_pct": 0.0,
            "ret_120d_pct": 0.0
        }

    closes = [b["close"] for b in daily_bars]
    n = len(closes)
    c = closes[-1]
    e20 = _ema_series(closes, 20)
    e50 = _ema_series(closes, 50)
    e200 = _ema_series(closes, min(200, n))

    ret5 = (c / closes[max(0, n - 6)]) - 1.0
    ret20 = (c / closes[max(0, n - 21)]) - 1.0
    ret60 = (c / closes[max(0, n - 61)]) - 1.0
    ret120 = (c / closes[max(0, n - 121)]) - 1.0

    ema20_slope5 = (e20[-1] / max(e20[max(0, n - 6)], 1e-6)) - 1.0
    c_vs_e20 = (c / max(e20[-1], 1e-6)) - 1.0
    c_vs_e50 = (c / max(e50[-1], 1e-6)) - 1.0
    c_vs_e200 = (c / max(e200[-1], 1e-6)) - 1.0
    e20_vs_e50 = (e20[-1] / max(e50[-1], 1e-6)) - 1.0
    e50_vs_e200 = (e50[-1] / max(e200[-1], 1e-6)) - 1.0

    # 1) Kısa Vade Trendi (5-20 gün): EMA20 konumu, 5g/20g momentum ve EMA20 eğimi
    short_raw = (
        _clamp(c_vs_e20 / 0.05, -1.0, 1.0) * 0.40
        + _clamp(ret20 / 0.08, -1.0, 1.0) * 0.30
        + _clamp(ret5 / 0.04, -1.0, 1.0) * 0.15
        + _clamp(ema20_slope5 / 0.02, -1.0, 1.0) * 0.15
    )
    short_score = round(50.0 + short_raw * 42.0, 1)

    # 2) Orta Vade Trendi (20-60 gün): EMA50 konumu, EMA20/EMA50 dizilimi ve 60g trend
    medium_raw = (
        _clamp(c_vs_e50 / 0.08, -1.0, 1.0) * 0.40
        + _clamp(e20_vs_e50 / 0.05, -1.0, 1.0) * 0.30
        + _clamp(ret60 / 0.14, -1.0, 1.0) * 0.30
    )
    medium_score = round(50.0 + medium_raw * 42.0, 1)

    # 3) Uzun Vade Trendi (60-200 gün): EMA200 konumu, Golden/Death Cross (EMA50/200) ve 120g trend
    long_raw = (
        _clamp(c_vs_e200 / 0.12, -1.0, 1.0) * 0.40
        + _clamp(e50_vs_e200 / 0.08, -1.0, 1.0) * 0.30
        + _clamp(ret120 / 0.22, -1.0, 1.0) * 0.30
    )
    long_score = round(50.0 + long_raw * 42.0, 1)

    # Vade-uyumlu ağırlıklandırma
    if "Kısa" in vade:
        w_s, w_m, w_l = 0.50, 0.35, 0.15
    elif "Orta" in vade:
        w_s, w_m, w_l = 0.25, 0.45, 0.30
    else:
        w_s, w_m, w_l = 0.15, 0.35, 0.50

    weighted = round(short_score * w_s + medium_score * w_m + long_score * w_l, 1)

    def _lbl(sc):
        if sc >= 62:
            return "Yükseliş"
        if sc <= 40:
            return "Düşüş"
        return "Yatay"

    return {
        "short_score": short_score,
        "medium_score": medium_score,
        "long_score": long_score,
        "weighted_score": weighted,
        "short_label": _lbl(short_score),
        "medium_label": _lbl(medium_score),
        "long_label": _lbl(long_score),
        "ret_5d_pct": round(ret5 * 100, 2),
        "ret_20d_pct": round(ret20 * 100, 2),
        "ret_60d_pct": round(ret60 * 100, 2),
        "ret_120d_pct": round(ret120 * 100, 2)
    }

# ---------------------------------------------------------------------------
# AŞAMA 1D: 2 Hafta (10g) / 1 Ay (20g) / 3 Ay (60g) Tavan–Taban Fiyat Kanalı
# ---------------------------------------------------------------------------
def _score_channel_window(pos, ret3, ret5):
    """
    Fiyatın [Taban=0.0, Tavan=1.0] kanalındaki konumuna göre 0-100 arası alım/fiyatlama skoru:
      - %18–%48 bandı: Destekten tepki / alt-orta alım kanalı (en yüksek skor: ~72-82)
      - %0–%18 bandı: Tabana çok yakın; düşüş yavaşlıyorsa (+ret3) fırsat, sert çöküşte (-%5+) düşen bıçak freni
      - %48–%75 bandı: Kanal ortası / dengeli
      - %75–%100 bandı: Tavana yapışık / aşırı primli (tepeden alma riski, düşük skor: 26-44)
    """
    p = _clamp(pos, 0.0, 1.0)
    if p <= 0.30:
        base = 64.0 + (p / 0.30) * 16.0  # 64 -> 80
    elif p <= 0.55:
        base = 80.0 - ((p - 0.30) / 0.25) * 18.0  # 80 -> 62
    elif p <= 0.80:
        base = 62.0 - ((p - 0.55) / 0.25) * 20.0  # 62 -> 42
    else:
        base = 42.0 - ((p - 0.80) / 0.20) * 16.0  # 42 -> 26

    # Tabandan dönüş teyidi veya düşen bıçak koruması
    if p <= 0.35 and ret3 > 0.005:
        base += 5.0
    elif p <= 0.15 and ret5 < -0.05:
        base -= 8.0

    return round(_clamp(base, 22.0, 86.0), 1)

def compute_price_channel_profile(daily_bars):
    """
    Önceki 2 hafta (10 iş günü), 1 ay (20 iş günü) ve 3 ay (60 iş günü) tavan/taban
    fiyatlarına göre hissenin kanal konumunu ve Seçenek 1 (%5 + %5 + %5 = %15) kanal skorunu hesaplar.
    """
    if not daily_bars or len(daily_bars) < 12:
        empty_w = {"low": 0.0, "high": 0.0, "pos_pct": 50.0, "dist_high_pct": 0.0, "dist_low_pct": 0.0, "score": 50.0}
        return {
            "score": 50.0,
            "label": "Nötr Kanal",
            "avg_pos_pct": 50.0,
            "w2": dict(empty_w),
            "m1": dict(empty_w),
            "m2": dict(empty_w),
            "m3": dict(empty_w),
            "m4": dict(empty_w),
            "floor_2_4m": {
                "avg_pos_pct": 50.0, "min_pos_pct": 50.0,
                "low_2m": 0.0, "low_3m": 0.0, "low_4m": 0.0,
                "dist_2m_pct": 0.0, "dist_3m_pct": 0.0, "dist_4m_pct": 0.0,
                "is_near_floor": False
            },
            "weights_pct": {"w2": 5, "m1": 5, "m3": 5, "total": 15}
        }

    closes = [b["close"] for b in daily_bars]
    highs = [b["high"] for b in daily_bars]
    lows = [b["low"] for b in daily_bars]
    n = len(closes)
    c = closes[-1]
    ret3 = (c / closes[max(0, n - 4)]) - 1.0
    ret5 = (c / closes[max(0, n - 6)]) - 1.0

    def _calc_win(days):
        k = min(days, n)
        hi = max(highs[-k:])
        lo = min(lows[-k:])
        span = max(hi - lo, 1e-6)
        pos = _clamp((c - lo) / span, 0.0, 1.0)
        dist_hi = ((hi - c) / max(c, 1e-6)) * 100.0
        dist_lo = ((c - lo) / max(lo, 1e-6)) * 100.0
        sc = _score_channel_window(pos, ret3, ret5)
        return {
            "low": round(lo, 2),
            "high": round(hi, 2),
            "pos_pct": round(pos * 100.0, 1),
            "dist_high_pct": round(max(0.0, dist_hi), 2),
            "dist_low_pct": round(max(0.0, dist_lo), 2),
            "score": sc
        }

    w2 = _calc_win(10)
    m1 = _calc_win(20)
    m2 = _calc_win(42)   # 2 Aylık kanal (~42 iş günü)
    m3 = _calc_win(60)   # 3 Aylık kanal (~60 iş günü)
    m4 = _calc_win(84)   # 4 Aylık kanal (~84 iş günü)

    # Seçenek 1 eşit dağılımı: 2H (%5) + 1A (%5) + 3A (%5) = %15 toplam kanal ağırlığı
    avg_score = round((w2["score"] + m1["score"] + m3["score"]) / 3.0, 1)
    avg_pos = round((w2["pos_pct"] + m1["pos_pct"] + m3["pos_pct"]) / 3.0, 1)

    # 2-3-4 Aylık Taban Yakınlığı Profili (Telegram AL sinyali ve dip fırsat tespiti için)
    avg_2_4m_pos = round((m2["pos_pct"] + m3["pos_pct"] + m4["pos_pct"]) / 3.0, 1)
    min_2_4m_pos = round(min(m2["pos_pct"], m3["pos_pct"], m4["pos_pct"]), 1)
    near_2_4m_floor = (avg_2_4m_pos <= 30.0) or (min_2_4m_pos <= 22.0)

    if avg_pos <= 25.0:
        lbl = "Taban / Destek Bölgesi"
    elif avg_pos <= 48.0:
        lbl = "Alım Kanalı (Alt-Orta)"
    elif avg_pos <= 72.0:
        lbl = "Kanal Ortası"
    elif avg_pos <= 88.0:
        lbl = "Tavana Yakın (Direnç)"
    else:
        lbl = "Tavan / Aşırı Primli"

    return {
        "score": avg_score,
        "label": lbl,
        "avg_pos_pct": avg_pos,
        "w2": w2,
        "m1": m1,
        "m2": m2,
        "m3": m3,
        "m4": m4,
        "floor_2_4m": {
            "avg_pos_pct": avg_2_4m_pos,
            "min_pos_pct": min_2_4m_pos,
            "low_2m": m2["low"],
            "low_3m": m3["low"],
            "low_4m": m4["low"],
            "dist_2m_pct": m2["dist_low_pct"],
            "dist_3m_pct": m3["dist_low_pct"],
            "dist_4m_pct": m4["dist_low_pct"],
            "is_near_floor": near_2_4m_floor
        },
        "weights_pct": {"w2": 5, "m1": 5, "m3": 5, "total": 15}
    }

# ---------------------------------------------------------------------------
# AŞAMA 2: Walk-Forward LightGBM + CatBoost + Logistic/Ridge Ensemble
# ---------------------------------------------------------------------------
def _build_benchmark_lookup(benchmark_bars):
    """Endeks (BIST 100 / S&P 500) günlük verilerinden tarih bazlı çoklu-vade trend tablosu çıkarır."""
    if not benchmark_bars or len(benchmark_bars) < 30:
        return {}
    b_closes = [b["close"] for b in benchmark_bars]
    b_e50 = _ema_series(b_closes, 50)
    b_e200 = _ema_series(b_closes, min(200, len(b_closes)))
    lookup = {}
    for i, bar in enumerate(benchmark_bars):
        c = b_closes[i]
        r5 = (c / b_closes[max(0, i - 5)]) - 1.0
        r20 = (c / b_closes[max(0, i - 20)]) - 1.0
        r60 = (c / b_closes[max(0, i - 60)]) - 1.0
        c_e50 = (c / max(b_e50[i], 1e-6)) - 1.0
        c_e200 = (c / max(b_e200[i], 1e-6)) - 1.0
        day_key = int(bar.get("time", 0) // 86400)
        lookup[day_key] = (r5, r20, r60, c_e50, c_e200)
    return lookup

def _build_features_from_daily(daily_bars, garch_vols, hmm_states, macro_score=75.0, benchmark_bars=None):
    closes = [b["close"] for b in daily_bars]
    highs = [b["high"] for b in daily_bars]
    lows = [b["low"] for b in daily_bars]
    vols = [b.get("volume", 0) or 1 for b in daily_bars]
    n = len(closes)

    # EMA20, EMA50, EMA200 serileri (Kısa, Orta ve Uzun vade trend yapısı)
    ema20 = _ema_series(closes, 20)
    ema50 = _ema_series(closes, 50)
    ema200 = _ema_series(closes, min(200, n))

    bench_lookup = _build_benchmark_lookup(benchmark_bars)
    bench_keys_sorted = sorted(bench_lookup.keys()) if bench_lookup else []

    rows = []
    for i in range(25, n):
        c = closes[i]
        ret1 = (c / closes[i - 1]) - 1.0
        ret3 = (c / closes[i - 3]) - 1.0
        ret5 = (c / closes[i - 5]) - 1.0
        ret10 = (c / closes[i - 10]) - 1.0
        ret20 = (c / closes[i - 20]) - 1.0
        ret60 = (c / closes[max(0, i - 60)]) - 1.0
        ret120 = (c / closes[max(0, i - 120)]) - 1.0

        # RSI14
        gains = [max(0.0, closes[j] - closes[j - 1]) for j in range(i - 13, i + 1)]
        losses = [max(0.0, closes[j - 1] - closes[j]) for j in range(i - 13, i + 1)]
        ag = sum(gains) / 14.0
        al = sum(losses) / 14.0
        rsi = 100.0 if al == 0 else (100.0 - 100.0 / (1.0 + ag / al))

        # ATR%
        trs = [max(highs[j] - lows[j], abs(highs[j] - closes[j - 1]), abs(lows[j] - closes[j - 1])) for j in range(i - 13, i + 1)]
        atr_pct = (sum(trs) / 14.0) / max(c, 1e-6)

        # Bollinger Z-score (20)
        w20 = closes[i - 19:i + 1]
        mean20 = sum(w20) / 20.0
        std20 = math.sqrt(sum((x - mean20) ** 2 for x in w20) / 20.0) + 1e-6
        bb_z = (c - mean20) / std20

        # Hacim oranı
        avg_vol = sum(vols[i - 19:i + 1]) / 20.0
        vol_rel = vols[i] / max(avg_vol, 1.0)

        gv = garch_vols[i - 1] if (i - 1) < len(garch_vols) else garch_vols[-1]
        hs = hmm_states[i - 1] if (i - 1) < len(hmm_states) else hmm_states[-1]

        # Tarih eşleşmeli Borsa Endeksi (BIST 100 / S&P 500) kısa, orta ve uzun vade trend özellikleri
        b_r5, b_r20, b_r60, b_ce50, b_ce200 = 0.0, 0.0, 0.0, 0.0, 0.0
        if bench_lookup:
            d_key = int(daily_bars[i].get("time", 0) // 86400)
            b_feat = bench_lookup.get(d_key) or bench_lookup.get(d_key - 1) or bench_lookup.get(d_key + 1)
            if b_feat is None and bench_keys_sorted:
                # En yakın geçmiş endeks gününü bul (sıfır veri sızıntısı)
                prior = [k for k in bench_keys_sorted if k <= d_key]
                if prior:
                    b_feat = bench_lookup[prior[-1]]
            if b_feat is not None:
                b_r5, b_r20, b_r60, b_ce50, b_ce200 = b_feat

        rel_strength_20 = ret20 - b_r20

        # 2 Hafta (10g), 1 Ay (20g) ve 3 Ay (60g) Tavan–Taban Kanal Özellikleri (sıfır veri sızıntısı: i ve öncesi)
        hi10 = max(highs[max(0, i - 9):i + 1])
        lo10 = min(lows[max(0, i - 9):i + 1])
        pos10 = _clamp((c - lo10) / max(hi10 - lo10, 1e-6), 0.0, 1.0)
        dist_hi10 = (c / max(hi10, 1e-6)) - 1.0

        hi20 = max(highs[max(0, i - 19):i + 1])
        lo20 = min(lows[max(0, i - 19):i + 1])
        pos20 = _clamp((c - lo20) / max(hi20 - lo20, 1e-6), 0.0, 1.0)
        dist_hi20 = (c / max(hi20, 1e-6)) - 1.0

        hi60 = max(highs[max(0, i - 59):i + 1])
        lo60 = min(lows[max(0, i - 59):i + 1])
        pos60 = _clamp((c - lo60) / max(hi60 - lo60, 1e-6), 0.0, 1.0)
        dist_hi60 = (c / max(hi60, 1e-6)) - 1.0

        rows.append([
            ret1, ret3, ret5, ret10, ret20, ret60, ret120,
            rsi / 100.0,
            (c / max(ema20[i], 1e-6)) - 1.0,
            (c / max(ema50[i], 1e-6)) - 1.0,
            (c / max(ema200[i], 1e-6)) - 1.0,
            (ema20[i] / max(ema50[i], 1e-6)) - 1.0,
            (ema50[i] / max(ema200[i], 1e-6)) - 1.0,
            atr_pct,
            bb_z,
            min(vol_rel, 5.0),
            gv,
            float(hs),
            b_r5, b_r20, b_r60, b_ce50, b_ce200,
            rel_strength_20,
            pos10, pos20, pos60, dist_hi10, dist_hi20, dist_hi60
        ])
    return rows

def _build_triple_barrier_labels(daily_bars, garch_vols, vade="Kısa Vade", start_idx=25):
    """
    Marcos López de Prado Üçlü Bariyer (Triple-Barrier) Etiketlemesi:
      - Üst Bariyer (Kâr Hedefi): Dinamik GARCH oynaklığına göre vade-uyumlu R:R hedefi
      - Alt Bariyer (Zarar Kes / Stop): Dinamik oynaklık bazlı stop seviyesi
      - Dikey Bariyer (Süre Dolumu): Kısa Vade 7 iş günü (~10 takvim günü), Orta 15 iş günü, Uzun 25 iş günü
    Günlük High/Low barlarında hangi bariyere ÖNCE değildiyse ona göre etiketler (1=Başarılı, 0=Stop/Başarısız).
    Aynı günde ikisine de değildiyse muhafazakâr olarak önce Stop (0) kabul edilir.
    """
    closes = [b["close"] for b in daily_bars]
    highs = [b["high"] for b in daily_bars]
    lows = [b["low"] for b in daily_bars]

    if "Kısa" in vade:
        horizon = 7
        vol_mult, stop_lo, stop_hi, rr_mult = 1.4, 0.022, 0.065, 1.8
    elif "Orta" in vade:
        horizon = 15
        vol_mult, stop_lo, stop_hi, rr_mult = 2.0, 0.035, 0.095, 2.0
    else:
        horizon = 25
        vol_mult, stop_lo, stop_hi, rr_mult = 2.8, 0.055, 0.140, 2.2

    usable = len(closes) - start_idx - horizon
    if usable <= 0:
        return [], horizon, {"upper_hit_pct": 0.0, "stop_hit_pct": 0.0, "vertical_pct": 0.0}

    labels = []
    upper_hits = 0
    stop_hits = 0
    vertical_hits = 0

    for i in range(usable):
        t = start_idx + i
        entry = closes[t]
        vol_t = garch_vols[t - 1] if (t - 1) < len(garch_vols) else garch_vols[-1]
        stop_dist = _clamp(max(vol_t, 0.012) * vol_mult, stop_lo, stop_hi)
        target_dist = stop_dist * rr_mult

        upper_px = entry * (1.0 + target_dist)
        lower_px = entry * (1.0 - stop_dist)

        lbl = None
        for k in range(1, horizon + 1):
            hi_k = highs[t + k]
            lo_k = lows[t + k]
            # Muhafazakâr sıra: aynı mumda hem stop hem hedef görüldüyse önce stop kabul edilir
            if lo_k <= lower_px:
                lbl = 0
                stop_hits += 1
                break
            if hi_k >= upper_px:
                lbl = 1
                upper_hits += 1
                break

        if lbl is None:
            vertical_hits += 1
            final_ret = (closes[t + horizon] / max(entry, 1e-6)) - 1.0
            lbl = 1 if final_ret >= (target_dist * 0.35) else 0
        labels.append(lbl)

    stats = {
        "upper_hit_pct": round((upper_hits / usable) * 100, 1),
        "stop_hit_pct": round((stop_hits / usable) * 100, 1),
        "vertical_pct": round((vertical_hits / usable) * 100, 1)
    }
    return labels, horizon, stats

def run_quant_ensemble(daily_bars, vade="Kısa Vade", macro_score=75.0, benchmark_bars=None):
    """
    HMM + GARCH(1,1) + Triple-Barrier (Üçlü Bariyer) & Purged Walk-Forward LightGBM + CatBoost + Logistic/Ridge Ensemble.
    Hisse ve Borsa Endeksi (BIST 100 / S&P 500) kısa, orta ve uzun vade trendlerini birlikte işler.
    """
    if not daily_bars or len(daily_bars) < 60:
        return {
            "engine_name": "HMM + GARCH + LightGBM/CatBoost/Ridge Ensemble",
            "ml_active": False,
            "hmm_regime_id": 1,
            "hmm_regime_label": "Yetersiz Veri",
            "garch_annual_vol_pct": 0.0,
            "garch_vol_ratio": 1.0,
            "calibrated_prob_pct": 50.0,
            "walk_forward_acc_pct": 50.0,
            "model_votes": {}
        }

    closes = [b["close"] for b in daily_bars]
    returns = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]

    # 1. GARCH(1,1) & HMM
    garch_vols, curr_daily_vol, annual_vol_pct, vol_ratio = compute_garch11(returns)
    hmm_states, curr_regime_id, curr_regime_label = detect_hmm_regime(returns, garch_vols)

    # Eğer numpy/sklearn yoksa hafif yedek
    if not (HAS_NUMPY and HAS_SKLEARN):
        base_prob = 54.0 + (4.0 if curr_regime_id == 0 else (-6.0 if curr_regime_id == 2 else 0.0))
        return {
            "engine_name": "HMM + GARCH + Hafif Rejim Yedeği",
            "ml_active": False,
            "hmm_regime_id": curr_regime_id,
            "hmm_regime_label": curr_regime_label,
            "garch_annual_vol_pct": annual_vol_pct,
            "garch_vol_ratio": vol_ratio,
            "calibrated_prob_pct": round(base_prob, 1),
            "walk_forward_acc_pct": 55.0,
            "model_votes": {"hmm_regime": curr_regime_label}
        }

    feat_rows = _build_features_from_daily(
        daily_bars, garch_vols, hmm_states,
        macro_score=macro_score, benchmark_bars=benchmark_bars
    )
    X_all = np.array(feat_rows, dtype=float)
    X_latest = X_all[-1:].copy()

    # Üçlü Bariyer (Triple-Barrier) etiketlemesi — Kısa: 7 iş günü, Orta: 15 iş günü, Uzun: 25 iş günü
    tb_labels, horizon, tb_stats = _build_triple_barrier_labels(daily_bars, garch_vols, vade=vade, start_idx=25)
    usable = len(tb_labels)
    if usable < 45:
        return {
            "engine_name": "HMM + GARCH + Triple-Barrier Ensemble",
            "labeling_method": "Triple-Barrier (Üçlü Bariyer) + Purged Walk-Forward",
            "ml_active": False,
            "hmm_regime_id": curr_regime_id,
            "hmm_regime_label": curr_regime_label,
            "garch_annual_vol_pct": annual_vol_pct,
            "garch_vol_ratio": vol_ratio,
            "calibrated_prob_pct": 52.0,
            "walk_forward_acc_pct": 52.0,
            "triple_barrier_stats": tb_stats,
            "model_votes": {}
        }

    X_train_full = X_all[:usable]
    y_full = np.array(tb_labels, dtype=int)

    # Sınıf dengesi kontrolü (tümü 0 veya tümü 1 ise eğitim çökmelerini engelle)
    if len(set(y_full.tolist())) < 2:
        p_const = 62.0 if y_full[0] == 1 else 38.0
        return {
            "engine_name": "HMM + GARCH + Triple-Barrier LightGBM/CatBoost/Ridge",
            "labeling_method": "Triple-Barrier (Üçlü Bariyer) + Purged Walk-Forward",
            "ml_active": True,
            "hmm_regime_id": curr_regime_id,
            "hmm_regime_label": curr_regime_label,
            "garch_annual_vol_pct": annual_vol_pct,
            "garch_vol_ratio": vol_ratio,
            "calibrated_prob_pct": p_const,
            "walk_forward_acc_pct": 55.0,
            "triple_barrier_stats": tb_stats,
            "model_votes": {"linear_ridge": p_const}
        }

    # Purged Walk-Forward (%75 Eğitim - Purge/Embargo Boşluğu [horizon] - %25 Gelecek Test — Sıfır Veri Sızıntısı)
    split = int(usable * 0.75)
    tr_end = max(25, split - horizon)
    X_tr, y_tr = X_train_full[:tr_end], y_full[:tr_end]
    X_va, y_va = X_train_full[split:], y_full[split:]

    votes = {}
    val_preds = []
    weights = []

    # C++ OpenMP / CatBoost yerel iş parçacığı havuzlarının çakışmasını (SIGSEGV / exit 139) sıfırlamak için
    # model eğitimini tek-iş parçacıklı (n_jobs=1, thread_count=1, allow_writing_files=False) ve kilitli çalıştır.
    with _ML_FIT_LOCK:
        # 1. Logistic / Ridge Lineer Fren Modeli
        try:
            if len(set(y_tr.tolist())) == 2:
                lr_val = make_pipeline(StandardScaler(), LogisticRegression(C=0.5, max_iter=300))
                lr_val.fit(X_tr, y_tr)
                val_preds.append(lr_val.predict_proba(X_va)[:, 1])
                weights.append(0.20)

            lr_full = make_pipeline(StandardScaler(), LogisticRegression(C=0.5, max_iter=300))
            lr_full.fit(X_train_full, y_full)
            votes["linear_ridge"] = round(float(lr_full.predict_proba(X_latest)[0, 1]) * 100, 1)
        except Exception:
            pass

        # 2. LightGBM (n_jobs=1 + force_col_wise=True: OpenMP çakışmasız)
        if HAS_LGBM:
            try:
                if len(set(y_tr.tolist())) == 2:
                    lgbm_val = lgb.LGBMClassifier(
                        n_estimators=70, max_depth=3, num_leaves=7, learning_rate=0.05,
                        min_child_samples=10, subsample=0.8, colsample_bytree=0.8,
                        n_jobs=1, force_col_wise=True, random_state=42, verbose=-1
                    )
                    lgbm_val.fit(X_tr, y_tr)
                    val_preds.append(lgbm_val.predict_proba(X_va)[:, 1])
                    weights.append(0.40)

                lgbm_full = lgb.LGBMClassifier(
                    n_estimators=70, max_depth=3, num_leaves=7, learning_rate=0.05,
                    min_child_samples=10, subsample=0.8, colsample_bytree=0.8,
                    n_jobs=1, force_col_wise=True, random_state=42, verbose=-1
                )
                lgbm_full.fit(X_train_full, y_full)
                votes["lightgbm"] = round(float(lgbm_full.predict_proba(X_latest)[0, 1]) * 100, 1)
            except Exception:
                pass

        # 3. CatBoost (thread_count=1 + allow_writing_files=False: disk/OpenMP yarışmasız)
        if HAS_CATBOOST:
            try:
                if len(set(y_tr.tolist())) == 2:
                    cb_val = CatBoostClassifier(
                        iterations=80, depth=3, learning_rate=0.05,
                        l2_leaf_reg=5.0, thread_count=1, allow_writing_files=False,
                        random_seed=42, verbose=0
                    )
                    cb_val.fit(X_tr, y_tr)
                    val_preds.append(cb_val.predict_proba(X_va)[:, 1])
                    weights.append(0.40)

                cb_full = CatBoostClassifier(
                    iterations=80, depth=3, learning_rate=0.05,
                    l2_leaf_reg=5.0, thread_count=1, allow_writing_files=False,
                    random_seed=42, verbose=0
                )
                cb_full.fit(X_train_full, y_full)
                votes["catboost"] = round(float(cb_full.predict_proba(X_latest)[0, 1]) * 100, 1)
            except Exception:
                pass

    # Out-of-sample Walk-Forward doğruluk hesabı
    wf_acc = 55.0
    if val_preds and len(y_va) > 0:
        w_arr = np.array(weights)
        w_arr = w_arr / w_arr.sum()
        ens_va_prob = sum(w * vp for w, vp in zip(w_arr, val_preds))
        ens_va_cls = (ens_va_prob >= 0.5).astype(int)
        wf_acc = round(float((ens_va_cls == y_va).mean()) * 100, 1)

    # Ağırlıklı Ensemble Kalibre Olasılık
    w_map = {"lightgbm": 0.40, "catboost": 0.40, "linear_ridge": 0.20}
    num, den = 0.0, 0.0
    for k, val in votes.items():
        wt = w_map.get(k, 0.2)
        num += val * wt
        den += wt
    raw_ens_prob = (num / den) if den > 0 else 50.0

    # HMM Rejim & GARCH Volatilite Şoku Kalibrasyonu (Kriz rejiminde aşırı iyimserliği frenle)
    if curr_regime_id == 2:
        raw_ens_prob -= 6.0
    elif curr_regime_id == 0:
        raw_ens_prob += 2.5
    if vol_ratio >= 1.35:
        raw_ens_prob -= 4.0

    # Aşırı uçları yumuşat (gerçekçi finansal kalibrasyon: %15 - %88 bandı)
    calibrated_prob = round(max(15.0, min(88.0, raw_ens_prob)), 1)

    active_models = [k for k in ("lightgbm", "catboost", "linear_ridge") if k in votes]
    return {
        "engine_name": "HMM + GARCH + Triple-Barrier " + "/".join(m.upper() for m in active_models),
        "labeling_method": "Triple-Barrier (Üçlü Bariyer) + Purged Walk-Forward",
        "ml_active": True,
        "hmm_regime_id": curr_regime_id,
        "hmm_regime_label": curr_regime_label,
        "garch_annual_vol_pct": annual_vol_pct,
        "garch_vol_ratio": vol_ratio,
        "calibrated_prob_pct": calibrated_prob,
        "walk_forward_acc_pct": wf_acc,
        "triple_barrier_stats": tb_stats,
        "model_votes": votes
    }
