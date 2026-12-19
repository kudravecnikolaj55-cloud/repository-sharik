import os
import io
import asyncio
import logging
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from google import genai
from google.genai import types as genai_types

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

ai_client = genai.Client(api_key=GEMINI_API_KEY)
bot = Bot(token=TELEGRAM_TOKEN)
dp = Dispatcher()

# Хранилище выбранных продуктов: {user_id: set()}
user_products = {}

# Категории продуктов
CATEGORIES = {
    "meat": ("🥩 Мясо и птица", ["Курица", "Фарш", "Свинина", "Говядина", "Сосиски", "Рыба"]),
    "veg": ("🥦 Овощи", ["Картошка", "Морковь", "Лук", "Помидоры", "Огурцы", "Капуста", "Чеснок"]),
    "dairy": ("🧀 Молочка и яйца", ["Яйца", "Сыр", "Молоко", "Сметана", "Творог", "Масло"]),
    "grains": ("🍝 Крупы и база", ["Макароны", "Рис", "Гречка", "Мука", "Хлеб", "Фасоль"])
}

SYSTEM_PROMPT = """
Ты — опытный шеф-повар. Пользователь пришлет список продуктов (текстом или голосовым сообщением).

ВАЖНОЕ ПРАВИЛО ПОНИМАНИЯ:
Пользователь может писать с грубыми опечатками, пропущенными буквами или недописанными словами (например: "маркивка" = морковь, "кртшка" = картошка, "макар" = макароны, "кур" = курица). В голосовом сообщении могут быть оговорки.
Твоя задача:
1. Расшифруй все слова в реальные продукты. В начале ответа одной строкой напиши: «Понял так: [список расшифрованных продуктов]».
2. Предложи 2–3 реалистичных и вкусных рецепта из этих продуктов.
3. Базовые вещи (соль, перец, вода, растительное масло) считай доступными по умолчанию.
4. Пиши кратко, структурированно и с эмодзи. Не используй символы # и ** (markdown), выделяй названия заглавными буквами или эмодзи.
"""

def get_main_keyboard(user_id: int) -> InlineKeyboardMarkup:
    selected = user_products.get(user_id, set())
    buttons = [
        [
            InlineKeyboardButton(text="🥩 Мясо и птица", callback_data="cat:meat"),
            InlineKeyboardButton(text="🥦 Овощи", callback_data="cat:veg")
        ],
        [
            InlineKeyboardButton(text="🧀 Молочка и яйца", callback_data="cat:dairy"),
            InlineKeyboardButton(text="🍝 Крупы и база", callback_data="cat:grains")
        ]
    ]
    if selected:
        buttons.append([
            InlineKeyboardButton(text="🗑 Очистить", callback_data="clear"),
            InlineKeyboardButton(text="🍳 Придумать рецепт", callback_data="cook")
        ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_category_keyboard(user_id: int, cat_key: str) -> InlineKeyboardMarkup:
    selected = user_products.get(user_id, set())
    _, items = CATEGORIES[cat_key]
    buttons = []
    row = []

    for item in items:
        text = f"✅ {item}" if item in selected else item
        row.append(InlineKeyboardButton(text=text, callback_data=f"toggle:{cat_key}:{item}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    buttons.append([InlineKeyboardButton(text="⬅️ Назад к категориям", callback_data="back")])
    if selected:
        buttons.append([InlineKeyboardButton(text="🍳 Придумать рецепт", callback_data="cook")])

    return InlineKeyboardMarkup(inline_keyboard=buttons)

def format_status_text(user_id: int) -> str:
    selected = user_products.get(user_id, set())
    if not selected:
        return (
            "Выбери продукты по категориям ниже, напиши текстом или надиктуй голосом! 🎙\n\n"
            "💡 Можно писать с ошибками или сокращать слова (например: «маркивка, кртшка, кур») — я всё пойму."
        )
    items_str = ", ".join(sorted(selected))
    return (
        f"🛒 Выбрано: {items_str}\n\n"
        "Жми «Придумать рецепт» или добавь еще продукты (кнопками, текстом или голосом)."
    )

async def generate_recipes(message: types.Message, text_input: str = None, audio_bytes: bytes = None):
    wait_msg = await message.answer("Изучаю продукты и подбираю рецепты... 👨‍🍳")
    try:
        contents = []
        if audio_bytes:
            contents.append(
                genai_types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg")
            )
            prompt = "Прослушай голосовое сообщение со списком продуктов."
            if text_input:
                prompt += f" Также пользователь ранее выбрал кнопками: {text_input}."
            contents.append(prompt)
        else:
            contents.append(f"Продукты пользователя: {text_input}")

        response = ai_client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=contents,
            config=genai_types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.7,
            )
        )
        await wait_msg.edit_text(response.text)
    except Exception as e:
        logging.error(f"Ошибка Gemini: {e}")
        await wait_msg.edit_text("Не удалось составить рецепт. Попробуй еще раз.")

# --- Обработчики бота ---

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    user_products[user_id] = set()
    await message.answer(
        format_status_text(user_id),
        reply_markup=get_main_keyboard(user_id)
    )

@dp.callback_query(F.data.startswith("cat:"))
async def open_category(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    cat_key = callback.data.split(":")[1]
    cat_name = CATEGORIES[cat_key][0]
    await callback.message.edit_text(
        f"{format_status_text(user_id)}\n\nКатегория: {cat_name}",
        reply_markup=get_category_keyboard(user_id, cat_key)
    )
    await callback.answer()

@dp.callback_query(F.data == "back")
async def back_to_main(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    await callback.message.edit_text(
        format_status_text(user_id),
        reply_markup=get_main_keyboard(user_id)
    )
    await callback.answer()

@dp.callback_query(F.data.startswith("toggle:"))
async def toggle_product(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    _, cat_key, item = callback.data.split(":")
    
    user_products.setdefault(user_id, set())
    if item in user_products[user_id]:
        user_products[user_id].remove(item)
    else:
        user_products[user_id].add(item)

    cat_name = CATEGORIES[cat_key][0]
    await callback.message.edit_text(
        f"{format_status_text(user_id)}\n\nКатегория: {cat_name}",
        reply_markup=get_category_keyboard(user_id, cat_key)
    )
    await callback.answer()

@dp.callback_query(F.data == "clear")
async def clear_products(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    user_products[user_id] = set()
    await callback.message.edit_text(
        format_status_text(user_id),
        reply_markup=get_main_keyboard(user_id)
    )
    await callback.answer("Список очищен")

@dp.callback_query(F.data == "cook")
async def cook_from_buttons(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    selected = user_products.get(user_id, set())
    if not selected:
        await callback.answer("Сначала выбери продукты!", show_alert=True)
        return
    await callback.answer()
    await generate_recipes(callback.message, text_input=", ".join(selected))

# Текстовый ввод
@dp.message(F.text)
async def handle_text(message: types.Message):
    user_id = message.from_user.id
    selected = user_products.get(user_id, set())
    combined = f"{', '.join(selected)}, {message.text}" if selected else message.text
    await generate_recipes(message, text_input=combined)

# Голосовой ввод
@dp.message(F.voice)
async def handle_voice(message: types.Message):
    user_id = message.from_user.id
    selected = user_products.get(user_id, set())
    
    # Скачиваем голосовое в память
    file_io = io.BytesIO()
    await bot.download(message.voice, destination=file_io)
    audio_bytes = file_io.getvalue()

    selected_str = ", ".join(selected) if selected else None
    await generate_recipes(message, text_input=selected_str, audio_bytes=audio_bytes)

# --- Мини веб-сервер для бесплатного хостинга ---
async def health_check(request):
    return web.Response(text="Bot is running!")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 8080))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

async def main():
    logging.basicConfig(level=logging.INFO)
    await start_web_server()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
