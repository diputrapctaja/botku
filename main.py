import os
import json
import time
import asyncio
import secrets
import string
import logging
from aiohttp import web
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

# ================= KONFIGURASI UTAMA =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8920762888:AAGtgw4nysjoutdZpA08s7vue__X388KAmE")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "8658916296"))
DB_FILE = "database_vip.json"
BATCH_SIZE = 20  # Jumlah link per pesan
DELAY_ANTAR_BATCH = 3.5  # Jeda detik antar batch agar aman dari limit/ban Telegram

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Antrean sementara untuk mengumpulkan video yang di-upload beruntun
upload_queue = []
queue_lock = asyncio.Lock()
processing_task = None


# ================= MANAJEMEN DATABASE ANTI-BENTROK =================
def load_db() -> dict:
    if not os.path.exists(DB_FILE):
        return {}
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Gagal membaca DB: {e}")
        return {}


def save_db(data: dict):
    temp_file = f"{DB_FILE}.tmp"
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(temp_file, DB_FILE)


def generate_unique_slug(existing_db: dict) -> str:
    """Membuat kode link unik super panjang (kombinasi waktu mikrodetik + acak kriptografi)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        micro_ts = int(time.time() * 1_000_000)
        rand_part = "".join(secrets.choice(alphabet) for _ in range(12))
        slug = f"vip_{micro_ts}_{rand_part}"
        if slug not in existing_db:
            return slug


# ================= HANDLER USER (KLIK LINK) =================
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return

    args = context.args

    # Jika tidak membawa parameter link video
    if not args:
        if user.id == ADMIN_ID:
            db = load_db()
            await update.message.reply_text(
                f"👋 **Halo Admin Zona Nyaman!**\n\n"
                f"📊 Total Video VIP tersimpan: **{len(db)} video**\n\n"
                f"📤 **Cara Pakai:**\n"
                f"Langsung kirim atau *forward* video ke sini (bisa 1 atau ratusan sekaligus). Bot otomatis memproses per {BATCH_SIZE} link.\n\n"
                f"💾 **Perintah Admin:**\n"
                f"• `/backup` - Unduh file database JSON (wajib dilakukan setelah upload banyak video)\n"
                f"• Kirim file `database_vip.json` ke bot ini untuk *restore* data.",
                parse_mode="Markdown"
            )
        # Selain admin dan tidak membawa parameter link -> diam total
        return

    slug = args[0].strip()
    db = load_db()

    if slug not in db:
        await update.message.reply_text(
            "⚠️ Maaf, link video tidak ditemukan atau sudah tidak berlaku. Pastikan kamu mengklik link terbaru dari halaman VIP."
        )
        return

    video_data = db[slug]
    file_id = video_data["file_id"]

    caption_vip = (
        "✨ **Selamat! Kamu adalah Member Premium Zona Nyaman Video.**\n"
        "Akses spesial ini hanya terbuka eksklusif untuk akun kamu—nikmati tontonannya tanpa batas.\n\n"
        "🙏 _Mohon maaf apabila tampilan video terkadang sedikit berbeda dari gambar thumbnail/pratinjau. Selamat menonton!_"
    )

    try:
        await update.message.reply_video(
            video=file_id,
            caption=caption_vip,
            parse_mode="Markdown",
            protect_content=True
        )
    except Exception as e:
        logger.error(f"Gagal mengirim video {slug} ke {user.id}: {e}")
        await update.message.reply_text(
            "⚠️ Terjadi gangguan sementara saat memuat video. Silakan klik ulang link-nya beberapa detik lagi."
        )


# ================= HANDLER UPLOAD & ANTREAN BATCH (KHUSUS ADMIN) =================
async def handle_admin_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global processing_task
    user = update.effective_user

    # Proteksi ketat: selain Admin ID, abaikan total!
    if not user or user.id != ADMIN_ID:
        return

    message = update.message
    if not message or not message.video:
        return

    file_id = message.video.file_id
    file_unique_id = message.video.file_unique_id

    async with queue_lock:
        upload_queue.append({
            "file_id": file_id,
            "file_unique_id": file_unique_id
        })

        # Reset timer tunggu setiap ada video baru masuk dalam 3.5 detik terakhir
        if processing_task and not processing_task.done():
            processing_task.cancel()

        processing_task = asyncio.create_task(
            process_video_batch(context, update.effective_chat.id)
        )


async def process_video_batch(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    try:
        await asyncio.sleep(3.5)
    except asyncio.CancelledError:
        return

    async with queue_lock:
        if not upload_queue:
            return
        items_to_process = list(upload_queue)
        upload_queue.clear()

    total_videos = len(items_to_process)
    total_batches = (total_videos + BATCH_SIZE - 1) // BATCH_SIZE

    bot_info = await context.bot.get_me()
    bot_username = bot_info.username

    status_msg = await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"📥 **Menerima {total_videos} video baru!**\n"
            f"📦 Dibagi menjadi **{total_batches} bagian** (per {BATCH_SIZE} link).\n\n"
            f"⏳ **Progres: 0/{total_batches}** — Sedang memproses..."
        ),
        parse_mode="Markdown"
    )

    db = load_db()
    generated_links = []

    for item in items_to_process:
        slug = generate_unique_slug(db)
        db[slug] = {
            "file_id": item["file_id"],
            "file_unique_id": item["file_unique_id"],
            "created_at": int(time.time())
        }
        full_link = f"https://t.me/{bot_username}?start={slug}"
        generated_links.append(full_link)

    save_db(db)

    for batch_idx in range(total_batches):
        start_i = batch_idx * BATCH_SIZE
        end_i = min(start_i + BATCH_SIZE, total_videos)
        chunk = generated_links[start_i:end_i]
        current_step = batch_idx + 1

        links_text = "\n".join(
            [f"{start_i + idx + 1}. {link}" for idx, link in enumerate(chunk)]
        )

        header = f"🔗 **Batch {current_step}/{total_batches}** (Video {start_i + 1}–{end_i} dari {total_videos}):\n\n"
        footer = (
            f"\n\n➡️ _Next ke {current_step + 1}/{total_batches}..._"
            if current_step < total_batches
            else f"\n\n✅ **Semua {total_batches}/{total_batches} bagian selesai dibuat!**"
        )

        await context.bot.send_message(
            chat_id=chat_id,
            text=header + links_text + footer,
            parse_mode="Markdown",
            disable_web_page_preview=True
        )

        try:
            await status_msg.edit_text(
                f"📥 **Total: {total_videos} video baru**\n"
                f"✅ **Progres: {current_step}/{total_batches} selesai**",
                parse_mode="Markdown"
            )
        except Exception:
            pass

        if current_step < total_batches:
            await asyncio.sleep(DELAY_ANTAR_BATCH)


# ================= BACKUP & RESTORE DATABASE =================
async def backup_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or user.id != ADMIN_ID:
        return

    if not os.path.exists(DB_FILE):
        await update.message.reply_text("Database masih kosong.")
        return

    db = load_db()
    with open(DB_FILE, "rb") as f:
        await update.message.reply_document(
            document=f,
            filename=f"backup_vip_{int(time.time())}.json",
            caption=f"💾 **Backup Database VIP**\nTotal link tersimpan: **{len(db)} video**.\nSimpan file ini baik-baik.",
            parse_mode="Markdown"
        )


async def handle_restore_db(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or user.id != ADMIN_ID:
        return

    doc = update.message.document
    if not doc or not doc.file_name.endswith(".json"):
        return

    file = await context.bot.get_file(doc.file_id)
    temp_path = "restore_temp.json"
    await file.download_to_drive(temp_path)

    try:
        with open(temp_path, "r", encoding="utf-8") as f:
            imported_db = json.load(f)

        if not isinstance(imported_db, dict):
            raise ValueError("Format JSON tidak valid")

        current_db = load_db()
        before_count = len(current_db)
        current_db.update(imported_db)
        save_db(current_db)

        await update.message.reply_text(
            f"✅ **Restore Berhasil!**\n"
            f"• Sebelumnya: {before_count} link\n"
            f"• Sekarang: **{len(current_db)} link** aktif.",
            parse_mode="Markdown"
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Gagal restore file JSON: {e}")
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


# ================= WEB SERVER KECIL UNTUK RENDER & CRON JOB =================
async def health_check(request):
    db = load_db()
    return web.Response(text=f"Bot VIP Zona Nyaman Aktif! Total Video: {len(db)}")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info(f"Web server berjalan di port {port}")


# ================= MAIN ENTRYPOINT =================
async def post_init(application: Application):
    await start_web_server()


def main():
    # Buat event loop eksplisit untuk kompatibilitas Python 3.14 di Render
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("backup", backup_command))
    application.add_handler(MessageHandler(filters.VIDEO & filters.User(ADMIN_ID), handle_admin_video))
    application.add_handler(MessageHandler(filters.Document.FileExtension("json") & filters.User(ADMIN_ID), handle_restore_db))

    logger.info("Bot VIP Zona Nyaman mulai berjalan...")
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
