import os, math, time, logging, requests
from datetime import datetime
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

logging.basicConfig(level=logging.INFO)
TOKEN = os.environ.get("BOT_TOKEN", "")
SYMBOL = "ETHUSDT"
INTERVAL = "10m"

def fetch_candles():
    sources = [
        f"https://api.binance.com/api/v3/klines?symbol={SYMBOL}&interval={INTERVAL}&limit=60",
        f"https://api.bybit.com/v5/market/kline?category=spot&symbol={SYMBOL}&interval=10&limit=60",
        f"https://www.okx.com/api/v5/market/candles?instId=ETH-USDT&bar=10m&limit=60",
    ]
    for url in sources:
        try:
            r = requests.get(url, timeout=8)
            d = r.json()
            if "api.binance.com" in url:
                return [{"o":float(c[1]),"h":float(c[2]),"l":float(c[3]),"c":float(c[4]),"v":float(c[5])} for c in d]
            elif "bybit" in url and d.get("result",{}).get("list"):
                return [{"o":float(c[1]),"h":float(c[2]),"l":float(c[3]),"c":float(c[4]),"v":float(c[5])} for c in reversed(d["result"]["list"])]
            elif "okx" in url and d.get("data"):
                return [{"o":float(c[1]),"h":float(c[2]),"l":float(c[3]),"c":float(c[4]),"v":float(c[5])} for c in reversed(d["data"])]
        except Exception as e:
            logging.warning(f"Source failed: {e}")
    return None

def fetch_ticker():
    sources = [
        ("https://api.binance.com/api/v3/ticker/24hr?symbol=ETHUSDT", "binance"),
        ("https://api.bybit.com/v5/market/tickers?category=spot&symbol=ETHUSDT", "bybit"),
    ]
    for url, name in sources:
        try:
            d = requests.get(url, timeout=8).json()
            if name == "binance":
                return {"price":float(d["lastPrice"]),"change":float(d["priceChangePercent"]),"high":float(d["highPrice"]),"low":float(d["lowPrice"]),"vol":float(d["volume"])}
            elif name == "bybit" and d.get("result",{}).get("list"):
                t = d["result"]["list"][0]
                return {"price":float(t["lastPrice"]),"change":float(t["price24hPcnt"])*100,"high":float(t["highPrice24h"]),"low":float(t["lowPrice24h"]),"vol":float(t["volume24h"])}
        except Exception as e:
            logging.warning(f"Ticker failed: {e}")
    return None

def calc_rsi(closes, period):
    if len(closes) < period + 1: return 50.0
    gains = losses = 0
    for i in range(len(closes)-period, len(closes)):
        d = closes[i] - closes[i-1]
        if d > 0: gains += d
        else: losses -= d
    if losses == 0: return 100.0
    return 100 - 100 / (1 + gains/losses)

def calc_boll(candles, period=20, mult=2):
    if len(candles) < period: period = len(candles)
    closes = [c["c"] for c in candles[-period:]]
    mb = sum(closes) / period
    std = math.sqrt(sum((c-mb)**2 for c in closes) / period)
    return {"up": mb+mult*std, "mb": mb, "dn": mb-mult*std}

def calc_macd(closes):
    if len(closes) < 15: return {"dif":0,"dea":0,"m":0}
    k12, k26, k9 = 2/13, 2/27, 2/10
    e12 = e26 = closes[0]
    diffs = []
    for c in closes:
        e12 = c*k12 + e12*(1-k12)
        e26 = c*k26 + e26*(1-k26)
        diffs.append(e12-e26)
    dea = diffs[0]
    for d in diffs: dea = d*k9 + dea*(1-k9)
    dif = diffs[-1]
    return {"dif": dif, "dea": dea, "m": (dif-dea)*2}

def make_forecast(candles, ticker):
    closes = [c["c"] for c in candles]
    price = ticker["price"]
    bo = calc_boll(candles)
    r6  = calc_rsi(closes, 6)
    r12 = calc_rsi(closes, 12)
    r24 = calc_rsi(closes, 24)
    mc  = calc_macd(closes)
    rets = [math.log(closes[i]/closes[i-1]) for i in range(1, len(closes))]
    mn = sum(rets)/len(rets)
    vol = math.sqrt(sum((r-mn)**2 for r in rets)/len(rets)) if rets else 0.003
    sigma = vol * price * math.sqrt(10/1440) * 5
    bull = bear = 0
    factors = []
    if price > bo["mb"]: bull+=2; factors.append("▲ Ціна вище BOLL MB")
    else: bear+=2; factors.append("▼ Ціна нижче BOLL MB")
    bp = (price-bo["dn"])/(bo["up"]-bo["dn"]) if bo["up"]!=bo["dn"] else 0.5
    if bp < 0.2: bull+=3; factors.append("▲ BOLL перепроданість")
    elif bp > 0.8: bear+=3; factors.append("▼ BOLL перекупленість")
    if r6 < 30: bull+=3; factors.append(f"▲ RSI(6)={r6:.1f} перепроданість")
    elif r6 > 70: bear+=3; factors.append(f"▼ RSI(6)={r6:.1f} перекупленість")
    elif r6 > 50: bull+=1; factors.append(f"▲ RSI(6)={r6:.1f} бичачий")
    else: bear+=1; factors.append(f"▼ RSI(6)={r6:.1f} ведмежий")
    if r6-r24 > 5: bull+=1; factors.append("▲ RSI імпульс вгору")
    elif r6-r24 < -5: bear+=1; factors.append("▼ RSI імпульс вниз")
    if mc["dif"] > mc["dea"]: bull+=2; factors.append("▲ MACD бичачий")
    else: bear+=2; factors.append("▼ MACD ведмежий")
    if len(candles) >= 4:
        tr = candles[-1]["c"] - candles[-4]["c"]
        if tr > 0: bull+=1; factors.append(f"▲ Тренд +{tr:.1f}")
        else: bear+=1; factors.append(f"▼ Тренд {tr:.1f}")
    tot = bull+bear or 1
    br_pct = bear/tot
    b_pct = bull/tot
    dom = "bear" if br_pct>0.62 else "bull" if b_pct>0.62 else "neu"
    dom_pct = (br_pct if dom=="bear" else b_pct if dom=="bull" else 1-abs(b_pct-br_pct)) * 100
    return {"price":price,"bo":bo,"r6":r6,"r12":r12,"r24":r24,"mc":mc,"sigma":sigma,"bull":bull,"bear":bear,"dom":dom,"dom_pct":dom_pct,"factors":factors[:5]}

def format_msg(fc, tk, source="Binance"):
    now = datetime.now().strftime("%H:%M:%S")
    price = tk["price"]
    bo = fc["bo"]
    mc = fc["mc"]
    dom_emoji = {"bull":"🟢","bear":"🔴","neu":"🟡"}[fc["dom"]]
    dom_txt = {"bull":"ВИЩЕ ▲","bear":"НИЖЧЕ ▼","neu":"КОНСОЛІДАЦІЯ ➡️"}[fc["dom"]]
    change_arrow = "▲" if tk["change"]>=0 else "▼"
    change_sign = "+" if tk["change"]>=0 else ""
    sigma = fc["sigma"]
    lines = [
        f"⚡ *ETH/USDT · {source}* · `{now}`","",
        f"💰 *${price:,.2f}*  {change_arrow} {change_sign}{tk['change']:.2f}%",
        f"📊 High: ${tk['high']:,.0f}  |  Low: ${tk['low']:,.0f}","",
        "━━━ *BOLLINGER BANDS* ━━━",
        f"🔴 UP:  `${bo['up']:,.2f}`",
        f"🟡 MB:  `${bo['mb']:,.2f}`",
        f"🟢 DN:  `${bo['dn']:,.2f}`",
        f"📍 Ціна: {'вище MB 🔼' if price>bo['mb'] else 'нижче MB 🔽'}","",
        "━━━ *RSI* ━━━",
        f"RSI(6):  `{fc['r6']:.1f}`  {'🔴 перекупленість' if fc['r6']>70 else '🟢 перепроданість' if fc['r6']<30 else '⚪'}",
        f"RSI(12): `{fc['r12']:.1f}`",
        f"RSI(24): `{fc['r24']:.1f}`","",
        "━━━ *MACD* ━━━",
        f"DIF:  `{mc['dif']:.3f}`",
        f"DEA:  `{mc['dea']:.3f}`",
        f"MACD: `{mc['m']:.3f}` {'🟢' if mc['m']>=0 else '🔴'}","",
        "━━━ *ПРОГНОЗ 10хв* ━━━",
        f"{dom_emoji} *{dom_txt}* — {fc['dom_pct']:.0f}%",
        f"σ ≈ ${sigma:.1f}","",
        f"📉 Падіння:    `${price-sigma*1.2:,.0f}` – `${price-sigma*0.2:,.0f}`",
        f"➡️ Консоліда: `${price-sigma*0.2:,.0f}` – `${price+sigma*0.2:,.0f}`",
        f"📈 Зростання: `${price+sigma*0.2:,.0f}` – `${price+sigma*1.2:,.0f}`","",
        "━━━ *Сигнали* ━━━",
    ] + [f"`{f}`" for f in fc["factors"]] + ["", f"▲{fc['bull']} бичачих · ▼{fc['bear']} ведмежих"]
    return "\n".join(lines)

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    kb = [[InlineKeyboardButton("📊 Аналіз зараз", callback_data="analyze"), InlineKeyboardButton("🔄 Авто 10хв", callback_data="auto_on")]]
    await update.message.reply_text("👋 *ETH/USDT Аналізатор*\n\nОтримуй реальний технічний аналіз прямо в Telegram!", parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))

async def cmd_analyze(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message or update.callback_query.message
    await msg.reply_text("⏳ Отримую дані з біржі...")
    candles = fetch_candles()
    tk = fetch_ticker()
    if not candles or not tk:
        await msg.reply_text("❌ Не вдалось отримати дані. Спробуй ще раз.")
        return
    fc = make_forecast(candles, tk)
    text = format_msg(fc, tk)
    kb = [[InlineKeyboardButton("🔄 Оновити", callback_data="analyze"), InlineKeyboardButton("⏰ Авто 10хв", callback_data="auto_on")]]
    await msg.reply_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))

async def callback_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "analyze": await cmd_analyze(update, ctx)
    elif q.data == "auto_on":
        ctx.job_queue.run_repeating(auto_send, interval=600, first=10, chat_id=q.message.chat_id, name=str(q.message.chat_id))
        await q.message.reply_text("✅ Авто-оновлення кожні 10 хвилин увімкнено!\n\nВикористай /stop щоб зупинити.")
    elif q.data == "auto_off":
        for job in ctx.job_queue.get_jobs_by_name(str(q.message.chat_id)): job.schedule_removal()
        await q.message.reply_text("⏹ Авто-оновлення зупинено.")

async def auto_send(ctx: ContextTypes.DEFAULT_TYPE):
    candles = fetch_candles()
    tk = fetch_ticker()
    if not candles or not tk: return
    fc = make_forecast(candles, tk)
    text = format_msg(fc, tk)
    kb = [[InlineKeyboardButton("⏹ Зупинити авто", callback_data="auto_off")]]
    await ctx.bot.send_message(ctx.job.chat_id, text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))

async def cmd_stop(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    for j in ctx.job_queue.get_jobs_by_name(str(update.effective_chat.id)): j.schedule_removal()
    await update.message.reply_text("⏹ Авто-оновлення зупинено.")

def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("a", cmd_analyze))
    app.add_handler(CommandHandler("analyze", cmd_analyze))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CallbackQueryHandler(callback_handler))
    print("🤖 Bot started!")
    app.run_polling()

if __name__ == "__main__":
    main()
