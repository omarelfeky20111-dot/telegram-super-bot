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

cursor.execute("""
CREATE TABLE IF NOT EXISTS bot_admins (
    user_id INTEGER PRIMARY KEY
)
""")
cursor.execute("""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
)
""")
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


def get_mrkt_token() -> str:
    cursor.execute("SELECT value FROM settings WHERE key = 'MRKT_TOKEN'")
    row = cursor.fetchone()
    if row and row[0]:
        return row[0].strip()
    return os.getenv("MRKT_TOKEN", "").strip()


def set_mrkt_token(token: str) -> None:
    cursor.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('MRKT_TOKEN', ?)",
        (token.strip(),),
    )
    conn.commit()


# ================= استخراج بيانات الهدية من t.me/nft/ =================
GIFT_LINK_PATTERN = re.compile(
    r"(?:https?://)?t\.me/nft/([A-Za-z0-9_]+)-(\d+)",
    re.IGNORECASE,
)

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
        async with aiohttp.ClientSession(
            headers={"User-Agent": "Mozilla/5.0"}
        ) as session:
            async with session.get(url, timeout=10) as resp:
                if resp.status != 200:
                    return data
                html = await resp.text()

        soup = BeautifulSoup(html, "html.parser")

        for row in soup.find_all(["tr", "div", "p"]):
            text = " ".join(unescape(row.get_text(" ")).split())
            lower = text.lower()
            if "model" in lower and not data["model"]:
                parts = text.split(":", 1)
                if len(parts) == 2:
                    data["model"] = parts[1].strip()
            elif "backdrop" in lower and not data["backdrop"]:
                parts = text.split(":", 1)
                if len(parts) == 2:
                    data["backdrop"] = parts[1].strip()
            elif "symbol" in lower and not data["symbol"]:
                parts = text.split(":", 1)
                if len(parts) == 2:
                    data["symbol"] = parts[1].strip()

        if not data["model"] or not data["backdrop"]:
            og_desc = soup.find("meta", property="og:description")
            if og_desc and og_desc.get("content"):
                desc = unescape(og_desc["content"])
                m_model = re.search(r"Model:\s*([^,\n]+)", desc, re.I)
                m_back = re.search(r"Backdrop:\s*([^,\n]+)", desc, re.I)
                m_sym = re.search(r"Symbol:\s*([^,\n]+)", desc, re.I)
                if m_model and not data["model"]:
                    data["model"] = m_model.group(1).strip()
                if m_back and not data["backdrop"]:
                    data["backdrop"] = m_back.group(1).strip()
                if m_sym and not data["symbol"]:
                    data["symbol"] = m_sym.group(1).strip()

    except Exception as e:
        logging.warning(f"تعذر قراءة سمات الهدية {slug}-{num}: {e}")

    return data


# ================= جلب أسعار Quick Sell و Floor من MRKT =================
async def query_mrkt_gifts(gift_info: dict, mode: str) -> dict:
    token = get_mrkt_token()
    if not token:
        return {
            "error": (
                "لم يتم ضبط توكن MRKT بعد.\n"
                "استخدم الأمر `/setmrkt <التوكن>` من حساب المالك."
            )
        }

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
                        return {
                            "error": "انتهت صلاحية توكن MRKT (401). حدّثه عبر `/setmrkt <التوكن>`."
                        }
                    if resp.status == 404:
                        continue
                    if resp.status != 200:
                        return {
                            "error": f"تعذر جلب البيانات من MRKT (رمز الحالة: {resp.status})."
                        }

                    data = await resp.json()
                    items = (
                        data
                        if isinstance(data, list)
                        else data.get("gifts")
                        or data.get("items")
                        or data.get("data")
                        or []
                    )

                    quick_sell_raw = None
                    floor_raw = None

                    if isinstance(data, dict):
                        quick_sell_raw = (
                            data.get("quickSellPrice")
                            or data.get("quick_sell_price")
                            or data.get("instantSellPrice")
                        )

                    if items and isinstance(items, list):
                        first = items[0]
                        if not quick_sell_raw:
                            quick_sell_raw = (
                                first.get("quickSellPrice")
                                or first.get("quick_sell_price")
                                or first.get("instantSellPrice")
                            )
                        floor_raw = (
                            first.get("salePrice")
                            or first.get("price")
                            or first.get("floorPrice")
                        )

                    def to_ton(val):
                        if val is None:
                            return None
                        num_val = float(val)
                        return num_val / 1e9 if num_val > 100000 else num_val

                    return {
                        "quick_sell_ton": to_ton(quick_sell_raw),
                        "floor_ton": to_ton(floor_raw),
                        "count": len(items) if isinstance(items, list) else 0,
                    }
            except Exception as e:
                logging.error(f"خطأ في الاتصال بـ MRKT ({endpoint}): {e}")

    return {"error": "تعذر الوصول إلى نقطة البيع في MRKT حالياً."}


# ================= لوحات الأزرار =================
def build_gift_keyboard(cache_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="نفس النموذج والخلفية 🎨🧬",
                    callback_data=f"mrkt:both:{cache_key}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="نفس الخلفية فقط 🎨",
                    callback_data=f"mrkt:backdrop:{cache_key}",
                ),
                InlineKeyboardButton(
                    text="نفس النموذج فقط 🧬",
                    callback_data=f"mrkt:model:{cache_key}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="⚡ كويك هديتي (Quick Sell)",
                    callback_data=f"mrkt:quicksell:{cache_key}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ إغلاق",
                    callback_data=f"mrkt:close:{cache_key}",
                )
            ],
        ]
    )


def build_owner_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ رفع مشرف",
                    callback_data="owner:add_admin",
                ),
                InlineKeyboardButton(
                    text="➖ إزالة مشرف",
                    callback_data="owner:remove_admin",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📋 قائمة المشرفين",
                    callback_data="owner:list_admins",
                ),
                InlineKeyboardButton(
                    text="🔑 حالة توكن MRKT",
                    callback_data="owner:token_status",
                ),
            ],
        ]
    )


# ================= أوامر المالك ولوحة الأدمن =================
@router.message(Command("start"))
async def cmd_start(message: types.Message):
    role_text = (
        "مالك البوت 👑"
        if is_owner(message.from_user.id)
        else ("مشرف في البوت 🛡️" if is_bot_admin(message.from_user.id) else "مستخدم")
    )
    await message.answer(
        f"أهلاً بك ({role_text})!\n\n"
        "أرسل رابط هدية من تليجرام بصيغة:\n"
        "`https://t.me/nft/GiftName-123`\n\n"
        "وسأعرض لك تفاصيل الهدية وأجلب لك سعر **Quick Sell** والفلور من متجر **MRKT**.",
        parse_mode="Markdown",
    )


@router.message(Command("admin"))
async def cmd_admin_panel(message: types.Message):
    if not is_owner(message.from_user.id):
        await message.answer("⛔ هذه اللوحة خاصة بصاحب البوت فقط.")
        return

    admins = get_bot_admins()
    token_set = "✅ مضبوط" if get_mrkt_token() else "❌ غير مضبوط"
    await message.answer(
        "👑 **لوحة الأدمن الخاصة بك**\n\n"
        f"• عدد المشرفين المرفوعين: `{len(admins)}`\n"
        f"• حالة توكن MRKT: {token_set}\n"
        "• لتحديث التوكن: `/setmrkt <التوكن>`",
        parse_mode="Markdown",
        reply_markup=build_owner_keyboard(),
    )


@router.message(Command("addadmin"))
async def cmd_add_admin(message: types.Message):
    if not is_owner(message.from_user.id):
        return

    target_id = None
    if message.reply_to_message and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
    else:
        parts = message.text.split()
        if len(parts) > 1 and parts[1].isdigit():
            target_id = int(parts[1])

    if not target_id:
        await message.answer(
            "اكتب `/addadmin 123456789` أو رد على رسالة الشخص بالأمر `/addadmin`.",
            parse_mode="Markdown",
        )
        return

    if add_bot_admin(target_id):
        await message.answer(f"✅ تم رفع المستخدم `{target_id}` كمشرف في البوت.", parse_mode="Markdown")
    else:
        await message.answer("هذا المستخدم هو المالك بالفعل.")


@router.message(Command("deladmin"))
async def cmd_del_admin(message: types.Message):
    if not is_owner(message.from_user.id):
        return

    target_id = None
    if message.reply_to_message and message.reply_to_message.from_user:
        target_id = message.reply_to_message.from_user.id
    else:
        parts = message.text.split()
        if len(parts) > 1 and parts[1].isdigit():
            target_id = int(parts[1])

    if not target_id:
        await message.answer(
            "اكتب `/deladmin 123456789` أو رد على رسالة الشخص بالأمر `/deladmin`.",
            parse_mode="Markdown",
        )
        return

    remove_bot_admin(target_id)
    await message.answer(f"🗑️ تمت إزالة صلاحية الإشراف عن `{target_id}`.", parse_mode="Markdown")


@router.message(Command("setmrkt"))
async def cmd_set_mrkt(message: types.Message):
    if not is_owner(message.from_user.id):
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer(
            "الاستخدام الصحيح:\n`/setmrkt <Authorization_Token>`",
            parse_mode="Markdown",
        )
        return

    set_mrkt_token(parts[1].strip())
    try:
        await message.delete()
    except Exception:
        pass

    await message.answer("✅ تم حفظ توكن MRKT بنجاح في قاعدة البيانات.")


@router.callback_query(F.data.startswith("owner:"))
async def handle_owner_callbacks(callback: types.CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("⛔ هذا القسم مخصص للمالك فقط.", show_alert=True)
        return

    action = callback.data.split(":", 1)[1]

    if action == "add_admin":
        await callback.message.edit_text(
            "➕ **رفع مشرف جديد**\n\n"
            "أرسل: `/addadmin USER_ID`\n"
            "أو رد على رسالة الشخص المراد رفعه بالأمر `/addadmin`.",
            parse_mode="Markdown",
            reply_markup=build_owner_keyboard(),
        )
    elif action == "remove_admin":
        admins = get_bot_admins()
        if not admins:
            await callback.answer("لا يوجد مشرفون مرفوعون حالياً.", show_alert=True)
            return
        buttons = [
            [InlineKeyboardButton(text=f"❌ إزالة {uid}", callback_data=f"owner:del_uid:{uid}")]
            for uid in admins
        ]
        buttons.append([InlineKeyboardButton(text="⬅️ رجوع", callback_data="owner:back")])
        await callback.message.edit_text(
            "اختر المشرف لإزالة صلاحيته:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )
    elif action.startswith("del_uid:"):
        uid = int(action.split(":", 1)[1])
        remove_bot_admin(uid)
        await callback.answer(f"تمت إزالة {uid}", show_alert=True)
        admins = get_bot_admins()
        if not admins:
            await callback.message.edit_text(
                "تمت الإزالة ولا يوجد مشرفون متبقون.",
                reply_markup=build_owner_keyboard(),
            )
        else:
            buttons = [
                [InlineKeyboardButton(text=f"❌ إزالة {u}", callback_data=f"owner:del_uid:{u}")]
                for u in admins
            ]
            buttons.append([InlineKeyboardButton(text="⬅️ رجوع", callback_data="owner:back")])
            await callback.message.edit_text(
                "اختر المشرف لإزالة صلاحيته:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            )
    elif action == "list_admins":
        admins = get_bot_admins()
        text = (
            "📋 **قائمة المشرفين:**\n" + "\n".join(f"• `{u}`" for u in admins)
            if admins
            else "لا يوجد مشرفون مرفوعون حالياً."
        )
        await callback.message.edit_text(text, parse_mode="Markdown", reply_markup=build_owner_keyboard())
    elif action == "token_status":
        token = get_mrkt_token()
        status = f"✅ مضبوط (`{token[:12]}...`)" if token else "❌ غير مضبوط"
        await callback.message.edit_text(
            f"🔑 **حالة توكن MRKT:** {status}\n\nلتحديثه أرسل:\n`/setmrkt <التوكن>`",
            parse_mode="Markdown",
            reply_markup=build_owner_keyboard(),
        )
    elif action == "back":
        admins = get_bot_admins()
        token_set = "✅ مضبوط" if get_mrkt_token() else "❌ غير مضبوط"
        await callback.message.edit_text(
            "👑 **لوحة الأدمن الخاصة بك**\n\n"
            f"• عدد المشرفين المرفوعين: `{len(admins)}`\n"
            f"• حالة توكن MRKT: {token_set}",
            parse_mode="Markdown",
            reply_markup=build_owner_keyboard(),
        )

    await callback.answer()


# ================= معالج روابط الهدايا فقط (t.me/nft/...) =================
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

    lines.append("\n🔍 اختر ماذا أجلب لك من ماركت **MRKT** الآن:")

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

    await callback.answer("⏳ جاري جلب البيانات من MRKT...")
    res = await query_mrkt_gifts(gift_info, mode)

    if "error" in res:
        await callback.message.answer(f"⚠️ {res['error']}", parse_mode="Markdown")
        return

    mode_labels = {
        "both": "نفس النموذج والخلفية 🎨🧬",
        "backdrop": "نفس الخلفية فقط 🎨",
        "model": "نفس النموذج فقط 🧬",
        "quicksell": "كويك هديتي (Quick Sell) ⚡",
    }

    lines = [
        f"🎁 **{gift_info['collection']} #{gift_info['number']}** — {mode_labels.get(mode, mode)}",
        "🏪 **المتجر:** MRKT",
    ]

    if res.get("quick_sell_ton") is not None:
        lines.append(f"⚡ **سعر Quick Sell:** `{res['quick_sell_ton']:.2f} TON`")
    else:
        lines.append("⚡ **سعر Quick Sell:** غير متاح حالياً")

    if res.get("floor_ton") is not None:
        lines.append(f"📉 **أقل سعر معروض (Floor):** `{res['floor_ton']:.2f} TON`")

    await callback.message.answer("\n".join(lines), parse_mode="Markdown")


# ================= خادم الويب وتشغيل البوت باستقرار =================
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


async def run_bot_polling():
    while True:
        try:
            logging.info("البوت يعمل الآن بنجاح...")
            await dp.start_polling(bot, handle_signals=False)
            break
        except asyncio.CancelledError:
            break
        except Exception as e:
            logging.error(f"انقطع اتصال Polling مؤقتاً: {e} — إعادة المحاولة خلال 5 ثوانٍ...")
            await asyncio.sleep(5)


async def main():
    await start_web_server()
    await run_bot_polling()


if __name__ == "__main__":
    asyncio.run(main())
