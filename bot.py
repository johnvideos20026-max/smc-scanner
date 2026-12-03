import json
import math
import os
import statistics
import time
from pathlib import Path
import requests

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TARGET_CHAT_ID = (os.environ.get("CHAT_ID") or "-1004406662595").strip()

TIMEFRAME = "15m"
MIN_QUOTE_VOLUME_24H = 1_000_000
TICKER_24H_URL = "https://data-api.binance.vision/api/v3/ticker/24hr"
KLINES_URLS = [
    "https://data-api.binance.vision/api/v3/klines",
    "https://api.binance.com/api/v3/klines",
]
STATE_FILE = Path("state.json")


def send_telegram(message, reply_to_message_id=None, parse_mode="HTML"):
    if not TELEGRAM_TOKEN:
        print("TELEGRAM_TOKEN topilmadi!")
        return

    if not TARGET_CHAT_ID:
        print("TARGET_CHAT_ID topilmadi!")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TARGET_CHAT_ID,
        "text": message,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_to_message_id is not None:
        payload["reply_to_message_id"] = reply_to_message_id

    try:
        resp = requests.post(url, json=payload, timeout=15)
        if not resp.ok and parse_mode:
            payload.pop("parse_mode", None)
            resp = requests.post(url, json=payload, timeout=15)
        print(f"Guruh ({TARGET_CHAT_ID}) javobi:", resp.status_code, resp.text)
    except Exception as e:
        print(f"Guruh ({TARGET_CHAT_ID}) yuborishda xatolik:", e)
    time.sleep(0.3)


def fmt_price(val):
    return f"{val:.6f}".rstrip("0").rstrip(".")


def load_offset():
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            return data.get("offset")
        except Exception:
            return None
    return None


def save_offset(offset):
    STATE_FILE.write_text(json.dumps({"offset": offset}), encoding="utf-8")


def normalize_symbol(raw_text: str):
    cleaned = raw_text.strip().upper().replace("/", "").replace("-", "").replace("$", "")
    if not cleaned.isalnum() or len(cleaned) > 15:
        return None
    if cleaned.endswith("USDT"):
        return cleaned
    if len(cleaned) >= 2:
        return f"{cleaned}USDT"
    return None


def extract_token_query(text: str):
    stripped = text.strip()
    if not stripped or stripped.startswith("/"):
        return None
    first_word = stripped.split()[0]
    if len(first_word) > 16:
        return None
    cleaned = first_word.replace("/", "").replace("-", "").replace("$", "")
    if cleaned.isalnum() and any(ch.isalpha() for ch in cleaned):
        return first_word
    return None


def fetch_klines_for_query(symbol: str, interval: str = "15m", limit: int = 120):
    last_error = None
    for base_url in KLINES_URLS:
        try:
            resp = requests.get(
                base_url,
                params={"symbol": symbol, "interval": interval, "limit": limit},
                timeout=15,
            )
            resp.raise_for_status()
            raw = resp.json()
            candles = []
            for row in raw:
                candles.append({
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                })
            if candles:
                return candles
        except Exception as exc:
            last_error = exc
            continue
    raise RuntimeError(f"Binance API ulanish xatosi: {last_error}")


def _sma(values, period):
    window = values[-period:]
    return sum(window) / len(window)


def _stddev(values, period):
    window = values[-period:]
    mean = sum(window) / len(window)
    variance = sum((x - mean) ** 2 for x in window) / len(window)
    return math.sqrt(variance)


def analyze_token_on_demand(raw_symbol: str) -> str:
    symbol = normalize_symbol(raw_symbol)
    if not symbol:
        return "Token nomi noto'g'ri kiritildi. Masalan: <code>BTC</code> yoki <code>SOL</code> deb yozing."

    try:
        candles = fetch_klines_for_query(symbol, interval="15m", limit=120)
    except requests.HTTPError:
        return f"<code>{symbol}</code> bo'yicha Binance ma'lumoti topilmadi."
    except Exception as exc:
        return f"<code>{symbol}</code> ma'lumotini olishda xatolik: <code>{exc}</code>"

    if len(candles) < 40:
        return f"<code>{symbol}</code> uchun yetarli sham ma'lumoti yo'q."

    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    volumes = [c["volume"] for c in candles]

    last_close = closes[-1]
    prev_close = closes[-2]
    change_pct = ((last_close - prev_close) / prev_close) * 100 if prev_close else 0.0

    recent_high = max(highs[-20:-1])
    recent_low = min(lows[-20:-1])
    if last_close > recent_high:
        smc_bias = "Bullish BOS (Yuqori struktura buzilishi)"
        smc_score = 1
    elif last_close < recent_low:
        smc_bias = "Bearish BOS (Pastki struktura buzilishi)"
        smc_score = -1
    else:
        mid = (recent_high + recent_low) / 2
        if last_close >= mid:
            smc_bias = "Bullish Range / Premium zona ichida"
            smc_score = 1
        else:
            smc_bias = "Bearish Range / Discount zona ichida"
            smc_score = -1

    fvg_note = "Yaqin FVG yo'q"
    for i in range(len(candles) - 10, len(candles) - 2):
        c1, _, c3 = candles[i], candles[i + 1], candles[i + 2]
        if c3["low"] > c1["high"] and c1["high"] <= last_close <= c3["low"]:
            fvg_note = f"Bullish FVG ({c1['high']:.4f} - {c3['low']:.4f})"
            break
        if c3["high"] < c1["low"] and c3["high"] <= last_close <= c1["low"]:
            fvg_note = f"Bearish FVG ({c3['high']:.4f} - {c1['low']:.4f})"
            break

    avg_vol = _sma(volumes, 20)
    last_vol = volumes[-1]
    vol_ratio = (last_vol / avg_vol) if avg_vol > 0 else 1.0
    range_50_high = max(highs[-50:-1])
    range_50_low = min(lows[-50:-1])

    if lows[-1] < range_50_low and last_close > range_50_low and vol_ratio >= 1.2:
        wyckoff_phase = "Spring / Accumulation (Past likvidlik yig'ilishi)"
        wyckoff_score = 2
    elif highs[-1] > range_50_high and last_close < range_50_high and vol_ratio >= 1.2:
        wyckoff_phase = "Upthrust / Distribution (Yuqori likvidlik olinishi)"
        wyckoff_score = -2
    elif vol_ratio >= 1.3 and last_close > candles[-1]["open"]:
        wyckoff_phase = "Mark-up bosqichi (Xaridor hajmi ustun)"
        wyckoff_score = 1
    elif vol_ratio >= 1.3 and last_close < candles[-1]["open"]:
        wyckoff_phase = "Mark-down bosqichi (Sotuvchi hajmi ustun)"
        wyckoff_score = -1
    else:
        wyckoff_phase = "Consolidation / Re-accumulation"
        wyckoff_score = 0

    bb_mid = _sma(closes, 20)
    bb_std = _stddev(closes, 20)
    bb_upper = bb_mid + 2 * bb_std
    bb_lower = bb_mid - 2 * bb_std
    bb_width = ((bb_upper - bb_lower) / bb_mid * 100) if bb_mid else 0.0

    widths = []
    for idx in range(len(closes) - 30, len(closes)):
        m = _sma(closes[: idx + 1], 20)
        s = _stddev(closes[: idx + 1], 20)
        widths.append(((m + 2 * s) - (m - 2 * s)) / m * 100 if m else 0.0)
    avg_width = sum(widths) / len(widths) if widths else bb_width
    is_squeeze = bb_width < avg_width * 0.75

    if is_squeeze and last_close >= bb_mid:
        bb_status = f"Squeeze faol (Width {bb_width:.2f}%) -> Yuqori breakout ehtimoli"
        bb_score = 1
    elif is_squeeze and last_close < bb_mid:
        bb_status = f"Squeeze faol (Width {bb_width:.2f}%) -> Pastki breakout ehtimoli"
        bb_score = -1
    elif last_close > bb_upper:
        bb_status = f"Upper band ustida ({bb_upper:.4f}) — momentum kuchli"
        bb_score = 1
    elif last_close < bb_lower:
        bb_status = f"Lower band ostida ({bb_lower:.4f}) — bosim kuchli"
        bb_score = -1
    else:
        bb_status = f"Oddiy diapazon ({bb_lower:.4f} - {bb_upper:.4f})"
        bb_score = 0

    sma_20 = _sma(closes, 20)
    sma_50 = _sma(closes, 50)
    support_lvl = min(lows[-30:])
    resistance_lvl = max(highs[-30:])

    if sma_20 > sma_50 and last_close > sma_20:
        srt_status = f"Uptrend | S: {support_lvl:.4f} | R: {resistance_lvl:.4f}"
        srt_score = 1
    elif sma_20 < sma_50 and last_close < sma_20:
        srt_status = f"Downtrend | S: {support_lvl:.4f} | R: {resistance_lvl:.4f}"
        srt_score = -1
    else:
        srt_status = f"Sideways/Transition | S: {support_lvl:.4f} | R: {resistance_lvl:.4f}"
        srt_score = 0

    total_score = smc_score + wyckoff_score + bb_score + srt_score

    if total_score >= 2:
        action = "LONG (Kirish ehtimoli yuqori)"
        entry = last_close
        stop_loss = max(support_lvl, last_close * 0.985)
        risk = max(entry - stop_loss, entry * 0.005)
        tp1 = entry + risk * 1.5
        tp2 = entry + risk * 2.5
    elif total_score <= -2:
        action = "SHORT / CHIQISH (Pastga bosim yuqori)"
        entry = last_close
        stop_loss = min(resistance_lvl, last_close * 1.015)
        risk = max(stop_loss - entry, entry * 0.005)
        tp1 = entry - risk * 1.5
        tp2 = entry - risk * 2.5
    else:
        action = "KUTISH / KIRMASLIK (Signal noaniq)"
        entry = last_close
        stop_loss = support_lvl if last_close >= (support_lvl + resistance_lvl) / 2 else resistance_lvl
        tp1 = resistance_lvl
        tp2 = support_lvl

    return (
        f"📊 <b>{symbol}</b> (15m tahlil)\n"
        f"💵 Narx: <code>{last_close:.4f}</code> (<code>{change_pct:+.2f}%</code>)\n\n"
        f"• <b>SMC:</b> {smc_bias} ({fvg_note})\n"
        f"• <b>Wyckoff:</b> {wyckoff_phase} (Vol x{vol_ratio:.1f})\n"
        f"• <b>BB Squeeze:</b> {bb_status}\n"
        f"• <b>SRT:</b> {srt_status}\n\n"
        f"🎯 <b>Tavsiya:</b> <b>{action}</b>\n"
        f"• Kirish (Entry): <code>{entry:.4f}</code>\n"
        f"• Stop-Loss (Chiqish): <code>{stop_loss:.4f}</code>\n"
        f"• TP1 / TP2: <code>{tp1:.4f}</code> / <code>{tp2:.4f}</code>\n\n"
        f"<i>Eslatma: Bu avtomatik tahlil, riskni o'zingiz boshqaring.</i>"
    )


def poll_token_queries():
    if not TELEGRAM_TOKEN:
        return
    offset = load_offset()
    params = {"timeout": 3}
    if offset is not None:
        params["offset"] = offset

    try:
        resp = requests.get(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates",
            params=params,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        print("getUpdates xatolik:", e)
        return

    if not data.get("ok"):
        return

    new_offset = offset
    for update in data.get("result", []):
        new_offset = update["update_id"] + 1
        msg = update.get("message") or update.get("channel_post")
        if not msg:
            continue

        chat = msg.get("chat", {})
        chat_id = str(chat.get("id", ""))
        chat_type = chat.get("type", "")

        if chat_type not in ("group", "supergroup"):
            continue
        if TARGET_CHAT_ID and chat_id != TARGET_CHAT_ID:
            continue

        text = msg.get("text", "")
        token_query = extract_token_query(text)
        if not token_query:
            continue

        report = analyze_token_on_demand(token_query)
        send_telegram(report, reply_to_message_id=msg.get("message_id"))

    if new_offset != offset:
        save_offset(new_offset)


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
    resp = requests.get(KLINES_URLS[0], params=params, timeout=10)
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


def check_bollinger_squeeze_and_wyckoff(candles):
    if len(candles) < 30:
        return False, False, 0.0

    closes = [c["close"] for c in candles[-25:-4]]
    if len(closes) < 20:
        return False, False, 0.0

    sma = sum(closes[-20:]) / 20.0
    std = statistics.pstdev(closes[-20:])
    bb_width = (4 * std / sma) if sma > 0 else 0.0
    is_bb_squeeze = bb_width <= 0.032

    acc_window = candles[-26:-6]
    acc_high = max(c["high"] for c in acc_window)
    acc_low = min(c["low"] for c in acc_window)
    acc_range_pct = ((acc_high - acc_low) / acc_low) if acc_low > 0 else 1.0
    is_wyckoff_acc = acc_range_pct <= 0.045

    return is_wyckoff_acc, is_bb_squeeze, bb_width


def analyze_trend_reversal_and_smc(candles):
    if len(candles) < 35:
        return None

    is_wyckoff, is_bb_squeeze, _ = check_bollinger_squeeze_and_wyckoff(candles)

    avg_vol = sum(c["volume"] for c in candles[-20:-4]) / 16.0
    recent_max_vol = max(c["volume"] for c in candles[-4:])
    volume_confirmed = avg_vol > 0 and recent_max_vol >= avg_vol * 1.35

    early_low = min(c["low"] for c in candles[-30:-18])
    mid_high = max(c["high"] for c in candles[-22:-12])
    prior_ll = min(c["low"] for c in candles[-18:-6])
    last_lh = max(c["high"] for c in candles[-14:-4])

    had_downtrend = (prior_ll <= early_low * 1.003) and (last_lh < mid_high)

    recent = candles[-5:]
    c0, c1, c2, c3, c4 = recent[0], recent[1], recent[2], recent[3], recent[4]

    swept_low = min(c0["low"], c1["low"], c2["low"]) < prior_ll
    bullish_mss = max(c2["close"], c3["close"], c4["close"]) > last_lh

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


def run_scanner():
    symbols = get_all_usdt_symbols()
    print(f"Jami tekshiriladigan USDT juftliklar soni: {len(symbols)}")

    found = []
    near_candidates = []

    for idx, symbol in enumerate(symbols, start=1):
        try:
            candles = get_candles(symbol, TIMEFRAME)
            srt_only = analyze_srt_and_probabilities(candles, None)
            if srt_only:
                best_pct = max(srt_only["up_pct"], srt_only["down_pct"])
                side_hint = "🟢 LONG" if srt_only["up_pct"] >= srt_only["down_pct"] else "🔴 SHORT"
                if best_pct >= 62:
                    near_candidates.append((best_pct, symbol, side_hint, srt_only["srt_note"]))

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

    near_candidates.sort(key=lambda x: x[0], reverse=True)
    top_near = near_candidates[:5]

    summary_lines = [
        f"📡 <b>Skaner hisoboti ({TIMEFRAME})</b>",
        f"• Tekshirilgan juftliklar: <b>{len(symbols)}</b> ta",
        f"• Topilgan kuchli signallar: <b>{len(found)}</b> ta"
        + (f" ({', '.join(found[:8])})" if found else ""),
    ]
    if top_near:
        summary_lines.append("• Signalga eng yaqin kuzatuvlar:")
        for pct, sym, hint, note in top_near:
            summary_lines.append(f"  — <code>{sym}</code>: {hint} <b>{pct}%</b> (<i>{note}</i>)")
    else:
        summary_lines.append("• Hozircha kuchli yoki yaqin setup ko‘rinmadi.")

    send_telegram("\n".join(summary_lines))
    print(f"Tekshiruv tugadi. Jami {len(symbols)} ta juftlikdan topilgan signallar: {found}")


def main():
    poll_token_queries()
    run_scanner()


if __name__ == "__main__":
    main()
