import os
import asyncio
from motor.motor_asyncio import AsyncIOMotorClient
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from pyrogram.errors import FloodWait, InputUserDeactivated, UserIsBlocked

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
MONGO_URI = os.environ["MONGO_URI"]
ADMIN_IDS = {
    int(x.strip())
    for x in os.environ.get("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

app = Client(
    "video_compressor_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,  # Render ephemeral disk ke liye session file ki zaroorat nahi
)

mongo_client = AsyncIOMotorClient(MONGO_URI)
db = mongo_client["video_compressor_bot"]
users_col = db["users"]

user_videos = {}

async def add_user(user_id: int):
    await users_col.update_one(
        {"_id": user_id},
        {"$setOnInsert": {"_id": user_id}},
        upsert=True,
    )

async def remove_user(user_id: int):
    await users_col.delete_one({"_id": user_id})

async def get_all_users() -> list[int]:
    cursor = users_col.find({}, {"_id": 1})
    return [doc["_id"] async for doc in cursor]

@app.on_message(filters.command("start") & filters.private)
async def start_handler(client, message):
    await add_user(message.from_user.id)
    await message.reply_text(
        "Hello! Mujhe koi bhi video bhejo jise aap compress karna chahte hain."
    )

@app.on_message(filters.command("broadcast") & filters.private)
async def broadcast_handler(client, message):
    user_id = message.from_user.id
    if user_id not in ADMIN_IDS:
        await message.reply_text("❌ Ye command sirf admin ke liye hai.")
        return

    if not message.reply_to_message:
        await message.reply_text("⚠️ Kisi bhi post/message par **reply** karke `/broadcast` likho.")
        return

    target_msg = message.reply_to_message
    users = await get_all_users()
    total = len(users)

    if total == 0:
        await message.reply_text("MongoDB mein abhi koi user nahi hai.")
        return

    status = await message.reply_text(f"📣 Broadcast shuru... Total users: {total}")

    sent = 0
    failed = 0

    for uid in users:
        try:
            await target_msg.copy(chat_id=uid)
            sent += 1
            await asyncio.sleep(0.05)
        except FloodWait as e:
            await asyncio.sleep(e.value + 1)
            try:
                await target_msg.copy(chat_id=uid)
                sent += 1
            except Exception:
                failed += 1
        except (InputUserDeactivated, UserIsBlocked):
            await remove_user(uid)
            failed += 1
        except Exception:
            failed += 1

    await status.edit_text(
        f"✅ Broadcast complete!\n"
        f"• Total: {total}\n"
        f"• Sent: {sent}\n"
        f"• Failed: {failed}"
    )

@app.on_message(filters.video & filters.private)
async def video_handler(client, message):
    await add_user(message.from_user.id)
    video = message.video
    size_mb = round(video.file_size / (1024 * 1024), 1)

    user_videos[message.from_user.id] = message

    text = f"🎞 **Size: {size_mb} MB**\n\nKaunsi quality me compress karni hai?"
    buttons = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("480p", callback_data="res_480"),
            InlineKeyboardButton("720p", callback_data="res_720"),
        ],
        [
            InlineKeyboardButton("1080p", callback_data="res_1080"),
        ],
    ])

    await message.reply_text(text, reply_markup=buttons)

@app.on_callback_query(filters.regex(r"^res_"))
async def compress_callback(client, callback_query: CallbackQuery):
    user_id = callback_query.from_user.id
    await add_user(user_id)
    res = callback_query.data.split("_")[1]

    orig_msg = user_videos.get(user_id)
    if not orig_msg:
        await callback_query.answer("Video nahi mili, dobara video bhejein!", show_alert=True)
        return

    status_msg = await callback_query.message.edit_text("⏳ Video download ho rahi hai...")

    input_path = f"/tmp/input_{user_id}.mp4"
    output_path = f"/tmp/output_{user_id}_{res}p.mp4"

    try:
        await orig_msg.download(file_name=input_path)
        await status_msg.edit_text(f"⚙️ Video ko **{res}p** me compress kar raha hoon...")

        cmd = [
            "ffmpeg", "-y", "-i", input_path,
            "-vf", f"scale=-2:{res}",
            "-c:v", "libx264", "-crf", "26", "-preset", "fast",
            "-c:a", "aac", "-b:a", "128k",
            output_path,
        ]

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await process.communicate()

        if not os.path.exists(output_path):
            await status_msg.edit_text("❌ Compression fail ho gaya.")
            return

        new_size_mb = round(os.path.getsize(output_path) / (1024 * 1024), 1)
        await status_msg.edit_text(f"📤 Upload ho rahi hai... (**{new_size_mb} MB**)")

        await callback_query.message.reply_video(
            video=output_path,
            caption=f"✅ **Done!**\nQuality: {res}p\nSize: {new_size_mb} MB",
        )
        await status_msg.delete()

    except Exception as e:
        await status_msg.edit_text(f"❌ Error: {e}")

    finally:
        for path in (input_path, output_path):
            if os.path.exists(path):
                os.remove(path)
        user_videos.pop(user_id, None)
