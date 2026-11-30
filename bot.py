import asyncio
import logging
import os
import re
import sqlite3
from html import unescape

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router, types
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from bs4 import BeautifulSoup

# ================= الإعدادات الأساسية =================
API_TOKEN = os.getenv("BOT_TOKEN", "9278625445:AAGeNwJgf9WYAJmq-voRkGlwz3QPJHWwFqk")
BOT_OWNER_ID = int(os.getenv("BOT_OWNER_ID", "570771969"))
MRKT_API_BASE = "https://api.tgmrkt.io/api/v1"

logging.basicConfig(level=logging.INFO)

bot = Bot(token=API_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# ================= قاعدة البيانات (SQLite) =================
conn = sqlite3.connect("bot_data.db", check_same_thread=False)
cursor = conn.cursor()

cursor.execute("CREATE TABLE IF NOT EXISTS bot_admins (user_id INTEGER PRIMARY KEY)")
cursor.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
conn.commit()


def is_owner(user_id: int) -> bool:
    return user_id == BOT_OWNER_ID


def is_bot_admin(user_id: int) -> bool:
    if is_owner(user_id):
        return True
    cursor.execute("SELECT 1 FROM bot_admins WHERE user_id = ?", (user_id,))
    return cursor.fetchone() is not None


def add_bot_admin(user_id: int) -> bool:
    if is_owner(user_id):
        return False
    cursor.execute("INSERT OR IGNORE INTO bot_admins (user_id) VALUES (?)", (user_id,))
    conn.commit()
    return True


def remove_bot_admin(user_id: int) -> None:
    cursor.execute("DELETE FROM bot_admins WHERE user_id = ?", (user_id,))
    conn.commit()


def get_bot_admins() -> list[int]:
    cursor.execute("SELECT user_id FROM bot_admins")
    return [row[0] for row in cursor.fetchall()]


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


# ================= أسعار العملات وحاسبة الصرف =================
async def get_rates() -> dict:
    ton_usd = 5.20  # قيمة احتياطية إذا تعذر الاتصال
    try:
        url = "https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd"
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=6) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    ton_usd = float(data["the-open-network"]["usd"])
    except Exception:
        pass

    star_usd = float(get_setting("STAR_USD", "0.013"))  # سعر السحب التقديري للنجمة
    sar_rate = 3.75
    egp_rate = 50.0
    return {
        "ton_usd": ton_usd,
        "star_usd": star_usd,
        "sar": sar_rate,
        "egp": egp_rate,
    }


def format_exchange_result(amount: float, currency: str, rates: dict) -> str:
    ton_usd = rates["ton_usd"]
    star_usd = rates["star_usd"]

    if currency in ("usd", "دولار", "$"):
        usd = amount
    elif currency in ("ton", "gram", "جرام", "تون", "g"):
        usd = amount * ton_usd
    elif currency in ("stars", "star", "نجمة", "نجوم", "s"):
        usd = amount * star_usd
    elif currency in ("sar", "ريال"):
        usd = amount / rates["sar"]
    elif currency in ("egp", "جنيه"):
        usd = amount / rates["egp"]
    else:
        return "❌ العملة غير معروفة. جرب: `دولار`، `جرام`، `نجوم`، `ريال`، `جنيه`."

    ton_val = usd / ton_usd if ton_usd else 0
    stars_val = usd / star_usd if star_usd else 0
    sar_val = usd * rates["sar"]
    egp_val = usd * rates["egp"]

    return (
        f"💱 **حاسبة الصرف الفورية** (`{amount:g}`)\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💎 **TON / جرام:** `{ton_val:,.4f}`\n"
        f"💵 **دولار (USD):** `${usd:,.2f}`\n"
        f"⭐ **نجوم تليجرام:** `{stars_val:,.0f}` نجمة\n"
        f"🇸🇦 **ريال سعودي:** `{sar_val:,.2f}` ر.س\n"
        f"🇪🇬 **جنيه مصري:** `{egp_val:,.2f}` ج.م\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📊 سعر الجرام الحالي: `${ton_usd:.2f}`"
    )


# اختصارات سريعة: 1as · 1m · 1g · 1s
SHORTCUT_PATTERN = re.compile(r"^(\d+(?:\.\d+)?)\s*(as|m|g|s)$", re.IGNORECASE)


@router.message(F.text.regexp(SHORTCUT_PATTERN))
async def handle_shortcuts(message: types.Message):
    m = SHORTCUT_PATTERN.match((message.text or "").strip())
    if not m:
        return
    amount = float(m.group(1))
    code = m.group(2).lower()
    rates = await get_rates()

    if code == "g":
        await message.reply(format_exchange_result(amount, "ton", rates), parse_mode="Markdown")
    elif code == "s":
        await message.reply(format_exchange_result(amount, "stars", rates), parse_mode="Markdown")
    elif code in ("as", "m"):
        usd = amount * rates["ton_usd"]
        await message.reply(
            f"📌 **اختصار السوق ({amount:g}{code.upper()})**\n"
            f"• القيمة بالجرام: `{amount:g} TON`\n"
            f"• المقابل بالدولار: `${usd:,.2f}`\n"
            f"• المقابل بالنجوم: `{(usd / rates['star_usd']):,.0f} ⭐`",
            parse_mode="Markdown",
        )


@router.message(F.text.regexp(r"^صرف\s+(\d+(?:\.\d+)?)\s+(.+)$"))
async def handle_exchange_cmd(message: types.Message):
    m = re.match(r"^صرف\s+(\d+(?:\.\d+)?)\s+(.+)$", (message.text or "").strip())
    if not m:
        return
    amount = float(m.group(1))
    curr = m.group(2).strip().lower()
    rates = await get_rates()
    await message.reply(format_exchange_result(amount, curr, rates), parse_mode="Markdown")


@router.message(F.text.regexp(r"^سحب\s+(\d+)\s*(?:نجمة|نجوم)?$"))
async def handle_withdraw_stars(message: types.Message):
    m = re.match(r"^سحب\s+(\d+)\s*(?:نجمة|نجوم)?$", (message.text or "").strip())
    if not m:
        return
    stars = int(m.group(1))
    rates = await get_rates()
    net_usd = stars * rates["star_usd"]
    net_ton = net_usd / rates["ton_usd"]
    await message.reply(
        f"⭐ **حاسبة سحب النجوم ({stars:,} نجمة)**\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💎 **صافي السحب بالجرام:** `{net_ton:,.4f} TON`\n"
        f"💵 **صافي السحب بالدولار:** `${net_usd:,.2f}`\n"
        f"🇸🇦 **بالريال السعودي:** `{(net_usd * rates['sar']):,.2f}` ر.س",
        parse_mode="Markdown",
    )


# ================= استخراج بيانات الهدية وجلب الأسعار =================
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
        return {"error": "لم يتم ضبط توكن MRKT بعد. أرسل `/setmrkt <التوكن>` من حساب المالك."}

    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    payload: dict = {
        "collectionNames": [gift_info["collection"]],
        "count": 20,
        "offset": 0,
        "ordering": "Price",
        "lowToHigh": True,
    }
    if mode in ("both", "model") and gift_info.get("model"):
        payload["models"] = [gift_info["model"]]
    if mode in ("both", "backdrop") and gift_info.get("backdrop"):
        payload["backdrops"] = [gift_info["backdrop"]]

    endpoints = [
        f"{MRKT_API_BASE}/gifts/saling",
        f"{MRKT_API_BASE}/gifts/listings",
        f"{MRKT_API_BASE}/gifts",
    ]
    async with aiohttp.ClientSession(headers=headers) as session:
        for endpoint in endpoints:
            try:
                async with session.post(endpoint, json=payload, timeout=12) as resp:
                    if resp.status == 401:
                        return {"error": "انتهت صلاحية توكن MRKT (401). حدّثه عبر `/setmrkt <التوكن>`."}
                    if resp.status == 404:
                        continue
                    if resp.status != 200:
                        return {"error": f"تعذر جلب البيانات من MRKT (رمز الحالة: {resp.status})."}

                    data = await resp.json()
                    items = (
                        data if isinstance(data, list)
                        else data.get("gifts") or data.get("items") or data.get("data") or []
                    )
                    quick_sell_raw = data.get("quickSellPrice") if isinstance(data, dict) else None
                    floor_raw = None
                    if items and isinstance(items, list):
                        first = items[0]
                        if not quick_sell_raw:
                            quick_sell_raw = first.get("quickSellPrice") or first.get("instantSellPrice")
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

    return {"error": "تعذر الوصول إلى نقطة البيع في MRKT حالياً."}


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


# أمر: كويك + رابط أو عدة روابط
@router.message(F.text.startswith("كويك"))
async def handle_quick_command(message: types.Message):
    links = GIFT_LINK_PATTERN.findall(message.text or "")
    if not links:
        await message.reply("أرسل: `كويك` متبوعاً برابط هدية أو عدة روابط (سطر لكل رابط).", parse_mode="Markdown")
        return

    wait_msg = await message.reply("⚡ جاري حساب البيع الفوري (Quick Sell) من MRKT...")
    total_qs = 0.0
    lines = ["⚡ **تقرير البيع الفوري (MRKT Quick Sell)**\n━━━━━━━━━━━━━━━━━━"]

    for slug, num in links[:15]:
        info = await fetch_gift_attributes(slug, num)
        res = await query_mrkt_gifts(info, "quicksell")
        if "error" in res:
            lines.append(f"• {info['collection']} #{num}: ⚠️ {res['error']}")
            break
        qs = res.get("quick_sell_ton")
        fl = res.get("floor_ton")
        if qs is not None:
            total_qs += qs
            lines.append(f"• [{info['collection']} #{num}]({info['url']}) — كويك: `{qs:.2f} TON` | فلور: `{fl:.2f}`" if fl else f"• [{info['collection']} #{num}]({info['url']}) — كويك: `{qs:.2f} TON`")
        else:
            lines.append(f"• [{info['collection']} #{num}]({info['url']}) — غير متاح للكويك (فلور: `{fl:.2f}`)" if fl else f"• [{info['collection']} #{num}]({info['url']}) — غير متاح حالياً")

    if len(links) > 1 and total_qs > 0:
        lines.append(f"━━━━━━━━━━━━━━━━━━\n💰 **المجموع الكلي للكويك:** `{total_qs:.2f} TON`")

    await wait_msg.edit_text("\n".join(lines), parse_mode="Markdown", disable_web_page_preview=True)


# معالجة أي رابط هدية مباشر أو مع كلمة حلل / فلور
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
        f"🎁 **تحليل الهدية:** [{gift_info['collection']} #{gift_info['number']}]({gift_info['url']})",
        f"🧬 **النموذج:** {gift_info['model'] or 'غير متوفر'}",
        f"🎨 **الخلفية:** {gift_info['backdrop'] or 'غير متوفرة'}",
    ]
    if gift_info.get("symbol"):
        lines.append(f"✨ **النقش:** {gift_info['symbol']}")

    lines.append(
        "\n🏪 **الأسواق المدعومة:** MRKT · Portals · Getgems · Fragment · سوق تليجرام · Tonnel\n"
        "🔍 اختر نوع التسعير المطلوب:"
    )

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
        await callback.answer("انتهت صلاحية الجلسة، أعد إرسال رابط الهدية.", show_alert=True)
        return

    await callback.answer("⏳ جاري جلب الأسعار...")
    res = await query_mrkt_gifts(gift_info, mode)
    if "error" in res:
        await callback.message.answer(f"⚠️ {res['error']}", parse_mode="Markdown")
        return

    labels = {
        "both": "نفس النموذج والخلفية 🎨🧬",
        "backdrop": "نفس الخلفية فقط 🎨",
        "model": "نفس النموذج فقط 🧬",
        "quicksell": "البيع الفوري (Quick Sell) ⚡",
    }
    lines = [
        f"🎁 **{gift_info['collection']} #{gift_info['number']}** — {labels.get(mode, mode)}",
        "🏪 **المصدر:** MRKT",
        f"⚡ **سعر Quick Sell:** `{res['quick_sell_ton']:.2f} TON`" if res.get("quick_sell_ton") is not None else "⚡ **سعر Quick Sell:** غير متاح حالياً",
    ]
    if res.get("floor_ton") is not None:
        lines.append(f"📉 **أقل سعر معروض (Floor):** `{res['floor_ton']:.2f} TON`")

    await callback.message.answer("\n".join(lines), parse_mode="Markdown")


# ================= الواجهة الرئيسية وأوامر المساعدة والإدارة =================
WELCOME_TEXT = (
    "✨ **أهلاً بك في بوت مقتنيات وأسعار تليجرام** ✨\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "💱 **حاسبة الصرف والعملات:**\n"
    "• `صرف 100 دولار` · `صرف 1 جرام` · `صرف 5000 نجوم`\n"
    "• اختصارات سريعة: `1as` · `1m` · `1g` · `1s`\n"
    "• `سحب 5000 نجوم` — حساب صافي السحب\n\n"
    "🎁 **تحليل الهدايا والأسعار:**\n"
    "• أرسل أي رابط هدية `t.me/nft/...` للتحليل والفلور والكويك\n"
    "• `كويك + الرابط` (أو عدة روابط) — البيع الفوري من MRKT\n"
    "• الأسواق: MRKT · Portals · Getgems · Fragment · سوق تليجرام · Tonnel\n\n"
    "⚙️ **أوامر المالك:** `/admin` · `/setmrkt`"
)


@router.message(Command("start", "help"))
async def cmd_start(message: types.Message):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💱 أمثلة الصرف", callback_data="menu:exchange"),
                InlineKeyboardButton(text="🏪 قائمة الأسواق", callback_data="menu:markets"),
            ],
            [InlineKeyboardButton(text="📋 كل الأوامر", callback_data="menu:commands")],
        ]
    )
    await message.answer(WELCOME_TEXT, parse_mode="Markdown", reply_markup=kb)


@router.callback_query(F.data.startswith("menu:"))
async def handle_menu_callbacks(callback: types.CallbackQuery):
    section = callback.data.split(":", 1)[1]
    if section == "exchange":
        text = (
            "💱 **حاسبة الصرف والاختصارات**\n"
            "اكتب مباشرة في المحادثة:\n"
            "• `صرف 100 دولار`\n"
            "• `صرف 1 جرام`\n"
            "• `صرف 5000 نجوم`\n"
            "• `سحب 5000 نجوم`\n"
            "• أو اكتب الاختصار: `1g` / `10s` / `1as` / `1m`"
        )
    elif section == "markets":
        text = (
            "🏪 **أسواق مقتنيات تليجرام**\n"
            "• **MRKT:** بيع فوري (Quick Sell) وأعلى سيولة\n"
            "• **Portals:** تداول بـ TON / Stars واسترداد نقدي\n"
            "• **Getgems:** رسوم 1% ومزادات وبيع بالحزم\n"
            "• **Fragment:** المنصة الرسمية لتليجرام\n"
            "• **سوق تليجرام:** مدمج بالتطبيق بالنجوم والجرام\n"
            "• **Tonnel:** مزادات وتداول هدايا وملصقات"
        )
    else:
        text = WELCOME_TEXT

    await callback.message.edit_text(
        text,
        parse_mode="Markdown",
        reply_markup=callback.message.reply_markup,
    )
    await callback.answer()


@router.message(Command("admin"))
async def cmd_admin_panel(message: types.Message):
    if not is_owner(message.from_user.id):
        await message.answer("⛔ هذه اللوحة خاصة بصاحب البوت فقط.")
        return
    admins = get_bot_admins()
    token_set = "✅ مضبوط" if get_setting("MRKT_TOKEN") else "❌ غير مضبوط"
    await message.answer(
        "👑 **لوحة الأدمن الخاصة بك**\n\n"
        f"• المشرفون المرفوعون: `{len(admins)}`\n"
        f"• توكن MRKT: {token_set}\n"
        "• لتحديث التوكن: `/setmrkt <التوكن>`\n"
        "• لرفع مشرف: `/addadmin <ID>` | للإزالة: `/deladmin <ID>`",
        parse_mode="Markdown",
    )


@router.message(Command("addadmin"))
async def cmd_add_admin(message: types.Message):
    if not is_owner(message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) > 1 and parts[1].isdigit():
        add_bot_admin(int(parts[1]))
        await message.answer(f"✅ تم رفع `{parts[1]}` كمشرف.", parse_mode="Markdown")


@router.message(Command("deladmin"))
async def cmd_del_admin(message: types.Message):
    if not is_owner(message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) > 1 and parts[1].isdigit():
        remove_bot_admin(int(parts[1]))
        await message.answer(f"🗑️ تمت إزالة `{parts[1]}` من الإشراف.", parse_mode="Markdown")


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
    await message.answer("✅ تم حفظ توكن MRKT بنجاح.")


# ================= خادم الويب والتشغيل الآمن على Render =================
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
    logging.info(f"Web server listening on port {port}")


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
            logging.error(f"إعادة محاولة الاتصال بعد خطأ مؤقت: {e}")
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
