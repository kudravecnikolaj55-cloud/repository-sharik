import os
import io
import json
import asyncio
import logging
from datetime import datetime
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

# Состояния пользователей
user_products = {}
user_choices = {}
user_active_recipe = {}
user_waiting_portions = set()
daily_protein_cache = {}

CATEGORIES = {
    "meat": ("🥩 Мясо и птица", ["Курица", "Фарш", "Свинина", "Говядина", "Сосиски", "Рыба"]),
    "veg": ("🥦 Овощи", ["Картошка", "Морковь", "Лук", "Помидоры", "Огурцы", "Капуста", "Чеснок"]),
    "dairy": ("🧀 Молочка и яйца", ["Яйца", "Сыр", "Молоко", "Сметана", "Творог", "Масло"]),
    "grains": ("🍝 Крупы и база", ["Макароны", "Рис", "Гречка", "Мука", "Хлеб", "Фасоль"])
}

LIST_SYSTEM_PROMPT = """
Ты — профессиональный шеф-повар и нутрициолог. Пользователь пришлет продукты (текстом с возможными опечатками вроде "маркивка" = морковь, "кртшка" = картошка, голосом или фотографией).

Твоя задача — предложить ровно 3 РАЗНЫХ подходящих блюда на выбор и для КАЖДОГО сразу посчитать КБЖУ на 100 г.
Верни ответ СТРОГО в формате JSON без markdown-оберток (без ```json), следующей структуры:
{
  "understood": "список расшифрованных продуктов через запятую",
  "recipes": [
    {
      "title": "Короткое название блюда (до 30 символов)",
      "summary": "Время: ~25 мин | КБЖУ на 100г: ~165 ккал (Б: 14г, Ж: 7г, У: 11г). Краткое описание блюда в 1 предложение."
    }
  ]
}
"""

PROTEIN_LIST_PROMPT = """
Ты — шеф-повар спортивного питания и нутрициолог. Придумай ровно 3 РАЗНЫХ высокобелковых блюда (около 28-35 г белка на 100 г готового блюда: из куриного филе, индейки, говядины, тунца, рыбы, креветок, яичных белков, творога, греческого йогурта).

Верни ответ СТРОГО в формате JSON без markdown-оберток:
{
  "understood": "Высокобелковое меню (~30 г белка на 100 г)",
  "recipes": [
    {
      "title": "Короткое название блюда (до 30 символов)",
      "summary": "Время: ~25 мин | КБЖУ на 100г: ~150 ккал (Б: 30г, Ж: 3г, У: 2г). Краткое описание блюда в 1 предложение."
    }
  ]
}
"""

DETAIL_SYSTEM_PROMPT = """
Ты — профессиональный шеф-повар и нутрициолог. Пользователь выбрал одно конкретное блюдо и указал нужное количество порций.

Распиши ПОДРОБНЫЙ рецепт этого блюда строго под указанное количество порций (это касается ЛЮБЫХ блюд — как обычных домашних, так и белковых):
1. 🍽 НАЗВАНИЕ БЛЮДА (заглавными буквами) — на [N] порц. (укажи общее время приготовления).
2. 📊 ТОЧНОЕ КБЖУ БЛЮДА:
   - На 100 г готового блюда: Калории (ккал), Белки (г), Жиры (г), Углеводы (г).
   - На 1 порцию: Калории (ккал), Белки (г), Жиры (г), Углеводы (г).
   - На все [N] порц. целиком: Калории (ккал), Белки (г), Жиры (г), Углеводы (г).
3. 📝 ИНГРЕДИЕНТЫ НА [N] ПОРЦ.: пропорционально пересчитай все продукты (в граммах, миллилитрах, штуках, ложках) именно под это количество порций. Укажи также соль, перец, воду и масло.
4. 👨‍🍳 ПОШАГОВОЕ ПРИГОТОВЛЕНИЕ:
   - Как нарезать продукты (кубиками, соломкой, на терке).
   - Какой размер сковороды/кастрюли/формы взять под такой объем порций.
   - На каком огне жарить или тушить (сильный, средний, слабый) и сколько минут на каждом этапе.
   - Если блюдо в духовке — точную температуру (например, 180°C или 200°C), режим и время запекания.
5. 💡 СОВЕТ ШЕФА: полезная хитрость при готовке этого блюда.

Оформление: без символов # и ** (markdown), выделяй заголовки заглавными буквами и эмодзи, делай пустые строки между блоками.
"""

def get_main_keyboard(user_id: int) -> InlineKeyboardMarkup:
    selected = user_products.get(user_id, set())
    buttons = [
        [InlineKeyboardButton(text="📸 Фото холодильника", callback_data="photo_hint")],
        [InlineKeyboardButton(text="💪 Белковые рецепты дня (~30г/100г)", callback_data="protein:today")],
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
            InlineKeyboardButton(text="🍳 Подобрать блюда", callback_data="cook")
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
        buttons.append([InlineKeyboardButton(text="🍳 Подобрать блюда", callback_data="cook")])

    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_choices_keyboard(recipes: list, is_protein: bool = False) -> InlineKeyboardMarkup:
    nums = ["1️⃣", "2️⃣", "3️⃣"]
    buttons = []
    for idx, rec in enumerate(recipes[:3]):
        icon = nums[idx] if idx < len(nums) else "🍽"
        title = rec.get("title", f"Блюдо {idx + 1}")[:32]
        buttons.append([InlineKeyboardButton(text=f"{icon} Выбрать: {title}", callback_data=f"pick:{idx}")])
    if is_protein:
        buttons.append([InlineKeyboardButton(text="🔄 Другие белковые блюда", callback_data="protein:new")])
    buttons.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu_new")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_portions_keyboard(current_portions: int) -> InlineKeyboardMarkup:
    row = []
    for p in [1, 2, 3, 4, 5]:
        label = f"✅ {p} п." if p == current_portions else f"{p} п."
        row.append(InlineKeyboardButton(text=label, callback_data=f"portion:{p}"))
    return InlineKeyboardMarkup(inline_keyboard=[
        row,
        [InlineKeyboardButton(text="✏️ Ввести своё кол-во порций", callback_data="portion:custom")],
        [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu_new")]
    ])

def format_status_text(user_id: int) -> str:
    selected = user_products.get(user_id, set())
    if not selected:
        return (
            "Выбери продукты по категориям, сфоткай холодильник 📸, напиши текстом или надиктуй голосом 🎙\n\n"
            "💡 Понимаю слова с опечатками («маркивка, кртшка»), считаю КБЖУ для каждого блюда и пересчитываю рецепт на любое количество порций!"
        )
    items_str = ", ".join(sorted(selected))
    return (
        f"🛒 Выбрано: {items_str}\n\n"
        "Жми «Подобрать блюда» или добавь еще продукты (кнопками, фото, текстом или голосом)."
    )

async def send_long_text(wait_msg: types.Message, text: str, reply_markup: InlineKeyboardMarkup = None):
    max_len = 4000
    if len(text) <= max_len:
        await wait_msg.edit_text(text, reply_markup=reply_markup)
        return

    parts = []
    while text:
        if len(text) <= max_len:
            parts.append(text)
            break
        split_idx = text.rfind("\n\n", 0, max_len)
        if split_idx == -1:
            split_idx = text.rfind("\n", 0, max_len)
        if split_idx == -1:
            split_idx = max_len
        parts.append(text[:split_idx].strip())
        text = text[split_idx:].strip()

    await wait_msg.edit_text(parts[0])
    for i, part in enumerate(parts[1:], start=1):
        kb = reply_markup if i == len(parts) - 1 else None
        await wait_msg.answer(part, reply_markup=kb)

def parse_json_response(raw_text: str) -> dict:
    clean = raw_text.strip()
    if clean.startswith("```"):
        clean = clean.split("\n", 1)[1]
    if clean.endswith("```"):
        clean = clean.rsplit("```", 1)[0]
    return json.loads(clean.strip())

async def propose_dishes(
    message: types.Message,
    user_id: int,
    text_input: str = None,
    audio_bytes: bytes = None,
    image_bytes: bytes = None
):
    user_waiting_portions.discard(user_id)
    wait_msg = await message.answer("Изучаю продукты, считаю КБЖУ и подбираю 3 блюда на выбор... 👨‍🍳")
    try:
        contents = []
        if image_bytes:
            contents.append(genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"))
            prompt = "Определи продукты на фото и предложи 3 разных блюда с расчетом КБЖУ."
            if text_input:
                prompt += f" Дополнительно у пользователя есть: {text_input}."
            contents.append(prompt)
        elif audio_bytes:
            contents.append(genai_types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg"))
            prompt = "Прослушай голосовое со списком продуктов и предложи 3 разных блюда с расчетом КБЖУ."
            if text_input:
                prompt += f" Также выбрано кнопками: {text_input}."
            contents.append(prompt)
        else:
            contents.append(f"Продукты пользователя: {text_input}")

        response = ai_client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=contents,
            config=genai_types.GenerateContentConfig(
                system_instruction=LIST_SYSTEM_PROMPT,
                temperature=0.7,
            )
        )
        data = parse_json_response(response.text)
        understood = data.get("understood", text_input or "продукты с фото")
        recipes = data.get("recipes", [])

        for r in recipes:
            r["context"] = f"Доступные продукты: {understood}"
        user_choices[user_id] = recipes

        nums = ["1️⃣", "2️⃣", "3️⃣"]
        lines = [f"Понял так: {understood}\n\nВыбери ОДНО блюдо, чтобы я расписал подробный рецепт, КБЖУ и порции:\n"]
        for i, r in enumerate(recipes[:3]):
            lines.append(f"{nums[i]} {r['title'].upper()}\n{r['summary']}\n")

        await wait_msg.edit_text("\n".join(lines), reply_markup=get_choices_keyboard(recipes))
    except Exception as e:
        logging.error(f"Ошибка подбора блюд: {e}")
        await wait_msg.edit_text("Не удалось подобрать блюда. Попробуй еще раз.")

async def propose_protein_dishes(message: types.Message, user_id: int, force_new: bool = False):
    user_waiting_portions.discard(user_id)
    today_str = datetime.now().strftime("%Y-%m-%d")
    cache = daily_protein_cache.setdefault(user_id, {"date": "", "recipes": [], "history": []})

    if not force_new and cache["date"] == today_str and cache["recipes"]:
        recipes = cache["recipes"]
        user_choices[user_id] = recipes
        nums = ["1️⃣", "2️⃣", "3️⃣"]
        lines = [f"💪 БЕЛКОВЫЕ БЛЮДА НА {datetime.now().strftime('%d.%m.%Y')}\n\nВыбери ОДНО блюдо для подробного рецепта:\n"]
        for i, r in enumerate(recipes[:3]):
            lines.append(f"{nums[i]} {r['title'].upper()}\n{r['summary']}\n")
        await message.answer("\n".join(lines), reply_markup=get_choices_keyboard(recipes, is_protein=True))
        return

    wait_msg = await message.answer("Подбираю 3 свежих белковых блюда дня (~30г белка на 100г)... 💪👨‍🍳")
    try:
        avoid = f" Не повторяй эти блюда: {', '.join(cache['history'][-15:])}." if cache["history"] else ""
        prompt = f"Дата: {today_str}. Предложи 3 новых высокобелковых блюда с КБЖУ.{avoid}"

        response = ai_client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                system_instruction=PROTEIN_LIST_PROMPT,
                temperature=0.9,
            )
        )
        data = parse_json_response(response.text)
        recipes = data.get("recipes", [])
        for r in recipes:
            r["context"] = "Высокобелковое блюдо (~30г белка на 100г)"
            cache["history"].append(r["title"])

        cache["date"] = today_str
        cache["recipes"] = recipes
        user_choices[user_id] = recipes

        nums = ["1️⃣", "2️⃣", "3️⃣"]
        lines = [f"💪 БЕЛКОВЫЕ БЛЮДА НА {datetime.now().strftime('%d.%m.%Y')}\n\nВыбери ОДНО блюдо для подробного рецепта:\n"]
        for i, r in enumerate(recipes[:3]):
            lines.append(f"{nums[i]} {r['title'].upper()}\n{r['summary']}\n")

        await wait_msg.edit_text("\n".join(lines), reply_markup=get_choices_keyboard(recipes, is_protein=True))
    except Exception as e:
        logging.error(f"Ошибка белковых блюд: {e}")
        await wait_msg.edit_text("Не удалось подобрать белковые блюда. Попробуй нажать еще раз.")

async def render_detailed_recipe(target_message: types.Message, user_id: int, portions: int, edit_existing: bool = True):
    active = user_active_recipe.get(user_id)
    if not active:
        await target_message.answer("Сначала выбери блюдо из списка.")
        return

    active["portions"] = portions
    title = active["title"]
    context = active["context"]

    status_text = f"Готовлю подробный рецепт «{title}» ровно на {portions} порц. (пересчитываю граммовки и КБЖУ)... 👨‍🍳"
    if edit_existing:
        await target_message.edit_text(status_text)
        wait_msg = target_message
    else:
        wait_msg = await target_message.answer(status_text)

    try:
        prompt = (
            f"Выбранное блюдо: {title}.\n"
            f"Контекст: {context}.\n"
            f"Количество порций: {portions}.\n"
            f"Распиши подробный пошаговый рецепт с точным пересчетом ингредиентов, посуды, времени готовки и КБЖУ (на 100г, на 1 порцию и на {portions} порц.)."
        )
        response = ai_client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                system_instruction=DETAIL_SYSTEM_PROMPT,
                temperature=0.6,
            )
        )
        await send_long_text(wait_msg, response.text, reply_markup=get_portions_keyboard(portions))
    except Exception as e:
        logging.error(f"Ошибка детального рецепта: {e}")
        await wait_msg.edit_text(
            "Не удалось расписать рецепт. Попробуй нажать на количество порций еще раз.",
            reply_markup=get_portions_keyboard(portions)
        )

# --- Обработчики бота ---
@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    user_id = message.from_user.id
    user_products[user_id] = set()
    user_waiting_portions.discard(user_id)
    await message.answer(
        format_status_text(user_id),
        reply_markup=get_main_keyboard(user_id)
    )

@dp.callback_query(F.data == "photo_hint")
async def show_photo_hint(callback: types.CallbackQuery):
    await callback.answer()
    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="back")]
    ])
    await callback.message.edit_text(
        "📸 ОТПРАВЬ ФОТО ПРОДУКТОВ\n\n"
        "Нажми на значок скрепки внизу экрана и сфоткай открытый холодильник или продукты на столе.\n\n"
        "💡 Совет: при желании можешь добавить подпись к фото (например: «и еще есть рис»).",
        reply_markup=back_kb
    )

@dp.callback_query(F.data == "menu_new")
async def send_new_menu(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    user_waiting_portions.discard(user_id)
    await callback.answer()
    await callback.message.answer(
        format_status_text(user_id),
        reply_markup=get_main_keyboard(user_id)
    )

@dp.callback_query(F.data.startswith("protein:"))
async def handle_protein_button(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    action = callback.data.split(":")[1]
    await callback.answer()
    await propose_protein_dishes(callback.message, user_id, force_new=(action == "new"))

@dp.callback_query(F.data.startswith("pick:"))
async def handle_pick_dish(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    idx = int(callback.data.split(":")[1])
    choices = user_choices.get(user_id, [])

    if idx >= len(choices):
        await callback.answer("Список устарел, запроси рецепты заново.", show_alert=True)
        return

    chosen = choices[idx]
    user_active_recipe[user_id] = {
        "title": chosen["title"],
        "portions": 2,
        "context": chosen.get("context", "")
    }
    await callback.answer(f"Выбрано: {chosen['title']}")
    await render_detailed_recipe(callback.message, user_id, portions=2, edit_existing=True)

@dp.callback_query(F.data.startswith("portion:"))
async def handle_portion_change(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    val = callback.data.split(":")[1]

    if val == "custom":
        user_waiting_portions.add(user_id)
        await callback.answer()
        await callback.message.answer("✏️ Напиши цифрой, на сколько порций пересчитать этот рецепт (например: 6 или 10):")
        return

    portions = int(val)
    await callback.answer(f"Пересчитываю на {portions} порц...")
    await render_detailed_recipe(callback.message, user_id, portions=portions, edit_existing=True)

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
    await propose_dishes(callback.message, user_id, text_input=", ".join(selected))

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    user_id = message.from_user.id
    selected = user_products.get(user_id, set())

    photo = message.photo[-1]
    file_io = io.BytesIO()
    await bot.download(photo, destination=file_io)
    image_bytes = file_io.getvalue()

    extra_parts = []
    if selected:
        extra_parts.append(", ".join(selected))
    if message.caption:
        extra_parts.append(message.caption)

    extra_text = ", ".join(extra_parts) if extra_parts else None
    await propose_dishes(message, user_id, text_input=extra_text, image_bytes=image_bytes)

@dp.message(F.text)
async def handle_text(message: types.Message):
    user_id = message.from_user.id

    if user_id in user_waiting_portions:
        text_num = message.text.strip()
        if text_num.isdigit() and 1 <= int(text_num) <= 100:
            user_waiting_portions.discard(user_id)
            await render_detailed_recipe(message, user_id, portions=int(text_num), edit_existing=False)
            return
        else:
            await message.answer("Пожалуйста, введи целое число от 1 до 100 (например: 6):")
            return

    selected = user_products.get(user_id, set())
    combined = f"{', '.join(selected)}, {message.text}" if selected else message.text
    await propose_dishes(message, user_id, text_input=combined)

@dp.message(F.voice)
async def handle_voice(message: types.Message):
    user_id = message.from_user.id
    selected = user_products.get(user_id, set())

    file_io = io.BytesIO()
    await bot.download(message.voice, destination=file_io)
    audio_bytes = file_io.getvalue()

    selected_str = ", ".join(selected) if selected else None
    await propose_dishes(message, user_id, text_input=selected_str, audio_bytes=audio_bytes)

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
