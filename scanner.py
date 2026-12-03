import os
import statistics
import time
import requests

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("CHAT_ID")
OTHER_CHAT_ID = os.environ.get("OTHER_CHAT_ID")

TIMEFRAME = "15m"
MIN_QUOTE_VOLUME_24H = 1_000_000
TICKER_24H_URL = "https://data-api.binance.vision/api/v3/ticker/24hr"
KLINES_URL = "https://data-api.binance.vision/api/v3/klines"


def get_targets():
    targets = []
    if CHAT_ID and CHAT_ID.strip():
        targets.append(("Siz", CHAT_ID.strip()))
    if OTHER_CHAT_ID and OTHER_CHAT_ID.strip():
        targets.append(("Boshqa foydalanuvchi", OTHER_CHAT_ID.strip()))
    return targets


def send_telegram(message):
    if not TELEGRAM_TOKEN:
        print("TELEGRAM_TOKEN topilmadi!")
        return

    targets = get_targets()
    if not targets:
        print("CHAT_ID yoki OTHER_CHAT_ID topilmadi!")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for label, target_id in targets:
        payload = {"chat_id": target_id, "text": message, "parse_mode": "HTML"}
        try:
            resp = requests.post(url, json=payload, timeout=10)
            print(f"{label} ({target_id}) javobi:", resp.status_code, resp.text)
        except Exception as e:
            print(f"{label} ({target_id}) yuborishda xatolik:", e)
        time.sleep(0.3)


def get_all_usdt_symbols():
    resp = requests.get(TICKER_24H_URL, timeout=15)
    resp.raise_for_status()
    tickers = resp.json()

    excluded_suffixes = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
    symbols = []
    for t in tickers:
        sym = t.get("symbol", "")
        if not sym.endswith("USDT"):
            continue
        if sym.endswith(excluded_suffixes):
            continue
        try:
            quote_vol = float(t.get("quoteVolume", 0))
        except (TypeError, ValueError):
            quote_vol = 0.0
        if quote_vol >= MIN_QUOTE_VOLUME_24H:
            symbols.append((sym, quote_vol))

    symbols.sort(key=lambda x: x[1], reverse=True)
    return [s[0] for s in symbols]


def get_candles(symbol, interval="15m", limit=60):
    params = {"symbol": symbol, "interval": interval, "limit": limit}
    resp = requests.get(KLINES_URL, params=params, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    candles = []
    for c in data[:-1]:
        candles.append({
            "open": float(c[1]),
            "high": float(c[2]),
            "low": float(c[3]),
            "close": float(c[4]),
            "volume": float(c[5]),
        })
    return candles


def fmt_price(val):
    return f"{val:.6f}".rstrip("0").rstrip(".")


def check_bollinger_squeeze_and_wyckoff(candles):
    """
    1) Wyckoff Accumulation (yonlama tor diapazon)
    2) Bollinger Bands Squeeze (volatillik siqilishi)
    """
    if len(candles) < 30:
        return False, False, 0.0

    closes = [c["close"] for c in candles[-25:-4]]
    if len(closes) < 20:
        return False, False, 0.0

    sma = sum(closes[-20:]) / 20.0
    std = statistics.pstdev(closes[-20:])
    bb_width = (4 * std / sma) if sma > 0 else 0.0

    # BB width 3.2% dan kichik bo'lsa -> kuchli siqilish (Squeeze)
    is_bb_squeeze = bb_width <= 0.032

    acc_window = candles[-26:-6]
    acc_high = max(c["high"] for c in acc_window)
    acc_low = min(c["low"] for c in acc_window)
    acc_range_pct = ((acc_high - acc_low) / acc_low) if acc_low > 0 else 1.0

    # Uzoq vaqt tor diapazonda to'planish (Wyckoff Accumulation zonasi)
    is_wyckoff_acc = acc_range_pct <= 0.045

    return is_wyckoff_acc, is_bb_squeeze, bb_width


def analyze_trend_reversal_and_smc(candles):
    """
    Strategiyalar:
    - Downtrend (LL + LH) -> Uptrend Reversal
    - Wyckoff Accumulation + Bollinger Bands Squeeze
    - Liquidity Sweep + Bullish MSS + Bullish FVG + Higher Low (HL) + Volume
    - Shuningdek klassik Bearish SMC (SHORT)
    """
    if len(candles) < 35:
        return None

    is_wyckoff, is_bb_squeeze, _ = check_bollinger_squeeze_and_wyckoff(candles)

    # Hajm tahlili (Volume Analysis)
    avg_vol = sum(c["volume"] for c in candles[-20:-4]) / 16.0
    recent_max_vol = max(c["volume"] for c in candles[-4:])
    volume_confirmed = avg_vol > 0 and recent_max_vol >= avg_vol * 1.35

    # --- 1. TREND REVERSAL (Pasayish tugab, katta o'sish boshlanishi) ---
    # Oldingi pasayish strukturasi: LL va LH tekshiruvi
    early_low = min(c["low"] for c in candles[-30:-18])
    mid_high = max(c["high"] for c in candles[-22:-12])
    prior_ll = min(c["low"] for c in candles[-18:-6])
    last_lh = max(c["high"] for c in candles[-14:-4])

    had_downtrend = (prior_ll <= early_low * 1.003) and (last_lh < mid_high)

    recent = candles[-5:]
    c0, c1, c2, c3, c4 = recent[0], recent[1], recent[2], recent[3], recent[4]

    # 1) Liquidity Sweep (oldingi pastlik ostidagi likvidlik olinishi)
    swept_low = min(c0["low"], c1["low"], c2["low"]) < prior_ll

    # 2) Bullish MSS (oxirgi muhim Lower High yuqoriga buzilishi)
    bullish_mss = max(c2["close"], c3["close"], c4["close"]) > last_lh

    # 3) Bullish FVG (3 ta sham orasida narx nomutanosibligi)
    fvg_1 = c2["low"] > c0["high"]
    fvg_2 = c3["low"] > c1["high"]
    fvg_3 = c4["low"] > c2["high"]
    bullish_fvg = fvg_1 or fvg_2 or fvg_3

    if fvg_3:
        fvg_zone = f"{fmt_price(c2['high'])} - {fmt_price(c4['low'])}"
    elif fvg_2:
        fvg_zone = f"{fmt_price(c1['high'])} - {fmt_price(c3['low'])}"
    elif fvg_1:
        fvg_zone = f"{fmt_price(c0['high'])} - {fmt_price(c2['low'])}"
    else:
        fvg_zone = "Shakllanmoqda"

    # 4) Higher Low (HL) — qaytish oldingi minimumdan yuqorida to'xtashi
    sweep_low_val = min(c0["low"], c1["low"], c2["low"])
    higher_low_ok = c4["low"] > sweep_low_val and c4["close"] >= c3["low"]

    if had_downtrend and swept_low and bullish_mss and (bullish_fvg or higher_low_ok):
        tags = ["Trend Reversal (LL→LH→HL)", "Liquidity Sweep", "Bullish MSS"]
        if bullish_fvg:
            tags.append("Bullish FVG")
        if higher_low_ok:
            tags.append("Higher Low (HL)")
        if is_wyckoff:
            tags.append("Wyckoff Accumulation")
        if is_bb_squeeze:
            tags.append("BB Squeeze")
        if volume_confirmed:
            tags.append("High Volume")

        return {
            "side": "LONG",
            "direction": "🚀 TREND REVERSAL — BULLISH O‘SISH BOSHLANISHI",
            "price": c4["close"],
            "liquidity": fmt_price(prior_ll),
            "mss_level": fmt_price(last_lh),
            "fvg": fvg_zone,
            "volume_confirmed": volume_confirmed,
            "wyckoff": is_wyckoff,
            "bb_squeeze": is_bb_squeeze,
            "higher_low": higher_low_ok,
            "tags": " + ".join(tags),
        }

    # --- 2. KLASSIK BULLISH SMC (Tezkor impuls) ---
    lookback = candles[-24:-4]
    range_high = max(c["high"] for c in lookback)
    range_low = min(c["low"] for c in lookback)
    if range_high - range_low == 0:
        return None

    r0, r1, r2, r3 = candles[-4], candles[-3], candles[-2], candles[-1]
    quick_swept_low = min(r0["low"], r1["low"]) < range_low
    swing_high = max(c["high"] for c in candles[-10:-3])
    quick_bull_mss = r2["close"] > swing_high or r3["close"] > swing_high
    quick_bull_fvg = r3["low"] > r1["high"]

    if quick_swept_low and quick_bull_mss and quick_bull_fvg:
        tags = ["Liquidity Sweep", "Bullish MSS", "Bullish FVG"]
        if is_wyckoff:
            tags.append("Wyckoff Accumulation")
        if is_bb_squeeze:
            tags.append("BB Squeeze")
        if volume_confirmed:
            tags.append("High Volume")

        return {
            "side": "LONG",
            "direction": "🟢 LONG (Bullish SMC + Impuls)",
            "price": r3["close"],
            "liquidity": fmt_price(range_low),
            "mss_level": fmt_price(swing_high),
            "fvg": f"{fmt_price(r1['high'])} - {fmt_price(r3['low'])}",
            "volume_confirmed": volume_confirmed,
            "wyckoff": is_wyckoff,
            "bb_squeeze": is_bb_squeeze,
            "higher_low": r3["low"] > min(r0["low"], r1["low"]),
            "tags": " + ".join(tags),
        }

    # --- 3. KLASSIK BEARISH SMC (SHORT) ---
    swept_high = max(r0["high"], r1["high"]) > range_high
    swing_low = min(c["low"] for c in candles[-10:-3])
    bearish_mss = r2["close"] < swing_low or r3["close"] < swing_low
    bearish_fvg = r3["high"] < r1["low"]

    if swept_high and bearish_mss and bearish_fvg:
        tags = ["Liquidity Sweep", "Bearish MSS", "Bearish FVG"]
        if is_bb_squeeze:
            tags.append("BB Squeeze")
        if volume_confirmed:
            tags.append("High Volume")

        return {
            "side": "SHORT",
            "direction": "🔴 SHORT (Bearish SMC)",
            "price": r3["close"],
            "liquidity": fmt_price(range_high),
            "mss_level": fmt_price(swing_low),
            "fvg": f"{fmt_price(r3['high'])} - {fmt_price(r1['low'])}",
            "volume_confirmed": volume_confirmed,
            "wyckoff": False,
            "bb_squeeze": is_bb_squeeze,
            "higher_low": False,
            "tags": " + ".join(tags),
        }

    return None


def analyze_srt_and_probabilities(candles, signal=None):
    if len(candles) < 25:
        return None

    last = candles[-1]
    prev = candles[-2]
    price = last["close"]

    window = candles[-25:-1]
    support = min(c["low"] for c in window)
    resistance = max(c["high"] for c in window)
    span = resistance - support
    if span <= 0:
        return None

    pos_ratio = max(0.0, min(1.0, (price - support) / span))
    last_green = last["close"] >= last["open"]
    prev_green = prev["close"] >= prev["open"]

    up_score = 50.0
    srt_note = "Neytral zona"

    if pos_ratio <= 0.25:
        up_score += 12.0
        srt_note = "Support yaqinida (reaksiya zonasi)"
        if last_green:
            up_score += 5.0
            srt_note = "Supportdan yuqoriga qaytish (Bullish SRT)"
    elif pos_ratio >= 0.75:
        up_score -= 12.0
        srt_note = "Resistance yaqinida (qarshilik zonasi)"
        if not last_green:
            up_score -= 5.0
            srt_note = "Resistancedan pastga qaytish (Bearish SRT)"
    else:
        if last_green and prev_green:
            up_score += 3.0
            srt_note = "O'rta zonada yuqori impuls"
        elif not last_green and not prev_green:
            up_score -= 3.0
            srt_note = "O'rta zonada pastki impuls"

    if signal:
        if signal["side"] == "LONG":
            up_score += 10.0
            if signal.get("wyckoff"):
                up_score += 4.0
            if signal.get("bb_squeeze"):
                up_score += 4.0
            if signal.get("higher_low"):
                up_score += 4.0
            if signal.get("volume_confirmed"):
                up_score += 5.0
        elif signal["side"] == "SHORT":
            up_score -= 10.0
            if signal.get("bb_squeeze"):
                up_score -= 4.0
            if signal.get("volume_confirmed"):
                up_score -= 5.0

    up_pct = int(round(max(12.0, min(88.0, up_score))))
    down_pct = 100 - up_pct

    return {
        "support": fmt_price(support),
        "resistance": fmt_price(resistance),
        "srt_note": srt_note,
        "up_pct": up_pct,
        "down_pct": down_pct,
    }


def main():
    symbols = get_all_usdt_symbols()
    print(f"Jami tekshiriladigan USDT juftliklar soni: {len(symbols)}")

    found = []
    for idx, symbol in enumerate(symbols, start=1):
        try:
            candles = get_candles(symbol, TIMEFRAME)
            signal = analyze_trend_reversal_and_smc(candles)
            if not signal:
                continue

            srt = analyze_srt_and_probabilities(candles, signal)
            if not srt:
                continue

            msg = (
                f"<b>{signal['direction']}</b>\n"
                f"🪙 Juftlik: <b>{symbol}</b> ({TIMEFRAME})\n"
                f"💰 Joriy narx: <code>{fmt_price(signal['price'])}</code>\n"
                f"🧩 Strategiya: <i>{signal['tags']}</i>\n"
                f"💧 Yechilgan likvidlik: <code>{signal['liquidity']}</code>\n"
                f"⚡ Buzilgan struktura (MSS): <code>{signal['mss_level']}</code>\n"
                f"📊 FVG zonasi: <code>{signal['fvg']}</code>\n"
                f"🧱 SRT: <b>{srt['srt_note']}</b>\n"
                f"📉 Support: <code>{srt['support']}</code> | 📈 Resistance: <code>{srt['resistance']}</code>\n"
                f"🎯 Ehtimol: 🟢 O'sish <b>{srt['up_pct']}%</b> | 🔴 Tushish <b>{srt['down_pct']}%</b>"
            )
            send_telegram(msg)
            found.append(symbol)
        except Exception as e:
            print(f"{symbol} xatolik: {e}")

        if idx % 20 == 0:
            time.sleep(0.5)

    print(f"Tekshiruv tugadi. Jami {len(symbols)} ta juftlikdan topilgan signallar: {found}")


if __name__ == "__main__":
    main()
