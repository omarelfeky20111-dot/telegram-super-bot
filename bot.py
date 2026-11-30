import asyncio
import logging
import os
import re
import aiohttp
from aiohttp import web
from bs4 import BeautifulSoup
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ChatPermissions

API_TOKEN = "9278625445:AAGeNwJgf9WYAJmq-voRkGlwz3QPJHWwFqk"
BOT_OWNER_ID = 570771969

logging.basicConfig(level=logging.INFO)
bot = Bot(token=API_TOKEN)
dp = Dispatcher()

group_settings = {}
group_admins = {}


def get_group_config(chat_id):
    if chat_id not in group_settings:
        group_settings[chat_id] = {
            "lock_links": True,
            "lock_forwards": False,
            "anti_spam": True,
        }
    if chat_id not in group_admins:
        group_admins[chat_id] = set()
    return group_settings[chat_id]


async def get_crypto_price(coin_id="the-open-network", amount=1.0):
    url = f"https://api.coingecko.com/api/v3/simple/price?ids={coin_id}&vs_currencies=usd,sar"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status == 200:
                data = await resp.json()
                if coin_id in data:
                    usd = data[coin_id]["usd"] * amount
                    sar = data[coin_id]["sar"] * amount
                    return usd, sar
    return None, None


async def check_collectible_price(link_or_user: str):
    clean = link_or_user.replace("https://t.me/", "").replace("@", "").strip()
    url = f"https://fragment.com/username/{clean}"
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            if resp.status == 200:
                html = await resp.text()
                soup = BeautifulSoup(html, "html.parser")
                price_tag = soup.find("div", class_="table-cell-value tm-value icon-before icon-ton")
                status_tag = soup.find("span", class_="tm-section-header-status")
                price = price_tag.text.strip() if price_tag else "غير معروض للبيع حالياً"
                status = status_tag.text.strip() if status_tag else "مملوك / غير متاح"
                return (
                    f"🏷 **المقتنى:** `@{clean}`\n"
                    f"📊 **الحالة:** {status}\n"
                    f"💎 **أقل سعر / كويك سيل:** `{price} TON`"
                )
    return "❌ تعذر جلب بيانات المقتنى، تأكد من صحة الرابط أو اليوزر."


@dp.message(Command("start"), F.chat.type == "private")
async def start_private(message: types.Message):
    me = await bot.get_me()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💎 سعر TON الآن", callback_data="price_ton"),
                InlineKeyboardButton(text="₿ سعر Bitcoin الآن", callback_data="price_btc"),
            ],
            [InlineKeyboardButton(text="🏷 تسعير مقتنى (Quick Sell)", callback_data="ask_collectible")],
            [InlineKeyboardButton(text="🛡 أضفني لحماية مجموعتك", url=f"https://t.me/{me.username}?startgroup=true")],
        ]
    )
    await message.answer(
        "أهلاً بك في البوت الشامل!\n\n"
        "• لمعرفة سعر أي كمية: اكتب مثلاً `10 ton`\n"
        "• لتسعير يوزر أو رابط مقتنى: أرسل الرابط مباشرة هنا.\n"
        "• لحماية قروبك: ارفعني مشرفاً في المجموعة.",
        reply_markup=kb,
        parse_mode="Markdown",
    )


@dp.callback_query(F.data.startswith("price_"))
async def cb_price(callback: types.CallbackQuery):
    coin = "the-open-network" if callback.data == "price_ton" else "bitcoin"
    name = "TON" if coin == "the-open-network" else "Bitcoin"
    usd, sar = await get_crypto_price(coin, 1)
    if usd:
        await callback.message.answer(
            f"💰 **سعر 1 {name} الآن:**\n🇺🇸 `{usd:,.2f} USD`\n🇸🇦 `{sar:,.2f} SAR`",
            parse_mode="Markdown",
        )
    await callback.answer()


@dp.callback_query(F.data == "ask_collectible")
async def cb_collectible(callback: types.CallbackQuery):
    await callback.message.answer("أرسل الآن يوزر المقتنى (مثال: `@vip`) أو رابط الهدية لفحص سعره:")
    await callback.answer()


async def is_admin(message: types.Message) -> bool:
    if message.from_user.id == BOT_OWNER_ID:
        return True
    chat_admins = await bot.get_chat_administrators(message.chat.id)
    tg_admin_ids = [admin.user.id for admin in chat_admins]
    return message.from_user.id in tg_admin_ids or message.from_user.id in group_admins.get(message.chat.id, set())


@dp.message(F.chat.type.in_({"group", "supergroup"}))
async def group_handler(message: types.Message):
    chat_id = message.chat.id
    config = get_group_config(chat_id)
    text = message.text or message.caption or ""
    user_is_admin = await is_admin(message)

    if not user_is_admin:
        if len(text) > 2500:
            await message.delete()
            return
        if config["lock_links"] and re.search(r"(https?://|t\.me/|www\.)", text, re.IGNORECASE):
            await message.delete()
            await message.answer(
                f"⚠️ عذراً {message.from_user.mention_html()}، الروابط ممنوعة هنا!",
                parse_mode="HTML",
            )
            return
        if config["lock_forwards"] and message.forward_date:
            await message.delete()
            return

    if user_is_admin:
        if text == "قفل الروابط":
            config["lock_links"] = True
            await message.reply("🔒 تم قفل الروابط بنجاح.")
        elif text == "فتح الروابط":
            config["lock_links"] = False
            await message.reply("🔓 تم فتح الروابط.")
        elif text == "قفل التوجيه":
            config["lock_forwards"] = True
            await message.reply("🔒 تم قفل التوجيه بنجاح.")
        elif text == "فتح التوجيه":
            config["lock_forwards"] = False
            await message.reply("🔓 تم فتح التوجيه.")
        elif text == "رفع مشرف" and message.reply_to_message:
            target_id = message.reply_to_message.from_user.id
            group_admins[chat_id].add(target_id)
            await message.reply("✅ تم رفع العضو مشرفاً في البوت.")
        elif text == "كتم" and message.reply_to_message:
            target_id = message.reply_to_message.from_user.id
            await bot.restrict_chat_member(
                chat_id, target_id, permissions=ChatPermissions(can_send_messages=False)
            )
            await message.reply("🔇 تم كتم العضو بنجاح.")

    await handle_queries(message, text)


@dp.message(F.chat.type == "private")
async def private_text_handler(message: types.Message):
    await handle_queries(message, message.text or "")


async def handle_queries(message: types.Message, text: str):
    ton_match = re.match(r"^(\d+(?:\.\d+)?)\s*ton$", text.strip(), re.IGNORECASE)
    if ton_match or text.strip() in ["سعر تون", "ton"]:
        amount = float(ton_match.group(1)) if ton_match else 1.0
        usd, sar = await get_crypto_price("the-open-network", amount)
        if usd:
            await message.reply(
                f"💎 **قيمة {amount:g} TON:**\n🇺🇸 `{usd:,.2f} USD`\n🇸🇦 `{sar:,.2f} SAR`",
                parse_mode="Markdown",
            )
    elif text.startswith("تسعير ") or (
        message.chat.type == "private" and (text.startswith("@") or "t.me/" in text)
    ):
        target = text.replace("تسعير ", "").strip()
        wait_msg = await message.reply("⏳ جاري فحص سعر المقتنى...")
        result = await check_collectible_price(target)
        await wait_msg.edit_text(result, parse_mode="Markdown")


async def main():
    print("البوت يعمل الآن بنجاح...")
    await dp.start_polling(bot)


async def health_check(request):
    return web.Response(text="Bot is running!")


async def start_web_server():
    port = int(os.getenv("PORT", 8080))
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main():
    await start_web_server()
    print("البوت يعمل الآن بنجاح...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
