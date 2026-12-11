# -*- coding: utf-8 -*-
"""
SMM Panel Auto View + Reaction Bot  (python-telegram-bot 20.7)
ENV: BOT_TOKEN, OWNER_ID, ADMIN_IDS (comma separated, optional),
     FEE_PER_POST (optional, default 0), DB_PATH (optional), PAY_INFO (optional)
"""
import os, io, csv, sqlite3, random, asyncio, logging, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
import httpx
from telegram import (Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M,
                      ReplyKeyboardMarkup, ReplyKeyboardRemove, KeyboardButton,
                      KeyboardButtonRequestChat)
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler, MessageHandler,
                          ChatMemberHandler, ContextTypes, filters)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("smmbot")

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
FEE_PER_POST = float(os.environ.get("FEE_PER_POST", "0"))
DB_PATH = os.environ.get("DB_PATH", "smm_bot.db")
PAY_INFO = os.environ.get("PAY_INFO", "পেমেন্ট করার তথ্য জানতে Owner এর সাথে যোগাযোগ করুন।")

# ---------------- DB ----------------
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
lock = threading.Lock()


def q(sql, args=(), one=False, commit=False):
    with lock:
        cur = db.execute(sql, args)
        if commit:
            db.commit()
        if one:
            return cur.fetchone()
        return cur.fetchall()


def init_db():
    q("""CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY, username TEXT, name TEXT, joined INTEGER, banned INTEGER DEFAULT 0,
        panel_url TEXT, api_key TEXT, views_on INTEGER DEFAULT 1, react_on INTEGER DEFAULT 1,
        v_min INTEGER DEFAULT 100, v_max INTEGER DEFAULT 200, r_min INTEGER DEFAULT 10, r_max INTEGER DEFAULT 30,
        v_service TEXT, r_service TEXT, wallet REAL DEFAULT 0, last_warn INTEGER DEFAULT 0)""", commit=True)
    q("""CREATE TABLE IF NOT EXISTS channels(
        chat_id INTEGER PRIMARY KEY, username TEXT, title TEXT, user_id INTEGER, last_check INTEGER DEFAULT 0)""", commit=True)
    q("""CREATE TABLE IF NOT EXISTS orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, chat_id INTEGER, msg_id INTEGER,
        kind TEXT, qty INTEGER, order_id TEXT, status TEXT, err TEXT, ts INTEGER)""", commit=True)
    q("""CREATE TABLE IF NOT EXISTS tickets(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, text TEXT, status TEXT DEFAULT 'open', ts INTEGER)""", commit=True)
    q("""CREATE TABLE IF NOT EXISTS funds(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount REAL, trx TEXT, status TEXT DEFAULT 'pending', ts INTEGER)""", commit=True)
    q("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)", commit=True)


def get_setting(k, default):
    r = q("SELECT v FROM settings WHERE k=?", (k,), one=True)
    return r["v"] if r else default


def set_setting(k, v):
    q("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, str(v)), commit=True)


def limits():
    return int(get_setting("limit_min", 10)), int(get_setting("limit_max", 100000))


def is_owner(uid): return uid == OWNER_ID
def is_admin(uid): return uid == OWNER_ID or uid in ADMIN_IDS
def staff_ids(): return {a for a in ({OWNER_ID} | ADMIN_IDS) if a}
def get_user(uid): return q("SELECT * FROM users WHERE id=?", (uid,), one=True)


def mask(k):
    if not k:
        return "-"
    return k[:4] + "****" + k[-3:] if len(k) > 8 else "****"


def ensure_user(u):
    if not get_user(u.id):
        q("INSERT INTO users(id,username,name,joined) VALUES(?,?,?,?)",
          (u.id, u.username or "", u.full_name, int(time.time())), commit=True)
    else:
        q("UPDATE users SET username=?, name=? WHERE id=?", (u.username or "", u.full_name, u.id), commit=True)


def save_channel(chat, uid):
    q("INSERT OR REPLACE INTO channels(chat_id,username,title,user_id,last_check) VALUES(?,?,?,?,?)",
      (chat.id, chat.username, chat.title, uid, int(time.time())), commit=True)


# ---------------- SMM panel API ----------------
async def panel(url, key, **params):
    data = {"key": key, **params}
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
            r = await c.post(url, data=data)
            return r.json()
    except Exception as e:
        return {"error": str(e)[:200]}


async def panel_balance(user):
    r = await panel(user["panel_url"], user["api_key"], action="balance")
    if isinstance(r, dict) and "balance" in r:
        try:
            return float(r["balance"]), r.get("currency", "")
        except Exception:
            return None, r.get("currency", "")
    return None, str(r.get("error", "unknown error")) if isinstance(r, dict) else "unknown error"


# ---------------- Menus ----------------
def main_menu(uid):
    rows = [
        [B("🔑 API Key", callback_data="api"), B("📢 আমার চ্যানেল", callback_data="chans")],
        [B("⚙️ সেটিংস", callback_data="set"), B("💰 ব্যালেন্স", callback_data="bal")],
        [B("➕ ফান্ড অ্যাড", callback_data="fund"), B("📊 আমার স্ট্যাটাস", callback_data="stats")],
        [B("🆘 সাপোর্ট / সমস্যা", callback_data="sup")],
    ]
    if is_admin(uid):
        rows.append([B("🛠 Admin Panel", callback_data="adm")])
    return M(rows)


def home_text(uid):
    u = get_user(uid)
    if not u:
        return "🏠 মেইন মেনু"
    n = q("SELECT COUNT(*) c FROM channels WHERE user_id=?", (uid,), one=True)["c"]
    ck = lambda b: "✅" if b else "❌"
    return ("🏠 মেইন মেনু\n\nসেটআপ স্ট্যাটাস:\n"
            f"{ck(u['api_key'])} API Key\n"
            f"{ck(u['v_service'] or u['r_service'])} সার্ভিস ID (সেটিংসে)\n"
            f"{ck(n)} চ্যানেল ({n}টি)")


def back_btn(): return M([[B("⬅️ মেনু", callback_data="home")]])
def adm_back(): return M([[B("⬅️ Admin", callback_data="adm")]])


async def show_home(update, ctx):
    uid = update.effective_user.id
    try:
        await update.callback_query.edit_message_text(home_text(uid), reply_markup=main_menu(uid))
    except Exception:
        await ctx.bot.send_message(uid, home_text(uid), reply_markup=main_menu(uid))


def settings_view(uid):
    u = get_user(uid)
    lo, hi = limits()
    txt = (f"⚙️ সেটিংস\n\n"
           f"👁 ভিউ: {'ON' if u['views_on'] else 'OFF'} | পরিমাণ {u['v_min']}-{u['v_max']} | সার্ভিস ID: {u['v_service'] or '-'}\n"
           f"❤️ রিয়াকশন: {'ON' if u['react_on'] else 'OFF'} | পরিমাণ {u['r_min']}-{u['r_max']} | সার্ভিস ID: {u['r_service'] or '-'}\n\n"
           f"সিস্টেম লিমিট: {lo} - {hi} (প্রতি পোস্টে)")
    kb = [
        [B(f"👁 ভিউ {'OFF করুন' if u['views_on'] else 'ON করুন'}", callback_data="tg_v"),
         B(f"❤️ রিয়াকশন {'OFF করুন' if u['react_on'] else 'ON করুন'}", callback_data="tg_r")],
        [B("👁 ভিউ পরিমাণ", callback_data="s_vq"), B("❤️ রিয়াকশন পরিমাণ", callback_data="s_rq")],
        [B("👁 ভিউ সার্ভিস ID", callback_data="s_vs"), B("❤️ রিয়াকশন সার্ভিস ID", callback_data="s_rs")],
        [B("⬅️ মেনু", callback_data="home")]]
    return txt, M(kb)


async def safe_send(ctx, uid, text, **kw):
    try:
        await ctx.bot.send_message(uid, text, **kw)
        return True
    except Exception as e:
        log.warning("send fail %s: %s", uid, e)
        return False


# ---------------- Channel linking ----------------
async def link_channel(ctx, uid, ref):
    """ref = @username or chat_id. Returns (ok, message)."""
    try:
        chat = await ctx.bot.get_chat(ref)
        if chat.type != "channel":
            return False, "❌ এটি চ্যানেল না।"
        me = await ctx.bot.get_chat_member(chat.id, ctx.bot.id)
        if me.status != "administrator":
            return False, "❌ বট এই চ্যানেলে Admin না। আগে বটকে Admin বানান।"
        mem = await ctx.bot.get_chat_member(chat.id, uid)
        if mem.status not in ("creator", "administrator"):
            return False, "❌ আপনি এই চ্যানেলের Admin/Owner না।"
    except Exception as e:
        return False, f"❌ চ্যানেল পাওয়া যায়নি বা বট Admin না।\n{str(e)[:100]}"
    if not chat.username:
        return False, "❌ চ্যানেলটি পাবলিক (ইউজারনেম আছে) হতে হবে।"
    old = q("SELECT user_id FROM channels WHERE chat_id=?", (chat.id,), one=True)
    if old and old["user_id"] != uid:
        for a in staff_ids():
            await safe_send(ctx, a, f"⚠️ চ্যানেল দাবির চেষ্টা: @{chat.username} আগে ইউজার {old['user_id']} এর, এখন ইউজার {uid} চেষ্টা করেছে।")
        return False, "❌ এই চ্যানেল অন্য ইউজারের সাথে লিংক করা আছে।"
    save_channel(chat, uid)
    return True, f"✅ চ্যানেল লিংক হয়েছে: {chat.title} (@{chat.username})"


async def on_my_chat_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    m = update.my_chat_member
    if not m or m.chat.type != "channel":
        return
    chat, status = m.chat, m.new_chat_member.status
    ch = q("SELECT * FROM channels WHERE chat_id=?", (chat.id,), one=True)
    if status in ("left", "kicked"):
        if ch:
            q("DELETE FROM channels WHERE chat_id=?", (chat.id,), commit=True)
            await safe_send(ctx, ch["user_id"], f"⚠️ বটকে {chat.title} থেকে সরানো হয়েছে, তাই চ্যানেল আনলিংক হয়েছে।")
        return
    if status != "administrator":
        return
    adder = m.from_user
    if adder.is_bot:
        return
    ensure_user(adder)
    u = get_user(adder.id)
    if u["banned"]:
        return
    if not chat.username:
        return await safe_send(ctx, adder.id, f"⚠️ {chat.title} চ্যানেলটি পাবলিক করুন (ইউজারনেম দিন), তারপর বটে আবার চ্যানেল অ্যাড করুন।")
    if ch and ch["user_id"] != adder.id:
        await safe_send(ctx, adder.id, "❌ এই চ্যানেল অন্য ইউজারের সাথে লিংক করা আছে।")
        for a in staff_ids():
            await safe_send(ctx, a, f"⚠️ চ্যানেল দাবির চেষ্টা: @{chat.username} আগে {ch['user_id']} এর, এখন {adder.id} চেষ্টা করেছে।")
        return
    save_channel(chat, adder.id)
    extra = "" if u["api_key"] else "\n\nএখন 🔑 API Key অ্যাড করুন।"
    await safe_send(ctx, adder.id, f"✅ অটো লিংক সম্পন্ন: {chat.title} (@{chat.username}){extra}", reply_markup=main_menu(adder.id))


# ---------------- Commands ----------------
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ensure_user(update.effective_user)
    uid = update.effective_user.id
    if get_user(uid)["banned"]:
        return await update.message.reply_text("⛔ আপনাকে ব্যান করা হয়েছে।")
    ctx.user_data.clear()
    await update.message.reply_text(
        "👋 স্বাগতম!\n\nআপনার চ্যানেলে নতুন পোস্ট দিলেই আপনার নিজের SMM প্যানেল থেকে অটো ভিউ ও রিয়াকশন যাবে।\n\n"
        "শুরু করতে:\n1️⃣ 🔑 API Key অ্যাড করুন\n"
        "2️⃣ বটকে চ্যানেলে Admin বানান (অটো লিংক হবে) অথবা 📢 আমার চ্যানেল থেকে অ্যাড করুন\n"
        "3️⃣ ⚙️ সেটিংসে সার্ভিস ID ও পরিমাণ দিন\n\nএকবার সেটআপ করলেই কাজ শেষ ✅")
    await update.message.reply_text(home_text(uid), reply_markup=main_menu(uid))


# ---------------- Callbacks ----------------
async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    cq = update.callback_query
    await cq.answer()
    uid = cq.from_user.id
    ensure_user(cq.from_user)
    u = get_user(uid)
    if u["banned"]:
        return await cq.edit_message_text("⛔ আপনাকে ব্যান করা হয়েছে।")
    d = cq.data
    ctx.user_data.pop("st", None)

    if d == "home":
        return await show_home(update, ctx)

    if d == "api":
        st = "✅ কানেক্টেড" if u["api_key"] else "❌ নেই"
        txt = f"🔑 API Key: {st}\nPanel URL: {u['panel_url'] or '-'}"
        kb = [[B("➕ API Key অ্যাড / পরিবর্তন", callback_data="api_add")]]
        if u["api_key"]:
            kb.append([B("🗑 API Key মুছুন", callback_data="api_del")])
        kb.append([B("⬅️ মেনু", callback_data="home")])
        return await cq.edit_message_text(txt, reply_markup=M(kb))

    if d == "api_add":
        ctx.user_data["st"] = "api_url"
        return await cq.edit_message_text("🌐 আপনার SMM প্যানেলের API URL পাঠান\nউদাহরণ: https://example.com/api/v2", reply_markup=back_btn())

    if d == "api_del":
        q("UPDATE users SET api_key=NULL, panel_url=NULL WHERE id=?", (uid,), commit=True)
        return await cq.edit_message_text("🗑 API Key মুছে ফেলা হয়েছে।", reply_markup=back_btn())

    if d == "chans":
        rows = q("SELECT * FROM channels WHERE user_id=?", (uid,))
        txt = "📢 আপনার চ্যানেল:\n" + ("\n".join(f"• {r['title']} (@{r['username']})" for r in rows) if rows else "কোনো চ্যানেল নেই")
        kb = [[B("➕ চ্যানেল অ্যাড", callback_data="chan_add")]]
        for r in rows:
            kb.append([B(f"🗑 {r['title']}", callback_data=f"chan_del:{r['chat_id']}")])
        kb.append([B("⬅️ মেনু", callback_data="home")])
        return await cq.edit_message_text(txt, reply_markup=M(kb))

    if d == "chan_add":
        ctx.user_data["st"] = "chan"
        await cq.edit_message_text(
            "📢 চ্যানেল অ্যাড করার ৩টি উপায়:\n\n"
            "1️⃣ বটকে আপনার চ্যানেলে Admin বানান, অটো লিংক হয়ে যাবে\n"
            "2️⃣ নিচের বাটনে ট্যাপ করে চ্যানেল সিলেক্ট করুন\n"
            "3️⃣ চ্যানেলের @ইউজারনেম লিখে পাঠান\n\n"
            "🔒 যে ইউজার চ্যানেল লিংক করবে, চ্যানেল শুধু তার অ্যাকাউন্টেই কাজ করবে।\n"
            "⚠️ চ্যানেল পাবলিক হতে হবে।", reply_markup=back_btn())
        kb = ReplyKeyboardMarkup(
            [[KeyboardButton("📢 চ্যানেল সিলেক্ট করুন", request_chat=KeyboardButtonRequestChat(
                request_id=1, chat_is_channel=True, chat_has_username=True, bot_is_member=True))]],
            resize_keyboard=True, one_time_keyboard=True)
        return await ctx.bot.send_message(uid, "👇 এখান থেকে চ্যানেল বেছে নিন:", reply_markup=kb)

    if d.startswith("chan_del:"):
        q("DELETE FROM channels WHERE chat_id=? AND user_id=?", (int(d.split(":")[1]), uid), commit=True)
        return await cq.edit_message_text("🗑 চ্যানেল রিমুভ হয়েছে।", reply_markup=back_btn())

    if d == "set":
        txt, kb = settings_view(uid)
        return await cq.edit_message_text(txt, reply_markup=kb)

    if d in ("tg_v", "tg_r"):
        col = "views_on" if d == "tg_v" else "react_on"
        q(f"UPDATE users SET {col}=1-{col} WHERE id=?", (uid,), commit=True)
        txt, kb = settings_view(uid)
        return await cq.edit_message_text(txt, reply_markup=kb)

    if d in ("s_vq", "s_rq"):
        ctx.user_data["st"] = d
        return await cq.edit_message_text("পরিমাণ পাঠান, যেমন: 100-300 (সর্বনিম্ন-সর্বোচ্চ)", reply_markup=back_btn())

    if d in ("s_vs", "s_rs"):
        ctx.user_data["st"] = d
        return await cq.edit_message_text("আপনার প্যানেলের সার্ভিস ID পাঠান (শুধু সংখ্যা)", reply_markup=back_btn())

    if d == "bal":
        txt = f"💼 বট ফান্ড ব্যালেন্স: {u['wallet']:.2f}\n"
        if u["api_key"]:
            b, cur = await panel_balance(u)
            txt += f"🏦 প্যানেল ব্যালেন্স: {b} {cur}" if b is not None else f"⚠️ প্যানেল ব্যালেন্স আনা যায়নি: {cur}"
        else:
            txt += "🏦 প্যানেল ব্যালেন্স: API Key অ্যাড করা নেই"
        return await cq.edit_message_text(txt, reply_markup=back_btn())

    if d == "fund":
        ctx.user_data["st"] = "fund_amt"
        return await cq.edit_message_text(f"{PAY_INFO}\n\nকত টাকা অ্যাড করতে চান? (সংখ্যা লিখুন)", reply_markup=back_btn())

    if d == "stats":
        n_ch = q("SELECT COUNT(*) c FROM channels WHERE user_id=?", (uid,), one=True)["c"]
        ok = q("SELECT COUNT(*) c FROM orders WHERE user_id=? AND status='ok'", (uid,), one=True)["c"]
        bad = q("SELECT COUNT(*) c FROM orders WHERE user_id=? AND status='fail'", (uid,), one=True)["c"]
        last = q("SELECT kind,qty,status,err FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 5", (uid,))
        txt = f"📊 চ্যানেল: {n_ch}\n✅ সফল অর্ডার: {ok}\n❌ ব্যর্থ অর্ডার: {bad}\n\nশেষ ৫টি:\n"
        txt += "\n".join(f"• {r['kind']} {r['qty']} - {r['status']} {r['err'] or ''}" for r in last) or "কিছু নেই"
        return await cq.edit_message_text(txt, reply_markup=back_btn())

    if d == "sup":
        ctx.user_data["st"] = "ticket"
        return await cq.edit_message_text("🆘 আপনার সমস্যাটি লিখে পাঠান। Owner/Admin দেখে সমাধান করবে।", reply_markup=back_btn())

    # ---------- Admin / Owner ----------
    if d.startswith("adm") or d.startswith("fa:") or d.startswith("tk:"):
        if not is_admin(uid):
            return
        owner_only = ("adm_chans", "adm_orders", "adm_export", "adm_backup")
        if d in owner_only and not is_owner(uid):
            return await cq.edit_message_text("⛔ এটি শুধু Owner এর জন্য।", reply_markup=adm_back())

        if d == "adm":
            kb = [[B("📈 স্ট্যাটিস্টিক্স", callback_data="adm_stats"), B("👥 ইউজার লিস্ট", callback_data="adm_users")],
                  [B("🆘 ওপেন সমস্যা", callback_data="adm_tk"), B("💳 পেন্ডিং ফান্ড", callback_data="adm_fund")],
                  [B("📣 ব্রডকাস্ট", callback_data="adm_bc")]]
            txt = ("🛠 Admin Panel\n\nকমান্ড:\n/user ID\n/ban ID\n/unban ID\n/reply টিকেটID মেসেজ\n"
                   "/addfund ID পরিমাণ\n/unlink @চ্যানেল")
            if is_owner(uid):
                kb += [[B("📢 সব চ্যানেল", callback_data="adm_chans"), B("🧾 সব অর্ডার", callback_data="adm_orders")],
                       [B("📤 CSV এক্সপোর্ট", callback_data="adm_export"), B("🗄 ব্যাকআপ নিন", callback_data="adm_backup")]]
                txt += "\n\nOwner:\n/limits মিন ম্যাক্স\n/backup\nডাটাবেস রিস্টোর: .db ফাইল পাঠিয়ে ক্যাপশনে /restore লিখুন"
            kb.append([B("⬅️ মেনু", callback_data="home")])
            return await cq.edit_message_text(txt, reply_markup=M(kb))

        if d == "adm_stats":
            g = lambda s, a=(): q(s, a, one=True)["c"]
            tu = g("SELECT COUNT(*) c FROM users")
            ak = g("SELECT COUNT(*) c FROM users WHERE api_key IS NOT NULL AND api_key!=''")
            tc = g("SELECT COUNT(*) c FROM channels")
            ok = g("SELECT COUNT(*) c FROM orders WHERE status='ok'")
            bad = g("SELECT COUNT(*) c FROM orders WHERE status='fail'")
            bn = g("SELECT COUNT(*) c FROM users WHERE banned=1")
            tk = g("SELECT COUNT(*) c FROM tickets WHERE status='open'")
            day = g("SELECT COUNT(DISTINCT user_id) c FROM orders WHERE ts>?", (int(time.time()) - 86400,))
            txt = (f"📈 মোট মেম্বার: {tu}\n🔑 API Key লাগিয়েছে: {ak}\n📢 মোট চ্যানেল: {tc}\n"
                   f"🟢 গত ২৪ ঘণ্টায় একটিভ: {day}\n✅ সফল অর্ডার: {ok}\n❌ ব্যর্থ অর্ডার: {bad}\n"
                   f"⛔ ব্যান: {bn}\n🆘 ওপেন সমস্যা: {tk}")
            return await cq.edit_message_text(txt, reply_markup=adm_back())

        if d == "adm_users":
            rows = q("SELECT id,username,name,api_key,banned FROM users ORDER BY joined DESC LIMIT 30")
            txt = "👥 শেষ ৩০ জন:\n" + "\n".join(
                f"{'⛔' if r['banned'] else ('🔑' if r['api_key'] else '▫️')} {r['id']} @{r['username']} {r['name']}" for r in rows)
            return await cq.edit_message_text(txt[:3900] + "\n\nবিস্তারিত: /user ID", reply_markup=adm_back())

        if d == "adm_tk":
            rows = q("SELECT * FROM tickets WHERE status='open' ORDER BY id DESC LIMIT 15")
            if not rows:
                return await cq.edit_message_text("কোনো ওপেন সমস্যা নেই ✅", reply_markup=adm_back())
            txt = "🆘 ওপেন সমস্যা:\n\n" + "\n\n".join(f"#{r['id']} (ইউজার {r['user_id']})\n{r['text'][:300]}" for r in rows)
            kb = [[B(f"✔️ #{r['id']} ক্লোজ", callback_data=f"tk:{r['id']}")] for r in rows]
            kb.append([B("⬅️ Admin", callback_data="adm")])
            return await cq.edit_message_text(txt[:3900] + "\n\nউত্তর দিতে: /reply টিকেটID মেসেজ", reply_markup=M(kb))

        if d.startswith("tk:"):
            q("UPDATE tickets SET status='closed' WHERE id=?", (int(d.split(":")[1]),), commit=True)
            return await cq.edit_message_text("✔️ ক্লোজ করা হয়েছে।", reply_markup=adm_back())

        if d == "adm_fund":
            rows = q("SELECT * FROM funds WHERE status='pending' ORDER BY id DESC LIMIT 15")
            if not rows:
                return await cq.edit_message_text("কোনো পেন্ডিং ফান্ড নেই ✅", reply_markup=adm_back())
            kb, txt = [], "💳 পেন্ডিং ফান্ড:\n"
            for r in rows:
                txt += f"\n#{r['id']} ইউজার {r['user_id']} | {r['amount']} | TRX: {r['trx']}"
                kb.append([B(f"✅ #{r['id']}", callback_data=f"fa:ok:{r['id']}"), B(f"❌ #{r['id']}", callback_data=f"fa:no:{r['id']}")])
            kb.append([B("⬅️ Admin", callback_data="adm")])
            return await cq.edit_message_text(txt[:3900], reply_markup=M(kb))

        if d.startswith("fa:"):
            _, act, fid = d.split(":")
            f = q("SELECT * FROM funds WHERE id=? AND status='pending'", (int(fid),), one=True)
            if not f:
                return await cq.edit_message_text("এটি আগেই প্রসেস হয়েছে।", reply_markup=adm_back())
            if act == "ok":
                q("UPDATE funds SET status='approved' WHERE id=?", (f["id"],), commit=True)
                q("UPDATE users SET wallet=wallet+? WHERE id=?", (f["amount"], f["user_id"]), commit=True)
                await safe_send(ctx, f["user_id"], f"✅ আপনার {f['amount']} ফান্ড অ্যাড হয়েছে।")
            else:
                q("UPDATE funds SET status='rejected' WHERE id=?", (f["id"],), commit=True)
                await safe_send(ctx, f["user_id"], f"❌ আপনার {f['amount']} ফান্ড রিকোয়েস্ট রিজেক্ট হয়েছে।")
            return await cq.edit_message_text("✔️ সম্পন্ন।", reply_markup=adm_back())

        if d == "adm_bc":
            ctx.user_data["st"] = "bc"
            return await cq.edit_message_text("📣 সবাইকে যে মেসেজ পাঠাতে চান লিখুন:", reply_markup=adm_back())

        if d == "adm_chans":
            rows = q("""SELECT c.chat_id, c.username, c.title, c.user_id, u.username un FROM channels c
                        LEFT JOIN users u ON u.id=c.user_id ORDER BY c.rowid DESC LIMIT 60""")
            txt = f"📢 সব চ্যানেল ({len(rows)}):\n\n" + "\n".join(
                f"@{r['username']} → ইউজার {r['user_id']} @{r['un']}" for r in rows) if rows else "কোনো চ্যানেল নেই"
            return await cq.edit_message_text(txt[:3900], reply_markup=adm_back())

        if d == "adm_orders":
            rows = q("SELECT * FROM orders ORDER BY id DESC LIMIT 25")
            txt = "🧾 শেষ ২৫ অর্ডার:\n\n" + "\n".join(
                f"{'✅' if r['status']=='ok' else '❌'} ইউজার {r['user_id']} | {r['kind']} {r['qty']} | msg {r['msg_id']} {r['err'] or ''}" for r in rows) if rows else "কোনো অর্ডার নেই"
            return await cq.edit_message_text(txt[:3900], reply_markup=adm_back())

        if d == "adm_export":
            await send_csv(ctx, uid)
            return await cq.edit_message_text("📤 CSV ফাইল পাঠানো হয়েছে।", reply_markup=adm_back())

        if d == "adm_backup":
            await send_db(ctx, uid, "🗄 ম্যানুয়াল ব্যাকআপ")
            return await cq.edit_message_text("🗄 ব্যাকআপ পাঠানো হয়েছে।", reply_markup=adm_back())


# ---------------- Backup / Export / Restore ----------------
async def send_db(ctx, uid, caption):
    tmp = DB_PATH + ".bak"
    try:
        with lock:
            db.commit()
            dst = sqlite3.connect(tmp)
            db.backup(dst)
            dst.close()
        with open(tmp, "rb") as f:
            await ctx.bot.send_document(uid, document=f, filename="smm_bot_backup.db", caption=caption)
    except Exception as e:
        log.error("backup fail: %s", e)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


async def job_backup(ctx: ContextTypes.DEFAULT_TYPE):
    if OWNER_ID:
        await send_db(ctx, OWNER_ID, "🗄 অটো ব্যাকআপ (প্রতি ৬ ঘণ্টায়)। রিস্টোর করতে এই ফাইল পাঠিয়ে ক্যাপশনে /restore লিখুন।")


async def send_csv(ctx, uid):
    def make(headers, rows):
        s = io.StringIO()
        w = csv.writer(s)
        w.writerow(headers)
        w.writerows(rows)
        return io.BytesIO(("\ufeff" + s.getvalue()).encode("utf-8"))
    users = q("SELECT * FROM users")
    b1 = make(["id", "username", "name", "banned", "panel_url", "api_key_masked", "wallet", "v_service", "r_service"],
              [[r["id"], r["username"], r["name"], r["banned"], r["panel_url"], mask(r["api_key"]), r["wallet"], r["v_service"], r["r_service"]] for r in users])
    orders = q("SELECT * FROM orders")
    b2 = make(["id", "user_id", "chat_id", "msg_id", "kind", "qty", "order_id", "status", "err", "ts"],
              [[r["id"], r["user_id"], r["chat_id"], r["msg_id"], r["kind"], r["qty"], r["order_id"], r["status"], r["err"], r["ts"]] for r in orders])
    await ctx.bot.send_document(uid, document=b1, filename="users.csv")
    await ctx.bot.send_document(uid, document=b2, filename="orders.csv")


async def do_restore(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    global db
    tmp = DB_PATH + ".restore"
    f = await update.message.document.get_file()
    await f.download_to_drive(tmp)
    try:
        t = sqlite3.connect(tmp)
        t.execute("SELECT COUNT(*) FROM users")
        t.close()
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        return await update.message.reply_text("❌ এটি বৈধ ব্যাকআপ ফাইল না।")
    with lock:
        db.close()
        os.replace(tmp, DB_PATH)
        db = sqlite3.connect(DB_PATH, check_same_thread=False)
        db.row_factory = sqlite3.Row
    init_db()
    await update.message.reply_text("✅ ডাটাবেস রিস্টোর সম্পন্ন।")


# ---------------- Text / private message router ----------------
def parse_range(t):
    try:
        a, b = [int(x) for x in t.replace(" ", "").split("-")]
        return (a, b) if a <= b else (b, a)
    except Exception:
        return None


async def on_private(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    uid = update.effective_user.id
    ensure_user(update.effective_user)
    u = get_user(uid)
    if u["banned"]:
        return
    if msg.chat_shared:
        ok, text = await link_channel(ctx, uid, msg.chat_shared.chat_id)
        ctx.user_data.pop("st", None)
        await ctx.bot.send_message(uid, text, reply_markup=ReplyKeyboardRemove())
        return await ctx.bot.send_message(uid, home_text(uid), reply_markup=main_menu(uid))
    if msg.document and is_owner(uid) and (msg.caption or "").strip().lower().startswith("/restore"):
        return await do_restore(update, ctx)
    if not msg.text:
        return

    st = ctx.user_data.get("st")
    t = msg.text.strip()
    if not st:
        return await msg.reply_text("মেনু খুলতে /start দিন।")

    if st == "api_url":
        if not t.startswith("http"):
            return await msg.reply_text("❌ সঠিক URL দিন (http/https দিয়ে শুরু)।")
        ctx.user_data["panel_url"] = t
        ctx.user_data["st"] = "api_key"
        return await msg.reply_text("🔑 এবার আপনার API Key পাঠান:")

    if st == "api_key":
        url = ctx.user_data.get("panel_url")
        b, cur = await panel_balance({"panel_url": url, "api_key": t})
        try:
            await msg.delete()
        except Exception:
            pass
        if b is None:
            ctx.user_data.pop("st", None)
            return await ctx.bot.send_message(uid, f"❌ API Key কাজ করেনি: {cur}\nURL/Key আবার চেক করুন।", reply_markup=back_btn())
        q("UPDATE users SET panel_url=?, api_key=? WHERE id=?", (url, t, uid), commit=True)
        ctx.user_data.clear()
        await ctx.bot.send_message(uid, f"✅ API Key কানেক্টেড!\nপ্যানেল ব্যালেন্স: {b} {cur}")
        await ctx.bot.send_message(uid, home_text(uid), reply_markup=main_menu(uid))
        for a in staff_ids():
            await safe_send(ctx, a, f"🔔 নতুন API Key কানেক্ট: {uid} @{u['username']}")
        return

    if st == "chan":
        uname = t.replace("https://t.me/", "").lstrip("@").strip()
        ok, text = await link_channel(ctx, uid, "@" + uname)
        if ok:
            ctx.user_data.clear()
        await ctx.bot.send_message(uid, text, reply_markup=ReplyKeyboardRemove())
        if ok:
            await ctx.bot.send_message(uid, home_text(uid), reply_markup=main_menu(uid))
        return

    if st in ("s_vq", "s_rq"):
        r = parse_range(t)
        lo, hi = limits()
        if not r:
            return await msg.reply_text("❌ ফরম্যাট: 100-300")
        if r[0] < lo or r[1] > hi:
            return await msg.reply_text(f"❌ সিস্টেম লিমিট {lo}-{hi} এর মধ্যে দিন।")
        cols = ("v_min", "v_max") if st == "s_vq" else ("r_min", "r_max")
        q(f"UPDATE users SET {cols[0]}=?, {cols[1]}=? WHERE id=?", (r[0], r[1], uid), commit=True)
        ctx.user_data.clear()
        return await msg.reply_text("✅ সেভ হয়েছে।", reply_markup=main_menu(uid))

    if st in ("s_vs", "s_rs"):
        if not t.isdigit():
            return await msg.reply_text("❌ শুধু সংখ্যা দিন।")
        col = "v_service" if st == "s_vs" else "r_service"
        q(f"UPDATE users SET {col}=? WHERE id=?", (t, uid), commit=True)
        ctx.user_data.clear()
        return await msg.reply_text("✅ সেভ হয়েছে।", reply_markup=main_menu(uid))

    if st == "fund_amt":
        try:
            amt = float(t)
            assert amt > 0
        except Exception:
            return await msg.reply_text("❌ সঠিক পরিমাণ লিখুন।")
        ctx.user_data["amt"] = amt
        ctx.user_data["st"] = "fund_trx"
        return await msg.reply_text("পেমেন্টের Transaction ID / রেফারেন্স পাঠান:")

    if st == "fund_trx":
        amt = ctx.user_data.get("amt", 0)
        q("INSERT INTO funds(user_id,amount,trx,ts) VALUES(?,?,?,?)", (uid, amt, t[:100], int(time.time())), commit=True)
        ctx.user_data.clear()
        for a in staff_ids():
            await safe_send(ctx, a, f"💳 নতুন ফান্ড রিকোয়েস্ট\nইউজার: {uid} @{u['username']}\nপরিমাণ: {amt}\nTRX: {t[:100]}\nAdmin Panel > পেন্ডিং ফান্ড")
        return await msg.reply_text("✅ রিকোয়েস্ট পাঠানো হয়েছে। অনুমোদনের পর ব্যালেন্সে যোগ হবে।", reply_markup=main_menu(uid))

    if st == "ticket":
        q("INSERT INTO tickets(user_id,text,ts) VALUES(?,?,?)", (uid, t[:1500], int(time.time())), commit=True)
        tid = q("SELECT last_insert_rowid() i", one=True)["i"]
        ctx.user_data.clear()
        for a in staff_ids():
            await safe_send(ctx, a, f"🆘 নতুন সমস্যা #{tid}\nইউজার: {uid} @{u['username']}\n\n{t[:1500]}\n\nউত্তর: /reply {tid} মেসেজ")
        return await msg.reply_text(f"✅ সমস্যা জমা হয়েছে (#{tid})। শীঘ্রই উত্তর পাবেন।", reply_markup=main_menu(uid))

    if st == "bc" and is_admin(uid):
        ctx.user_data.clear()
        ok = 0
        for r in q("SELECT id FROM users WHERE banned=0"):
            if await safe_send(ctx, r["id"], "📣 " + t):
                ok += 1
            await asyncio.sleep(0.05)
        return await msg.reply_text(f"✅ {ok} জনকে পাঠানো হয়েছে।")


# ---------------- Admin commands ----------------
def admin_only(fn):
    async def w(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not is_admin(update.effective_user.id):
            return
        return await fn(update, ctx)
    return w


def owner_only_cmd(fn):
    async def w(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if not is_owner(update.effective_user.id):
            return
        return await fn(update, ctx)
    return w


@admin_only
async def cmd_user(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        return await update.message.reply_text("ব্যবহার: /user ID")
    uid = int(ctx.args[0])
    u = get_user(uid)
    if not u:
        return await update.message.reply_text("ইউজার পাওয়া যায়নি।")
    chs = q("SELECT username FROM channels WHERE user_id=?", (uid,))
    ok = q("SELECT COUNT(*) c FROM orders WHERE user_id=? AND status='ok'", (uid,), one=True)["c"]
    bad = q("SELECT COUNT(*) c FROM orders WHERE user_id=? AND status='fail'", (uid,), one=True)["c"]
    last = q("SELECT kind,qty,status,err FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 5", (uid,))
    bal_txt = "-"
    if u["api_key"]:
        b, cur = await panel_balance(u)
        bal_txt = f"{b} {cur}" if b is not None else f"ত্রুটি: {cur}"
    key_line = f"API Key: {mask(u['api_key'])}" if is_owner(update.effective_user.id) else f"API Key: {'আছে' if u['api_key'] else 'নেই'}"
    txt = (f"👤 {u['name']} @{u['username']} ({uid})\nব্যান: {'হ্যাঁ' if u['banned'] else 'না'}\n"
           f"{key_line} | প্যানেল: {u['panel_url'] or '-'}\nপ্যানেল ব্যালেন্স: {bal_txt}\n"
           f"বট ফান্ড: {u['wallet']:.2f}\nচ্যানেল: {', '.join('@'+c['username'] for c in chs) or '-'}\n"
           f"ভিউ: {'ON' if u['views_on'] else 'OFF'} {u['v_min']}-{u['v_max']} (সার্ভিস {u['v_service']})\n"
           f"রিয়াকশন: {'ON' if u['react_on'] else 'OFF'} {u['r_min']}-{u['r_max']} (সার্ভিস {u['r_service']})\n"
           f"✅ {ok} | ❌ {bad}\n\nশেষ অর্ডার:\n" +
           "\n".join(f"• {r['kind']} {r['qty']} {r['status']} {r['err'] or ''}" for r in last))
    await update.message.reply_text(txt[:4000])


@admin_only
async def cmd_ban(update, ctx):
    if ctx.args and ctx.args[0].isdigit():
        q("UPDATE users SET banned=1 WHERE id=?", (int(ctx.args[0]),), commit=True)
        await update.message.reply_text("⛔ ব্যান করা হয়েছে।")


@admin_only
async def cmd_unban(update, ctx):
    if ctx.args and ctx.args[0].isdigit():
        q("UPDATE users SET banned=0 WHERE id=?", (int(ctx.args[0]),), commit=True)
        await update.message.reply_text("✅ আনব্যান করা হয়েছে।")


@admin_only
async def cmd_reply(update, ctx):
    if len(ctx.args) < 2 or not ctx.args[0].isdigit():
        return await update.message.reply_text("ব্যবহার: /reply টিকেটID মেসেজ")
    tk = q("SELECT * FROM tickets WHERE id=?", (int(ctx.args[0]),), one=True)
    if not tk:
        return await update.message.reply_text("টিকেট নেই।")
    ok = await safe_send(ctx, tk["user_id"], f"💬 আপনার সমস্যা #{tk['id']} এর উত্তর:\n\n{' '.join(ctx.args[1:])}")
    q("UPDATE tickets SET status='closed' WHERE id=?", (tk["id"],), commit=True)
    await update.message.reply_text("✅ উত্তর পাঠানো হয়েছে।" if ok else "⚠️ ইউজারকে পাঠানো যায়নি।")


@admin_only
async def cmd_addfund(update, ctx):
    try:
        uid, amt = int(ctx.args[0]), float(ctx.args[1])
    except Exception:
        return await update.message.reply_text("ব্যবহার: /addfund ID পরিমাণ")
    q("UPDATE users SET wallet=wallet+? WHERE id=?", (amt, uid), commit=True)
    await safe_send(ctx, uid, f"✅ আপনার ব্যালেন্সে {amt} যোগ হয়েছে।")
    await update.message.reply_text("✅ সম্পন্ন।")


@admin_only
async def cmd_unlink(update, ctx):
    if not ctx.args:
        return await update.message.reply_text("ব্যবহার: /unlink @চ্যানেল")
    uname = ctx.args[0].lstrip("@")
    ch = q("SELECT * FROM channels WHERE lower(username)=lower(?)", (uname,), one=True)
    if not ch:
        return await update.message.reply_text("চ্যানেল পাওয়া যায়নি।")
    q("DELETE FROM channels WHERE chat_id=?", (ch["chat_id"],), commit=True)
    await update.message.reply_text("✅ আনলিংক করা হয়েছে।")


@owner_only_cmd
async def cmd_limits(update, ctx):
    try:
        lo, hi = int(ctx.args[0]), int(ctx.args[1])
    except Exception:
        a, b = limits()
        return await update.message.reply_text(f"বর্তমান লিমিট: {a}-{b}\nব্যবহার: /limits মিন ম্যাক্স")
    set_setting("limit_min", lo)
    set_setting("limit_max", hi)
    await update.message.reply_text(f"✅ সিস্টেম লিমিট: {lo}-{hi}")


@owner_only_cmd
async def cmd_backup(update, ctx):
    await send_db(ctx, update.effective_user.id, "🗄 ম্যানুয়াল ব্যাকআপ")


# ---------------- Channel post handler (core) ----------------
async def warn_user(ctx, u, text):
    now = int(time.time())
    if now - (u["last_warn"] or 0) < 3600:
        return
    q("UPDATE users SET last_warn=? WHERE id=?", (now, u["id"]), commit=True)
    await safe_send(ctx, u["id"], text)


async def place(ctx, u, post, kind, service, qty, link):
    r = await panel(u["panel_url"], u["api_key"], action="add", service=service, link=link, quantity=qty)
    ok = isinstance(r, dict) and "order" in r
    err = None if ok else str(r.get("error", r))[:200]
    q("INSERT INTO orders(user_id,chat_id,msg_id,kind,qty,order_id,status,err,ts) VALUES(?,?,?,?,?,?,?,?,?)",
      (u["id"], post.chat.id, post.message_id, kind, qty, str(r.get("order", "")) if ok else "",
       "ok" if ok else "fail", err, int(time.time())), commit=True)
    if not ok:
        low = err.lower()
        if "fund" in low or "balance" in low:
            await warn_user(ctx, u, "⚠️ ওয়ার্নিং: আপনার SMM প্যানেলে ব্যালেন্স শেষ! বট কাজ করছে না। প্যানেলে টাকা অ্যাড করুন।")
        else:
            await warn_user(ctx, u, f"⚠️ {kind} অর্ডার ব্যর্থ: {err}\nসার্ভিস ID/API Key চেক করুন।")
    return ok


async def on_channel_post(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    post = update.channel_post
    if not post:
        return
    ch = q("SELECT * FROM channels WHERE chat_id=?", (post.chat.id,), one=True)
    if not ch:
        return
    # মালিক এখনও চ্যানেলের Admin কি না (প্রতি ৬ ঘণ্টায় চেক)
    if time.time() - (ch["last_check"] or 0) > 21600:
        still = True
        try:
            mem = await ctx.bot.get_chat_member(post.chat.id, ch["user_id"])
            still = mem.status in ("creator", "administrator")
        except Exception:
            pass
        if not still:
            q("DELETE FROM channels WHERE chat_id=?", (post.chat.id,), commit=True)
            return await safe_send(ctx, ch["user_id"], f"⚠️ আপনি আর {post.chat.title} এর Admin নন, তাই চ্যানেল আনলিংক হয়েছে।")
        q("UPDATE channels SET last_check=? WHERE chat_id=?", (int(time.time()), post.chat.id), commit=True)

    u = get_user(ch["user_id"])
    if not u or u["banned"] or not u["api_key"] or not u["panel_url"]:
        return
    if not post.chat.username:
        return await warn_user(ctx, u, "⚠️ আপনার চ্যানেল পাবলিক না, তাই ভিউ/রিয়াকশন দেওয়া যাচ্ছে না।")
    link = f"https://t.me/{post.chat.username}/{post.message_id}"

    b, cur = await panel_balance(u)
    if b is not None and b <= 0:
        return await warn_user(ctx, u, "⚠️ ওয়ার্নিং: আপনার SMM প্যানেলে ব্যালেন্স শেষ! বট বন্ধ আছে। টাকা অ্যাড করুন।")

    if FEE_PER_POST > 0:
        if u["wallet"] < FEE_PER_POST:
            return await warn_user(ctx, u, "⚠️ বট ফান্ড শেষ! ➕ ফান্ড অ্যাড করুন।")
        q("UPDATE users SET wallet=wallet-? WHERE id=?", (FEE_PER_POST, u["id"]), commit=True)

    if u["views_on"] and u["v_service"]:
        await place(ctx, u, post, "views", u["v_service"], random.randint(u["v_min"], u["v_max"]), link)
    if u["react_on"] and u["r_service"]:
        await place(ctx, u, post, "reactions", u["r_service"], random.randint(u["r_min"], u["r_max"]), link)


# ---------------- Health server (Render) ----------------
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def run_health():
    port = int(os.environ.get("PORT", "0"))
    if port:
        HTTPServer(("0.0.0.0", port), H).serve_forever()


# ---------------- Main ----------------
def main():
    init_db()
    threading.Thread(target=run_health, daemon=True).start()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("user", cmd_user))
    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("reply", cmd_reply))
    app.add_handler(CommandHandler("addfund", cmd_addfund))
    app.add_handler(CommandHandler("unlink", cmd_unlink))
    app.add_handler(CommandHandler("limits", cmd_limits))
    app.add_handler(CommandHandler("backup", cmd_backup))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, on_channel_post))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, on_private))
    if app.job_queue:
        app.job_queue.run_repeating(job_backup, interval=21600, first=600)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
