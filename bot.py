import asyncio
import html
import logging
import os
from threading import Thread
from dotenv import load_dotenv
from flask import Flask
import httpx
from pymongo import MongoClient
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# .env ফাইল থেকে এনভায়রনমেন্ট ভ্যারিয়েবল লোড করা
load_dotenv()

# ================= কনফিগারেশন =================
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
MONGO_URI = os.getenv("MONGO_URI")
DB_NAME = os.getenv("DB_NAME", "github_bot_db")
PORT = int(os.getenv("PORT", 8080))

# অ্যাডমিন / ওনার টেলিগ্রাম আইডি (কমা দিয়ে একাধিক আইডি দেওয়া যাবে, যেমন: "123456789,987654321")
raw_owner_ids = os.getenv("OWNER_IDS") or os.getenv("OWNER_ID") or ""
OWNER_IDS = {
    int(uid.strip())
    for uid in raw_owner_ids.split(",")
    if uid.strip().lstrip("-").isdigit()
}
# ==============================================

if not TELEGRAM_BOT_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN সেট করা হয়নি! .env ফাইল বা Environment Variable চেক করুন।")

if not MONGO_URI:
    raise ValueError("MONGO_URI সেট করা হয়নি! .env ফাইল বা Environment Variable চেক করুন।")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# হোস্টিং সার্ভারে (Render/Railway) 24/7 চালু রাখার জন্য মিনিমাল Flask ওয়েব সার্ভার
flask_app = Flask(__name__)


@flask_app.route("/")
def health_check():
    return "GitHub Telegram Bot is running smoothly!", 200


def run_web_server():
    flask_app.run(host="0.0.0.0", port=PORT, use_reloader=False)


# MongoDB কানেকশন
mongo_client = MongoClient(MONGO_URI)
db = mongo_client[DB_NAME]
users_col = db["users"]

# প্রিমিয়াম লোডিং অ্যানিমেশন ফ্রেম
LOADING_FRAMES = [
    "⏳ প্রসেসিং হচ্ছে",
    "🔄 সার্ভারে কানেক্ট হচ্ছে.",
    "⚙️ ডেটা সংগ্রহ করা হচ্ছে..",
    "✨ প্রায় হয়ে গেছে...",
]


def is_owner(user_id: int) -> bool:
    return user_id in OWNER_IDS


def get_main_menu():
    """চ্যাটের নিচে দেখানোর জন্য মেনু বাটন (Reply Keyboard)"""
    keyboard = [
        [KeyboardButton("📂 আমার রিপোজিটরি"), KeyboardButton("👤 আমার প্রোফাইল")],
        [KeyboardButton("🔑 টোকেন সেট/আপডেট"), KeyboardButton("ℹ️ সাহায্য")],
        [KeyboardButton("🗑️ লগআউট / ডেটা মুছুন")],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def get_github_headers(token: str) -> dict:
    """Classic ও Fine-grained উভয় GitHub টোকেনের জন্য সঠিক হেডার"""
    clean_token = token.strip()
    prefix = "token" if clean_token.startswith(("ghp_", "gho_", "ghu_", "ghs_")) else "Bearer"
    return {
        "Authorization": f"{prefix} {clean_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def extract_github_error(res: httpx.Response) -> str:
    """GitHub API এররের আসল কারণ বের করা"""
    try:
        payload = res.json()
        msg = payload.get("message") or res.text
    except Exception:
        msg = res.text
    return f"HTTP {res.status_code}: {html.escape(str(msg)[:250])}"


async def play_loading_animation(message, duration=1.6):
    """মেসেজ এডিট করে লোডিং অ্যানিমেশন দেখানোর ফাংশন"""
    steps = len(LOADING_FRAMES)
    delay = duration / steps
    for frame in LOADING_FRAMES:
        try:
            await message.edit_text(frame)
            await asyncio.sleep(delay)
        except Exception:
            pass


def get_user_doc(chat_id: int):
    """MongoDB থেকে নির্দিষ্ট ইউজারের ডকুমেন্ট আনা"""
    return users_col.find_one({"chat_id": chat_id})


# ================= কমান্ড ও হ্যান্ডলার =================


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    user_name = html.escape(update.effective_user.first_name or "বন্ধু")
    owner_badge = "
👑 <b>আপনি বটের অ্যাডমিন/ওনার হিসেবে চিহ্নিত।</b>" if is_owner(user_id) else ""
    admin_hint = (
        "
🛠️ অ্যাডমিন কমান্ড: <code>/users</code>, <code>/stats</code>, <code>/broadcast</code>"
        if is_owner(user_id)
        else ""
    )
    welcome_text = (
        f"স্বাগতম, <b>{user_name}</b>! ✨{owner_badge}{admin_hint}

"
        "আমি আপনার পার্সোনাল <b>GitHub Manager Bot</b>।
"
        "এখানে আপনি সম্পূর্ণ নিরাপদে আপনার নিজস্ব GitHub টোকেন ব্যবহার করে রিপোজিটরি এবং প্রোফাইল ম্যানেজ করতে পারবেন।

"
        "👇 শুরু করতে নিচের মেনু বাটনগুলো ব্যবহার করুন অথবা প্রথমে <b>🔑 টোকেন সেট/আপডেট</b> বাটনে ক্লিক করুন।"
    )
    await update.message.reply_text(
        welcome_text, parse_mode=ParseMode.HTML, reply_markup=get_main_menu()
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """শুধু অ্যাডমিন/ওনারের জন্য ইউজার পরিসংখ্যান"""
    user_id = update.effective_user.id
    if not is_owner(user_id):
        await update.message.reply_text("❌ এই কমান্ডটি শুধু অ্যাডমিন/ওনারের জন্য।")
        return

    total_docs = users_col.count_documents({})
    connected_users = users_col.count_documents({"github_token": {"$exists": True, "$ne": None}})
    owners_text = ", ".join(str(x) for x in sorted(OWNER_IDS)) or "সেট করা নেই"
    await update.message.reply_text(
        f"📊 <b>বট স্ট্যাটাস (Admin)</b>
"
        f"━━━━━━━━━━━━━━━━━━
"
        f"👑 <b>Owner IDs:</b> <code>{html.escape(owners_text)}</code>
"
        f"👥 <b>মোট রেকর্ড:</b> {total_docs}
"
        f"🔗 <b>GitHub কানেক্টেড ইউজার:</b> {connected_users}",
        parse_mode=ParseMode.HTML,
    )


async def users_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """শুধু অ্যাডমিন/ওনারের জন্য নিরাপদ ইউজার লিস্ট (টোকেন ও প্রাইভেট ফাইল ছাড়া)"""
    user_id = update.effective_user.id
    if not is_owner(user_id):
        await update.message.reply_text("❌ এই কমান্ডটি শুধু অ্যাডমিন/ওনারের জন্য।")
        return

    docs = list(
        users_col.find(
            {},
            {"chat_id": 1, "github_username": 1, "github_token": 1},
        ).limit(20)
    )
    if not docs:
        await update.message.reply_text("ℹ️ MongoDB-তে কোনো ইউজার রেকর্ড পাওয়া যায়নি।")
        return

    buttons = []
    lines = ["👥 <b>ইউজার তালিকা (সর্বশেষ ২০ জন)</b>", "━━━━━━━━━━━━━━━━━━"]
    for doc in docs:
        cid = doc.get("chat_id")
        if not cid:
            continue
        gh_user = html.escape(str(doc.get("github_username") or "সংযুক্ত নয়"))
        status = "🟢 সংযুক্ত" if doc.get("github_token") else "⚪ সংযুক্ত নয়"
        lines.append(f"• <code>{cid}</code> — <b>{gh_user}</b> ({status})")
        buttons.append(
            [InlineKeyboardButton(f"👤 {cid} ({doc.get('github_username') or 'No GH'})", callback_data=f"adm_u:{cid}")]
        )

    await update.message.reply_text(
        "
".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """শুধু অ্যাডমিন/ওনারের জন্য ব্রডকাস্ট কমান্ড: /broadcast আপনার মেসেজ"""
    user_id = update.effective_user.id
    if not is_owner(user_id):
        await update.message.reply_text("❌ এই কমান্ডটি শুধু অ্যাডমিন/ওনারের জন্য।")
        return

    if not context.args:
        await update.message.reply_text("ব্যবহার: <code>/broadcast আপনার মেসেজ</code>", parse_mode=ParseMode.HTML)
        return

    msg_text = " ".join(context.args)
    sent = 0
    failed = 0
    for doc in users_col.find({}, {"chat_id": 1}):
        cid = doc.get("chat_id")
        if not cid:
            continue
        try:
            await context.bot.send_message(
                chat_id=cid,
                text=f"📢 <b>অ্যাডমিন ঘোষণা:</b>

{html.escape(msg_text)}",
                parse_mode=ParseMode.HTML,
            )
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(f"✅ ব্রডকাস্ট সম্পন্ন। সফল: {sent}, ব্যর্থ: {failed}")


async def handle_text_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text = (update.message.text or "").strip()

    user_doc = get_user_doc(chat_id)
    awaiting_token = context.user_data.get("awaiting_token") or (
        bool(user_doc and user_doc.get("awaiting_token"))
    )

    menu_buttons = {
        "🔑 টোকেন সেট/আপডেট",
        "👤 আমার প্রোফাইল",
        "📂 আমার রিপোজিটরি",
        "🗑️ লগআউট / ডেটা মুছুন",
        "ℹ️ সাহায্য",
    }

    if awaiting_token and text not in menu_buttons:
        context.user_data["awaiting_token"] = False
        users_col.update_one(
            {"chat_id": chat_id},
            {"$set": {"awaiting_token": False}},
            upsert=True,
        )

        try:
            await update.message.delete()
        except Exception:
            pass

        status_msg = await update.message.reply_text("⏳ টোকেন যাচাই করা হচ্ছে...")
        await play_loading_animation(status_msg, duration=1.5)

        try:
            async with httpx.AsyncClient(timeout=15) as client:
                res = await client.get(
                    "https://api.github.com/user", headers=get_github_headers(text)
                )
        except Exception as e:
            await status_msg.edit_text(
                f"❌ সার্ভারে কানেক্ট করা যায়নি: <code>{html.escape(str(e))}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if res.status_code == 200:
            gh_data = res.json()
            gh_login = gh_data.get("login")
            users_col.update_one(
                {"chat_id": chat_id},
                {
                    "$set": {
                        "github_token": text.strip(),
                        "github_username": gh_login,
                        "awaiting_token": False,
                    }
                },
                upsert=True,
            )
            await status_msg.edit_text(
                f"✅ <b>সাকসেস!</b>

"
                f"আপনার GitHub অ্যাকাউন্ট (<code>{html.escape(str(gh_login))}</code>) সফলভাবে কানেক্ট হয়েছে!
"
                f"🔒 <i>নিরাপত্তার স্বার্থে আপনার পাঠানো টোকেন মেসেজটি ডিলিট করার চেষ্টা করা হয়েছে।</i>",
                parse_mode=ParseMode.HTML,
            )
        else:
            err = extract_github_error(res)
            await status_msg.edit_text(
                f"❌ <b>টোকেন যাচাই ব্যর্থ!</b>
<code>{err}</code>",
                parse_mode=ParseMode.HTML,
            )
        return

    if text == "🔑 টোকেন সেট/আপডেট":
        context.user_data["awaiting_token"] = True
        users_col.update_one(
            {"chat_id": chat_id},
            {"$set": {"awaiting_token": True}},
            upsert=True,
        )
        await update.message.reply_text(
            "🔑 আপনার <b>GitHub Personal Access Token</b> টি এখন চ্যাটে পাঠান।

"
            "<i>টোকেনটি যাচাই করার পর মেসেজটি অটোমেটিক ডিলিট করার চেষ্টা করা হবে এবং নিরাপদে আপনার আইডির সাথে সংরক্ষণ করা হবে।</i>",
            parse_mode=ParseMode.HTML,
        )

    elif text == "👤 আমার প্রোফাইল":
        token = user_doc.get("github_token") if user_doc else None
        if not token:
            await update.message.reply_text(
                "⚠️ আপনার কোনো GitHub টোকেন সেট করা নেই। প্রথমে <b>🔑 টোকেন সেট/আপডেট</b> বাটনে ক্লিক করুন।",
                parse_mode=ParseMode.HTML,
            )
            return

        status_msg = await update.message.reply_text("⏳ প্রোফাইল লোড হচ্ছে...")
        await play_loading_animation(status_msg, duration=1.4)

        try:
            async with httpx.AsyncClient(timeout=15) as client:
                res = await client.get(
                    "https://api.github.com/user", headers=get_github_headers(token)
                )
        except Exception as e:
            await status_msg.edit_text(
                f"❌ ডেটা আনতে সমস্যা হয়েছে: <code>{html.escape(str(e))}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if res.status_code == 200:
            data = res.json()
            name = html.escape(data.get("name") or "দেওয়া নেই")
            login = html.escape(data.get("login") or "অজানা")
            profile_text = (
                f"✅ <b>আপনার GitHub প্রোফাইল</b>
"
                f"━━━━━━━━━━━━━━━━━━
"
                f"👤 <b>নাম:</b> {name}
"
                f"🔗 <b>ইউজারনেম:</b> <code>{login}</code>
"
                f"📂 <b>পাবলিক রিপো:</b> {data.get('public_repos', 0)}
"
                f"👥 <b>ফলোয়ার্স:</b> {data.get('followers', 0)}
"
                f"👣 <b>ফলোয়িং:</b> {data.get('following', 0)}
"
            )
            keyboard = [
                [InlineKeyboardButton("🌐 GitHub-এ দেখুন", url=data.get("html_url"))]
            ]
            await status_msg.edit_text(
                profile_text,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
        else:
            err = extract_github_error(res)
            await status_msg.edit_text(
                f"❌ প্রোফাইল আনতে সমস্যা হয়েছে:
<code>{err}</code>",
                parse_mode=ParseMode.HTML,
            )

    elif text == "📂 আমার রিপোজিটরি":
        token = user_doc.get("github_token") if user_doc else None
        if not token:
            await update.message.reply_text(
                "⚠️ আপনার কোনো GitHub টোকেন সেট করা নেই। প্রথমে <b>🔑 টোকেন সেট/আপডেট</b> বাটনে ক্লিক করুন।",
                parse_mode=ParseMode.HTML,
            )
            return

        status_msg = await update.message.reply_text("⏳ রিপোজিটরি খোঁজা হচ্ছে...")
        await play_loading_animation(status_msg, duration=1.6)

        try:
            async with httpx.AsyncClient(timeout=15) as client:
                res = await client.get(
                    "https://api.github.com/user/repos?sort=updated&per_page=10&affiliation=owner,collaborator,organization_member",
                    headers=get_github_headers(token),
                )
        except Exception as e:
            await status_msg.edit_text(
                f"❌ রিপোজিটরি লোড করতে ব্যর্থ হয়েছে: <code>{html.escape(str(e))}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if res.status_code == 200:
            repos = res.json()
            if not repos:
                await status_msg.edit_text("ℹ️ আপনার অ্যাকাউন্টে কোনো রিপোজিটরি পাওয়া যায়নি।")
                return

            repo_map = {}
            buttons = []
            for idx, repo in enumerate(repos):
                icon = "🔒" if repo.get("private") else "🌐"
                full_name = repo.get("full_name") or repo["name"]
                repo_map[str(idx)] = {
                    "id": repo.get("id"),
                    "full_name": full_name,
                }
                btn_text = f"{icon} {repo['name']}"
                buttons.append(
                    [InlineKeyboardButton(btn_text, callback_data=f"ridx:{idx}")]
                )

            context.user_data["repo_map"] = repo_map
            users_col.update_one(
                {"chat_id": chat_id},
                {"$set": {"repo_map": repo_map}},
                upsert=True,
            )

            await status_msg.edit_text(
                "✅ <b>আপনার সর্বশেষ ১০টি রিপোজিটরি:</b>
<i>(বিস্তারিত দেখতে যেকোনো একটিতে ক্লিক করুন)</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(buttons),
            )
        else:
            err = extract_github_error(res)
            await status_msg.edit_text(
                f"❌ রিপোজিটরি লোড করতে ব্যর্থ হয়েছে:
<code>{err}</code>",
                parse_mode=ParseMode.HTML,
            )

    elif text == "🗑️ লগআউট / ডেটা মুছুন":
        status_msg = await update.message.reply_text("⏳ ডেটা মুছে ফেলা হচ্ছে...")
        await play_loading_animation(status_msg, duration=1.2)
        context.user_data.pop("awaiting_token", None)
        context.user_data.pop("repo_map", None)
        users_col.delete_one({"chat_id": chat_id})
        await status_msg.edit_text(
            "✅ <b>সাকসেস!</b> আপনার GitHub টোকেন এবং সংরক্ষিত সব তথ্য বট থেকে স্থায়ীভাবে মুছে ফেলা হয়েছে।",
            parse_mode=ParseMode.HTML,
        )

    elif text == "ℹ️ সাহায্য":
        help_text = (
            "📖 <b>ব্যবহারবিধি:</b>

"
            "১. GitHub-এ গিয়ে একটি <b>Personal Access Token</b> তৈরি করুন (<code>repo</code> পারমিশন সহ)।
"
            "২. <b>🔑 টোকেন সেট/আপডেট</b> বাটনে ক্লিক করে টোকেনটি পাঠান।
"
            "৩. এরপর মেনু থেকে এক ক্লিকেই আপনার প্রোফাইল ও রিপোজিটরি ম্যানেজ করুন।"
        )
        await update.message.reply_text(help_text, parse_mode=ParseMode.HTML)


async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ইনলাইন বাটনে ক্লিক করলে যা হবে"""
    query = update.callback_query
    await query.answer()

    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    data = query.data or ""

    if data.startswith("adm_u:"):
        if not is_owner(user_id):
            await query.message.edit_text("❌ শুধু অ্যাডমিন/ওনার এই তথ্য দেখতে পারেন।")
            return
        target_cid = int(data.removeprefix("adm_u:"))
        target_doc = users_col.find_one({"chat_id": target_cid})
        if not target_doc:
            await query.message.edit_text("ℹ️ এই ইউজারের কোনো ডেটা পাওয়া যায়নি।")
            return
        gh_user = html.escape(str(target_doc.get("github_username") or "সংযুক্ত নয়"))
        connected = "হ্যাঁ" if target_doc.get("github_token") else "না"
        text = (
            f"👤 <b>ইউজার বিবরণ (Admin)</b>
"
            f"━━━━━━━━━━━━━━━━━━
"
            f"🆔 <b>Chat ID:</b> <code>{target_cid}</code>
"
            f"🔗 <b>GitHub Username:</b> <code>{gh_user}</code>
"
            f"🔐 <b>টোকেন সংযুক্ত:</b> {connected}
"
            f"<i>(নিরাপত্তার স্বার্থে টোকেন ও প্রাইভেট ফাইল প্রদর্শিত হয় না)</i>"
        )
        keyboard = [
            [InlineKeyboardButton("🗑️ সেশন রিসেট/আনলিঙ্ক", callback_data=f"adm_rst:{target_cid}")],
            [InlineKeyboardButton("⬅️ ফিরে যান", callback_data="adm_back")],
        ]
        await query.message.edit_text(
            text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    if data.startswith("adm_rst:"):
        if not is_owner(user_id):
            await query.message.edit_text("❌ শুধু অ্যাডমিন/ওনার এই কাজ করতে পারেন।")
            return
        target_cid = int(data.removeprefix("adm_rst:"))
        users_col.delete_one({"chat_id": target_cid})
        await query.message.edit_text(
            f"✅ ইউজার <code>{target_cid}</code>-এর সেশন ও সংরক্ষিত তথ্য রিসেট করা হয়েছে।",
            parse_mode=ParseMode.HTML,
        )
        return

    if data == "adm_back":
        if not is_owner(user_id):
            return
        docs = list(users_col.find({}, {"chat_id": 1, "github_username": 1, "github_token": 1}).limit(20))
        buttons = [
            [InlineKeyboardButton(f"👤 {d.get('chat_id')} ({d.get('github_username') or 'No GH'})", callback_data=f"adm_u:{d.get('chat_id')}")]
            for d in docs if d.get("chat_id")
        ]
        await query.message.edit_text(
            "👥 <b>ইউজার তালিকা (সর্বশেষ ২০ জন)</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return

    if data.startswith("ridx:"):
        idx_key = data.removeprefix("ridx:")
        user_doc = get_user_doc(chat_id)
        token = user_doc.get("github_token") if user_doc else None
        if not token:
            await query.message.edit_text("⚠️ সেশন শেষ হয়ে গেছে। আবার টোকেন সেট করুন।")
            return

        repo_map = context.user_data.get("repo_map") or (
            user_doc.get("repo_map") if user_doc else {}
        )
        entry = (repo_map or {}).get(idx_key)
        if not entry:
            await query.message.edit_text(
                "⚠️ রিপোজিটরির তালিকা পুরনো হয়ে গেছে। আবার <b>📂 আমার রিপোজিটরি</b> চাপুন।",
                parse_mode=ParseMode.HTML,
            )
            return

        full_name = entry.get("full_name")
        repo_id = entry.get("id")

        await play_loading_animation(query.message, duration=1.2)

        headers = get_github_headers(token)
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                res = await client.get(
                    f"https://api.github.com/repos/{full_name}", headers=headers
                )
                if res.status_code == 404 and repo_id:
                    res = await client.get(
                        f"https://api.github.com/repositories/{repo_id}", headers=headers
                    )
        except Exception as e:
            await query.message.edit_text(
                f"❌ তথ্য আনতে সমস্যা হয়েছে: <code>{html.escape(str(e))}</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        if res.status_code == 200:
            repo = res.json()
            privacy = "🔒 প্রাইভেট" if repo.get("private") else "🌐 পাবলিক"
            repo_name = html.escape(repo.get("name") or "অজানা")
            lang = html.escape(repo.get("language") or "উল্লেখ নেই")
            desc = html.escape(repo.get("description") or "কোনো বিবরণ নেই")

            info_text = (
                f"✅ <b>রিপোজিটরি বিবরণ</b>
"
                f"━━━━━━━━━━━━━━━━━━
"
                f"📁 <b>নাম:</b> <code>{repo_name}</code>
"
                f"🛡️ <b>স্ট্যাটাস:</b> {privacy}
"
                f"⭐ <b>স্টার:</b> {repo.get('stargazers_count', 0)} | 🍴 <b>ফর্ক:</b> {repo.get('forks_count', 0)}
"
                f"💻 <b>ল্যাঙ্গুয়েজ:</b> {lang}
"
                f"📝 <b>বিবরণ:</b> {desc}"
            )
            keyboard = [
                [InlineKeyboardButton("🌐 ব্রাউজারে খুলুন", url=repo["html_url"])]
            ]
            await query.message.edit_text(
                info_text,
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
        else:
            err = extract_github_error(res)
            await query.message.edit_text(
                f"❌ রিপোজিটরির তথ্য পাওয়া যায়নি।
<code>{err}</code>",
                parse_mode=ParseMode.HTML,
            )


def main():
    server_thread = Thread(target=run_web_server, daemon=True)
    server_thread.start()
    logger.info(f"🌐 হেলথ-চেক সার্ভার পোর্ট {PORT}-এ চালু হয়েছে।")

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats_cmd))
    app.add_handler(CommandHandler("users", users_cmd))
    app.add_handler(CommandHandler("broadcast", broadcast_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_messages))
    app.add_handler(CallbackQueryHandler(handle_callback_query))

    logger.info("🤖 Telegram বট চালু হয়েছে...")
    app.run_polling()


if __name__ == "__main__":
    main()
