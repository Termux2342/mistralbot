import os
import asyncio
import json
import aiomysql
from telebot.async_telebot import AsyncTeleBot
from mistralai import Mistral
from dotenv import load_dotenv
import tiktoken

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
MISTRAL_API_KEY = os.getenv("MISTRAL_API_KEY")
DB_HOST = os.getenv("DB_HOST")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
DB_NAME = os.getenv("DB_NAME")

SYSTEM_MESSAGE = "Пиши только на русском. Твои ответы будут отображаться в Telegram с поддержкой Markdown. Можно  использовать только *жирный шрифт* (одиночные, а не двойные звездочки), _курсив_, `код` и ```блоки кода```"
WELCOME_MESSAGE = """👋 Добро пожаловать! Я чат-бот на базе Mistral AI. Вы можете задавать мне вопросы или общаться со мной на различные темы. Чтобы очистить историю диалога и начать заново, просто отправьте команду /start."""
RESET_MESSAGE = "Ваша история диалога очищена."
TOKEN_LIMIT_MESSAGE = "Достигнут лимит токенов (30000). История диалога очищена для продолжения общения."
MAX_TOKENS = 30000 

bot = AsyncTeleBot(BOT_TOKEN)
db_pool = None
mistral_client = None
encoding = tiktoken.encoding_for_model("gpt-4") 

async def create_db_pool():
    global db_pool
    db_pool = await aiomysql.create_pool(
        host=DB_HOST, user=DB_USER, password=DB_PASSWORD, 
        db=DB_NAME, autocommit=True
    )
    
async def init_mistral_client():
    global mistral_client
    mistral_client = Mistral(api_key=MISTRAL_API_KEY)

def count_tokens(dialog):
    dialog_text = ""
    for message in dialog:
        dialog_text += message["role"] + ": " + message["content"] + "\n"
        tokens = len(encoding.encode(dialog_text))
    return tokens

async def get_user_data(user_id):
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cursor:
            await cursor.execute("SELECT dialog FROM users WHERE id = %s", (user_id,))
            result = await cursor.fetchone()
            if result:
                return {"exists": True, "dialog": json.loads(result[0])}
            return {"exists": False, "dialog": []}

async def save_user(user_id, dialog=None):
    if dialog is None:
        dialog = [{"role": "system", "content": SYSTEM_MESSAGE}]
    
    dialog_json = json.dumps(dialog, ensure_ascii=False)
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cursor:
            await cursor.execute(
                "INSERT INTO users (id, dialog) VALUES (%s, %s) ON DUPLICATE KEY UPDATE dialog = %s", 
                (user_id, dialog_json, dialog_json)
            )

async def send_long_message(chat_id, text):
    max_length = 4000
    def safe_markdown(text):
        pairs = {'*': 0, '_': 0, '`': 0}
        for char in text:
            if char in pairs:
                pairs[char] += 1
        result = text
        for char, count in pairs.items():
            if count % 2 != 0:
                result += char  
        code_blocks = result.count('```')
        if code_blocks % 2 != 0:
            result += '```'
        return result
    
    if len(text) <= max_length:
        await bot.send_message(chat_id, safe_markdown(text), parse_mode='Markdown')
    else:
        parts = []
        for i in range(0, len(text), max_length):
            part = text[i:i+max_length]
            part = safe_markdown(part)
            parts.append(part)
        for part in parts:
            await bot.send_message(chat_id, part, parse_mode='Markdown')
            if len(parts) > 1:
                await asyncio.sleep(0.3)

@bot.message_handler(commands=['start'])
async def handle_start(message):
    user_id = message.from_user.id
    user_data = await get_user_data(user_id)
    await save_user(user_id) 
    
    if user_data["exists"]:
        await bot.send_message(message.chat.id, RESET_MESSAGE, parse_mode='Markdown')
    else:
        await bot.send_message(message.chat.id, WELCOME_MESSAGE, parse_mode='Markdown')

@bot.message_handler(content_types=['text'])
async def handle_message(message):
    user_id = message.from_user.id
    user_text = message.text
    user_data = await get_user_data(user_id)
    
    if not user_data["exists"]:
        await save_user(user_id)
        await bot.send_message(message.chat.id, WELCOME_MESSAGE, parse_mode='Markdown')
        dialog = [{"role": "system", "content": SYSTEM_MESSAGE}]
    else:
        dialog = user_data["dialog"]
    
    dialog.append({"role": "user", "content": user_text})
    tokens = count_tokens(dialog)
    
    if tokens > MAX_TOKENS:
        await bot.send_message(message.chat.id, TOKEN_LIMIT_MESSAGE, parse_mode='Markdown')
        dialog = [{"role": "system", "content": SYSTEM_MESSAGE}]
        dialog.append({"role": "user", "content": user_text})
    
    await bot.send_chat_action(message.chat.id, 'typing')
    try:
        response = await mistral_client.chat.complete_async(
            model="mistral-medium-latest",
            messages=dialog
        )
        ai_response = response.choices[0].message.content
        dialog.append({"role": "assistant", "content": ai_response})
        
        tokens_after_response = count_tokens(dialog)
        if tokens_after_response > MAX_TOKENS:
            await bot.send_message(message.chat.id, TOKEN_LIMIT_MESSAGE, parse_mode='Markdown')
            dialog = [{"role": "system", "content": SYSTEM_MESSAGE}]
        
        await save_user(user_id, dialog)
        await send_long_message(message.chat.id, ai_response)
        
    except Exception as e:
        await bot.send_message(
            message.chat.id, 
            f"Извините, произошла ошибка: {str(e)}", 
            parse_mode='Markdown'
        )

async def main():
    await create_db_pool()
    await init_mistral_client()
    await bot.polling(non_stop=True)

if __name__ == "__main__":
    asyncio.run(main())