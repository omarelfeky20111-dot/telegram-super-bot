import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from html import unescape

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router, types
from aiogram.filters import Command
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from bs4 import BeautifulSoup
import yt_dlp

# ================= الإعدادات الأساسية =================
API_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not API_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is not set.")

BOT_OWNER_ID = int(os.getenv("BOT_OWNER_ID", "570771969"))
MRKT_API_BASE = "https://api.tgmrkt.io/api/v1"
BINANCE_TICKER_URL = "https://api.binance.com/api/v3/ticker/price?symbol=TONUSDT"
COINGECKO_TON_URL = "https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd"

logging.basicConfig(level=logging.INFO)

bot = Bot(token=API_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# ================= قاعدة البيانات (SQLite) =================
conn = sqlite3.connect("bot_data.db", check_same_thread=False)
cursor = conn.cursor()

cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
conn.commit()


def is_owner(user_id: int) -> bool:
    return user_id == BOT_OWNER_ID


def get_setting(key: str, default: str = "") -> str:
    cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cursor.fetchone()
    if row and row[0]:
        return row[0].strip()
    return os.getenv(key, default).strip()


def set_setting(key: str, value: str) -> None:
    cursor.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (key, value.strip()),
    )
    conn.commit()


# ================= تحديث تلقائي لسعر TON من Binance =================
LAST_KNOWN_TON_USD = 0.97


async def fetch_live_ton_usd() -> tuple[float, str]:
    global LAST_KNOWN_TON_USD
    timeout = aiohttp.ClientTimeout(total=5)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            async with session.get(BINANCE_TICKER_URL) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    price = float(data["price"])
                    if price > 0:
                        LAST_KNOWN_TON_USD = price
                        return price, "Binance (مباشر)"
        except Exception as e:
            logging.warning(f"Binance fetch failed: {e}")

        try:
            async with session.get(COINGECKO_TON_URL) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    price = float(data["the-open-network"]["usd"])
                    if price > 0:
                        LAST_KNOWN_TON_USD = price
                        return price, "CoinGecko (احتياطي تلقائي)"
        except Exception as e:
            logging.warning(f"CoinGecko fallback failed: {e}")

    return LAST_KNOWN_TON_USD, "آخر سعر محفوظ تلقائياً"


async def get_crypto_rates() -> dict:
    ton_usd, source = await fetch_live_ton_usd()
    star_usd = float(get_setting("STAR_USD", "0.013"))
    updated_at = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
    return {
        "ton_usd": ton_usd,
        "star_usd": star_usd,
        "source": source,
        "updated_at": updated_at,
    }


def format_exchange_result(amount: float, currency: str, rates: dict) -> str:
    ton_usd = rates["ton_usd"]
    star_usd = rates["star_usd"]

    if currency in ("usd", "usdt", "دولار", "$"):
        usd = amount
    elif currency in ("ton", "gram", "جرام", "تون", "g"):
        usd = amount * ton_usd
    elif currency in ("stars", "star", "نجمة", "نجوم", "s"):
        usd = amount * star_usd
    else:
        return "❌ العملة غير مدعومة. استخدم: `دولار` أو `جرام` أو `نجوم`."

    ton_val = usd / ton_usd if ton_usd else 0
    stars_val = usd / star_usd if star_usd else 0

    return (
        f"💱 **حاسبة الصرف التلقائية** (`{amount:g}`)\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💎 **TON / جرام:** `{ton_val:,.4f}`\n"
        f"💵 **دولار (USD / USDT):** `${usd:,.2f}`\n"
        f"⭐ **نجوم تليجرام:** `{stars_val:,.0f}` نجمة\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📊 سعر TON: `${ton_usd:.4f}` ({rates['source']})\n"
        f"🕒 التحديث: `{rates['updated_at']}`"
    )


SHORTCUT_PATTERN = re.compile(r"^(\d+(?:\.\d+)?)\s*(as|m|g|s)$", re.IGNORECASE)


@router.message(F.text.regexp(SHORTCUT_PATTERN))
async def handle_shortcuts(message: types.Message):
    m = SHORTCUT_PATTERN.match((message.text or "").strip())
    if not m:
        return
    amount = float(m.group(1))
    code = m.group(2).lower()
    rates = await get_crypto_rates()

    if code == "g":
        await message.reply(format_exchange_result(amount, "ton", rates), parse_mode="Markdown")
    elif code == "s":
        await message.reply(format_exchange_result(amount, "stars", rates), parse_mode="Markdown")
    elif code in ("as", "m"):
        usd = amount * rates["ton_usd"]
        await message.reply(
            f"📌 **اختصار ({amount:g}{code.upper()})**\n"
            f"• الجرام (TON): `{amount:g}`\n"
            f"• الدولار ({rates['source']}): `${usd:,.2f}`\n"
            f"• النجوم: `{(usd / rates['star_usd']):,.0f} ⭐`",
            parse_mode="Markdown",
        )


@router.message(F.text.regexp(r"^صرف\s+(\d+(?:\.\d+)?)\s+(.+)$"))
async def handle_exchange_cmd(message: types.Message):
    m = re.match(r"^صرف\s+(\d+(?:\.\d+)?)\s+(.+)$", (message.text or "").strip())
    if not m:
        return
    amount = float(m.group(1))
    curr = m.group(2).strip().lower()
    rates = await get_crypto_rates()
    await message.reply(format_exchange_result(amount, curr, rates), parse_mode="Markdown")


# ================= الهدايا وكويك MRKT =================
GIFT_LINK_PATTERN = re.compile(r"(?:https?://)?t\.me/nft/([A-Za-z0-9_]+)-(\d+)", re.IGNORECASE)
GIFT_CACHE: dict[str, dict] = {}


def split_camel_case(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", " ", name).strip()


async def fetch_gift_attributes(slug: str, num: str) -> dict:
    collection_name = split_camel_case(slug)
    url = f"https://t.me/nft/{slug}-{num}"
    data = {
        "slug": slug,
        "collection": collection_name,
        "number": num,
        "url": url,
        "model": None,
        "backdrop": None,
        "symbol": None,
    }
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as session:
            async with session.get(url, timeout=10) as resp:
                if resp.status != 200:
                    return data
                html = await resp.text()

        soup = BeautifulSoup(html, "html.parser")
        for row in soup.find_all(["tr", "div", "p"]):
            text = " ".join(unescape(row.get_text(" ")).split())
            lower = text.lower()
            if "model" in lower and not data["model"] and ":" in text:
                data["model"] = text.split(":", 1)[1].strip()
            elif "backdrop" in lower and not data["backdrop"] and ":" in text:
                data["backdrop"] = text.split(":", 1)[1].strip()
            elif "symbol" in lower and not data["symbol"] and ":" in text:
                data["symbol"] = text.split(":", 1)[1].strip()
    except Exception as e:
        logging.warning(f"Gift parse warning {slug}-{num}: {e}")
    return data


async def query_mrkt_gifts(gift_info: dict, mode: str) -> dict:
    token = get_setting("MRKT_TOKEN")
    if not token:
        return {"error": "توكن MRKT غير مضبوط. أرسل `/setmrkt <التوكن>`."}

    headers = {
        "Authorization": token,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://tgmrkt.io",
        "Referer": "https://tgmrkt.io/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }

    endpoints = [
        ("POST", f"{MRKT_API_BASE}/gifts/saling", {
            "collectionNames": [gift_info["collection"]],
            "count": 20,
            "offset": 0,
            "ordering": "Price",
            "lowToHigh": True,
        }),
        ("POST", f"{MRKT_API_BASE}/gifts/quick-sell", {
            "collectionName": gift_info["collection"],
            "giftNumber": int(gift_info["number"]),
        }),
        ("GET", f"{MRKT_API_BASE}/gifts/{gift_info['slug']}-{gift_info['number']}", None),
    ]

    async with aiohttp.ClientSession(headers=headers) as session:
        for method, endpoint, payload in endpoints:
            try:
                if method == "POST":
                    async with session.post(endpoint, json=payload, timeout=12) as resp:
                        body_text = await resp.text()
                else:
                    async with session.get(endpoint, timeout=12) as resp:
                        body_text = await resp.text()

                logging.info(f"MRKT [{method} {endpoint}] -> status={resp.status} body={body_text[:250]}")

                if resp.status == 401:
                    return {"error": "التوكن غير مقبول أو منتهي (401). حدّثه عبر `/setmrkt <التوكن>`."}
                if resp.status in (400, 403, 404, 405):
                    continue
                if resp.status == 200:
                    data = json.loads(body_text)
                    quick_sell_raw = None
                    floor_raw = None

                    if isinstance(data, dict):
                        quick_sell_raw = (
                            data.get("quickSellPrice")
                            or data.get("quick_sell_price")
                            or data.get("instantSellPrice")
                            or data.get("price")
                        )
                        items = data.get("gifts") or data.get("items") or data.get("data") or []
                        if items and isinstance(items, list):
                            first = items[0]
                            quick_sell_raw = quick_sell_raw or first.get("quickSellPrice") or first.get("instantSellPrice")
                            floor_raw = first.get("salePrice") or first.get("price") or first.get("floorPrice")

                    def to_ton(val):
                        if val is None:
                            return None
                        v = float(val)
                        return v / 1e9 if v > 100000 else v

                    return {
                        "quick_sell_ton": to_ton(quick_sell_raw),
                        "floor_ton": to_ton(floor_raw),
                    }
            except Exception as e:
                logging.error(f"MRKT error ({endpoint}): {e}")

    return {"error": "لم يرجع MRKT سعراً للمسارات الحالية."}


def build_gift_keyboard(cache_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="نفس النموذج والخلفية 🎨🧬", callback_data=f"mrkt:both:{cache_key}")],
            [
                InlineKeyboardButton(text="نفس الخلفية فقط 🎨", callback_data=f"mrkt:backdrop:{cache_key}"),
                InlineKeyboardButton(text="نفس النموذج فقط 🧬", callback_data=f"mrkt:model:{cache_key}"),
            ],
            [InlineKeyboardButton(text="⚡ كويك هديتي (Quick Sell)", callback_data=f"mrkt:quicksell:{cache_key}")],
            [InlineKeyboardButton(text="❌ إغلاق", callback_data=f"mrkt:close:{cache_key}")],
        ]
    )


@router.message(F.text.startswith("كويك"))
async def handle_quick_command(message: types.Message):
    links = GIFT_LINK_PATTERN.findall(message.text or "")
    if not links:
        await message.reply("أرسل: `كويك` متبوعاً برابط هدية أو عدة روابط.", parse_mode="Markdown")
        return

    wait_msg = await message.reply("⚡ جاري فحص الكويك من MRKT...")
    lines = ["⚡ **نتيجة الكويك (MRKT)**\n━━━━━━━━━━━━━━━━━━"]
    for slug, num in links[:15]:
        info = await fetch_gift_attributes(slug, num)
        res = await query_mrkt_gifts(info, "quicksell")
        if "error" in res:
            lines.append(f"• {info['collection']} #{num}: ⚠️ {res['error']}")
            break
        qs = res.get("quick_sell_ton")
        fl = res.get("floor_ton")
        line = (
            f"• [{info['collection']} #{num}]({info['url']}) — كويك: `{qs:.2f} TON`"
            if qs is not None
            else f"• [{info['collection']} #{num}]({info['url']}) — كويك: `غير متاح`"
        )
        if fl is not None:
            line += f" | فلور: `{fl:.2f} TON`"
        lines.append(line)

    await wait_msg.edit_text("\n".join(lines), parse_mode="Markdown", disable_web_page_preview=True)


@router.message(F.text.regexp(GIFT_LINK_PATTERN))
async def handle_gift_link(message: types.Message):
    match = GIFT_LINK_PATTERN.search(message.text or "")
    if not match:
        return
    slug, num = match.group(1), match.group(2)
    gift_info = await fetch_gift_attributes(slug, num)
    cache_key = f"{slug}_{num}_{message.message_id}"
    GIFT_CACHE[cache_key] = gift_info

    lines = [
        f"🎁 [{gift_info['collection']} #{gift_info['number']}]({gift_info['url']})",
        f"🧬 **النموذج:** {gift_info['model'] or 'غير متوفر'}",
        f"🎨 **الخلفية:** {gift_info['backdrop'] or 'غير متوفرة'}",
    ]
    if gift_info.get("symbol"):
        lines.append(f"✨ **النقش:** {gift_info['symbol']}")

    await message.reply(
        "\n".join(lines),
        parse_mode="Markdown",
        disable_web_page_preview=True,
        reply_markup=build_gift_keyboard(cache_key),
    )


@router.callback_query(F.data.startswith("mrkt:"))
async def handle_mrkt_callbacks(callback: types.CallbackQuery):
    _, mode, cache_key = callback.data.split(":", 2)
    if mode == "close":
        GIFT_CACHE.pop(cache_key, None)
        await callback.message.delete()
        await callback.answer()
        return

    gift_info = GIFT_CACHE.get(cache_key)
    if not gift_info:
        await callback.answer("أعد إرسال رابط الهدية.", show_alert=True)
        return

    await callback.answer("⏳ جاري جلب السعر من MRKT...")
    res = await query_mrkt_gifts(gift_info, mode)
    if "error" in res:
        await callback.message.answer(f"⚠️ {res['error']}", parse_mode="Markdown")
        return

    qs_text = f"`{res['quick_sell_ton']:.2f} TON`" if res.get("quick_sell_ton") is not None else "`غير متاح`"
    fl_text = f"`{res['floor_ton']:.2f} TON`" if res.get("floor_ton") is not None else "`غير متاح`"
    await callback.message.answer(
        f"🎁 **{gift_info['collection']} #{gift_info['number']}**\n"
        f"⚡ **Quick Sell:** {qs_text}\n"
        f"📉 **Floor:** {fl_text}",
        parse_mode="Markdown",
    )


# ================= أمر الصوتيات (يوت + اسم الأغنية) =================
def download_song_audio(query: str, out_dir: str) -> tuple[str | None, str | None]:
    ydl_opts = {
        "format": "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "default_search": "ytsearch1",
        "outtmpl": os.path.join(out_dir, "%(title).60s.%(ext)s"),
        "match_filter": yt_dlp.utils.match_filter_func("duration <= 600"),
    }

    if shutil.which("ffmpeg"):
        ydl_opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "128",
            }
        ]

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch1:{query}", download=True)
        if not info:
            return None, None
        entry = info["entries"][0] if "entries" in info else info
        title = entry.get("title") or query
        filepath = ydl.prepare_filename(entry)

        if shutil.which("ffmpeg"):
            mp3_path = os.path.splitext(filepath)[0] + ".mp3"
            if os.path.exists(mp3_path):
                return mp3_path, title

        if os.path.exists(filepath):
            return filepath, title

        for fname in os.listdir(out_dir):
            candidate = os.path.join(out_dir, fname)
            if os.path.isfile(candidate):
                return candidate, title

    return None, None


@router.message(F.text.regexp(r"^يوت\s+(.+)$"))
async def handle_yt_audio(message: types.Message):
    match = re.match(r"^يوت\s+(.+)$", (message.text or "").strip())
    if not match:
        return

    query = match.group(1).strip()
    status_msg = await message.reply(f"🎵 جاري البحث والتحميل: `{query}`...", parse_mode="Markdown")

    tmp_dir = tempfile.mkdtemp(prefix="yt_audio_")
    try:
        loop = asyncio.get_running_loop()
        audio_path, title = await loop.run_in_executor(None, download_song_audio, query, tmp_dir)

        if not audio_path or not os.path.exists(audio_path):
            await status_msg.edit_text("❌ تعذر تحميل المقطع أو أنه أطول من 10 دقائق.")
            return

        file_size_mb = os.path.getsize(audio_path) / (1024 * 1024)
        if file_size_mb > 48:
            await status_msg.edit_text("⚠️ حجم الملف الصوتي كبير جداً للإرسال عبر البوت.")
            return

        await message.reply_audio(
            audio=FSInputFile(audio_path),
            title=title[:60] if title else query[:60],
        )
        await status_msg.delete()
    except Exception as e:
        logging.error(f"YT audio error ({query}): {e}")
        await status_msg.edit_text("❌ حدث خطأ أثناء تجهيز الملف الصوتي.")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ================= أوامر البدء وإعداد التوكن =================
@router.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.reply(
        "👋 أهلاً بك! البوت جاهز ويعمل.\n\n"
        "• **الصرف:** اكتب `صرف 100 دولار` أو `1g` / `1s` / `1as` / `1m`\n"
        "• **الصوتيات:** اكتب `يوت` متبوعاً باسم الأغنية\n"
        "• **الهدايا والكويك:** أرسل رابط هدية `t.me/nft/...` أو اكتب `كويك` مع الرابط",
        parse_mode="Markdown",
    )


@router.message(Command("setmrkt"))
async def cmd_set_mrkt(message: types.Message):
    if not is_owner(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("اكتب: `/setmrkt <التوكن>`", parse_mode="Markdown")
        return
    set_setting("MRKT_TOKEN", parts[1].strip())
    try:
        await message.delete()
    except Exception:
        pass
    await message.answer("✅ تم حفظ توكن MRKT.")


# ================= خادم الويب والتشغيل =================
async def health_check(request):
    return web.Response(text="OK")


async def start_web_server():
    port = int(os.getenv("PORT", "8080"))
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main():
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await asyncio.sleep(2)
    while True:
        try:
            logging.info("البوت يعمل الآن بنجاح...")
            await dp.start_polling(bot, handle_signals=False)
            break
        except asyncio.CancelledError:
            break
        except Exception as e:
            logging.error(f"إعادة محاولة الاتصال: {e}")
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
