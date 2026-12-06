import os
import re
import json
import time
import random
import logging
import threading
from datetime import datetime, timedelta, timezone

import telebot
from telebot import types

# DIQQAT: eski token chatda ochiq qolgan. BotFather'da /revoke qilib YANGI token oling
# va uni shu yerga yozing yoki muhit o'zgaruvchisi qilib bering: set BOT_TOKEN=...
TOKEN = os.environ.get("BOT_TOKEN", "9010730114:AAG0K50qwpxCqF2UhtcY8_XUY73yjxVH4vg")

# Bosh admin(lar)ning Telegram ID raqami. O'qituvchilarni faqat admin qo'sha oladi.
ADMIN_IDS = [8689325165,944890609]

DATA_FILE = "data.json"

telebot.logger.setLevel(logging.INFO)
bot = telebot.TeleBot(TOKEN)

try:
    BOT_USERNAME = bot.get_me().username
except Exception as e:
    raise SystemExit(f"Token xato yoki internet yo'q: {e}")

try:
    bot.remove_webhook()
except Exception as e:
    print("Webhook o'chirishda xato:", e)


def today():
    """Toshkent vaqti (UTC+5) bo'yicha bugungi sana."""
    return (datetime.now(timezone.utc) + timedelta(hours=5)).date()


# ---------- JSON baza ----------
lock = threading.RLock()

EMPTY = {"next_id": 1, "users": {}, "teachers": {}, "students": [], "attendance": {}}


def load():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
            for k, v in EMPTY.items():
                d.setdefault(k, json.loads(json.dumps(v)))
            return d
        except Exception as e:
            print("data.json o'qishda xato, zaxira nusxa olinmoqda:", e)
            try:
                os.replace(DATA_FILE, DATA_FILE + ".buzilgan")
            except Exception:
                pass
    return json.loads(json.dumps(EMPTY))


data = load()


def save():
    """Atomik saqlash: avval vaqtinchalik faylga, keyin almashtiriladi."""
    with lock:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DATA_FILE)


def migrate():
    """Eski versiyada o'quvchi qo'shgan odamlarni avtomatik o'qituvchi qilib qo'yadi."""
    changed = False
    with lock:
        for s in data["students"]:
            o = str(s["owner"])
            if o not in data["teachers"] and int(o) not in ADMIN_IDS:
                u = data["users"].get(o, {})
                data["teachers"][o] = {"name": u.get("name") or o,
                                       "added": str(today())}
                changed = True
        if changed:
            save()


migrate()

# ---------- Holat ----------
states = {}  # user_id -> {"step": ..., ...}


def is_admin(uid):
    return uid in ADMIN_IDS


def is_teacher(uid):
    return is_admin(uid) or str(uid) in data["teachers"]


def teacher_only(message):
    if is_teacher(message.from_user.id):
        return True
    bot.send_message(message.chat.id, "⛔ Bu bo'lim faqat o'qituvchilar uchun.")
    return False


def track(user):
    try:
        with lock:
            full = ((user.first_name or "") + " " + (user.last_name or "")).strip()
            old = data["users"].get(str(user.id), {})
            data["users"][str(user.id)] = {
                "name": full,
                "username": user.username or "",
                "joined": old.get("joined") or str(today()),
            }
            save()
    except Exception as e:
        print("track xatosi:", e)


def my_students(owner):
    return sorted((s for s in data["students"] if s["owner"] == owner),
                  key=lambda s: s["name"].lower())


def find_student(sid):
    for s in data["students"]:
        if s["id"] == sid:
            return s
    return None


def teacher_name(uid):
    t = data["teachers"].get(str(uid))
    if t and t.get("name"):
        return t["name"]
    return data["users"].get(str(uid), {}).get("name", "").strip() or str(uid)


def rec_of(day, sid):
    """Davomat yozuvini lug'at ko'rinishida qaytaradi (eski 0/1 formatini ham tushunadi)."""
    r = day.get(str(sid))
    if isinstance(r, dict):
        r.setdefault("s", None)
        r.setdefault("hw", 0)
        return r
    if r == 1:
        return {"s": "keldi", "hw": 0}
    if r == 0:
        return {"s": "kelmadi", "hw": 0}
    return {"s": None, "hw": 0}


def main_menu(uid=None):
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    if uid and is_teacher(uid):
        kb.row("✅ Davomat", "💰 To'lovlar")
        kb.row("➕ O'quvchi qo'shish", "📋 O'quvchilar")
        kb.row("📊 Hisobot")
    if uid and is_admin(uid):
        kb.row("👑 Admin panel")
    return kb


def admin_menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("➕ O'qituvchi qo'shish", "👨‍🏫 O'qituvchilar")
    kb.row("👥 Foydalanuvchilar", "🎓 Barcha o'quvchilar")
    kb.row("📢 E'lon yuborish", "📈 Statistika")
    kb.row("⬅️ Orqaga")
    return kb


def new_code():
    used = {s.get("code") for s in data["students"]}
    while True:
        code = str(random.randint(100000, 999999))
        if code not in used:
            return code


def send_long(chat_id, text):
    """4096 belgidan uzun matnni bo'laklab yuboradi."""
    chunk = ""
    for line in text.split("\n"):
        if len(chunk) + len(line) + 1 > 3500:
            bot.send_message(chat_id, chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        bot.send_message(chat_id, chunk)


def notify(student, text):
    """O'quvchining (ota-onaning) Telegram ID'siga xabar yuboradi. Muvaffaqiyatni qaytaradi."""
    tg = student.get("tg_id")
    if not tg:
        return False
    try:
        bot.send_message(tg, text)
        return True
    except Exception as e:
        print("Xabar yuborishda xato:", e)
        return False


# ---------- /start ----------
@bot.message_handler(commands=["start"])
def start(message):
    states.pop(message.from_user.id, None)
    track(message.from_user)
    parts = (message.text or "").split(maxsplit=1)
    code = parts[1].strip() if len(parts) > 1 else None

    if code:
        with lock:
            st = next((s for s in data["students"] if s.get("code") == code), None)
            if st:
                st["tg_id"] = message.from_user.id
                save()
        if st:
            bot.send_message(
                message.chat.id,
                f"✅ {st['name']}, siz o'quv markaz botiga ulandingiz!\n"
                "Davomat va vazifa haqidagi xabarlar shu yerga keladi.",
                reply_markup=types.ReplyKeyboardRemove())
        else:
            bot.send_message(message.chat.id, "Kod noto'g'ri yoki eskirgan.")
        return

    if is_teacher(message.from_user.id):
        bot.send_message(message.chat.id,
                         "Salom! Davomatchi botga xush kelibsiz.",
                         reply_markup=main_menu(message.from_user.id))
    else:
        bot.send_message(
            message.chat.id,
            "Salom! Bu o'quv markaz davomat boti.\n"
            "O'qituvchi sifatida kirish uchun quyidagi ID raqamingizni "
            f"administratorga yuboring:\n\n🆔 {message.from_user.id}")


# ---------- Umumiy ----------
@bot.message_handler(commands=["id"])
def my_id(message):
    bot.send_message(message.chat.id, f"Sizning ID raqamingiz: {message.from_user.id}")


@bot.message_handler(commands=["admin"])
def admin_cmd(message):
    track(message.from_user)
    if is_admin(message.from_user.id):
        bot.send_message(message.chat.id, "👑 Admin panel",
                         reply_markup=admin_menu())
    else:
        bot.send_message(message.chat.id, "Ruxsat yo'q.")


@bot.message_handler(func=lambda m: m.text == "👑 Admin panel")
def admin_panel(message):
    states.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id):
        bot.send_message(message.chat.id, "Ruxsat yo'q.")
        return
    bot.send_message(message.chat.id, "👑 Admin panel", reply_markup=admin_menu())


@bot.message_handler(func=lambda m: m.text == "⬅️ Orqaga")
def back(message):
    states.pop(message.from_user.id, None)
    bot.send_message(message.chat.id, "Asosiy menyu",
                     reply_markup=main_menu(message.from_user.id))


# ---------- O'quvchi qo'shish (o'qituvchi) ----------
@bot.message_handler(func=lambda m: m.text == "➕ O'quvchi qo'shish")
def add_student(message):
    if not teacher_only(message):
        return
    states[message.from_user.id] = {"step": "name"}
    bot.send_message(message.chat.id, "O'quvchining ism-familiyasini yozing:")


# ---------- O'quvchilar ro'yxati (faqat o'zining o'quvchilari) ----------
@bot.message_handler(func=lambda m: m.text == "📋 O'quvchilar")
def students_list(message):
    states.pop(message.from_user.id, None)
    if not teacher_only(message):
        return
    rows = my_students(message.from_user.id)
    if not rows:
        bot.send_message(message.chat.id, "Hali o'quvchi yo'q.")
        return

    lines, kb = [], types.InlineKeyboardMarkup()
    for s in rows:
        mark = "🟢" if s.get("tg_id") else "⚪"
        lines.append(f"{mark} {s['name']} — {s.get('phone') or '—'}")
        kb.add(types.InlineKeyboardButton(f"🗑 {s['name']}",
                                          callback_data=f"d:{s['id']}"))
    bot.send_message(
        message.chat.id,
        "👥 O'quvchilar:\n" + "\n".join(lines) +
        "\n\n🟢 ulangan, ⚪ hali ulanmagan\nO'chirish uchun nomni bosing:",
        reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("d:"))
def delete_student(call):
    sid = int(call.data[2:])
    with lock:
        s = find_student(sid)
        if not s or s["owner"] != call.from_user.id:
            bot.answer_callback_query(call.id, "Topilmadi")
            return
        data["students"].remove(s)
        for day in data["attendance"].values():
            day.pop(str(sid), None)
        save()
    bot.answer_callback_query(call.id, f"{s['name']} o'chirildi")
    bot.edit_message_text("🗑 O'chirildi. Ro'yxatni qayta oching.",
                          call.message.chat.id, call.message.message_id)


# ---------- Davomat ----------
def status_icon(rec):
    icon = {"keldi": "✅", "kelmadi": "❌"}.get(rec["s"], "⬜")
    if rec.get("hw"):
        icon += "📚"
    return icon


def attendance_kb(owner):
    day = data["attendance"].get(str(today()), {})
    kb = types.InlineKeyboardMarkup()
    for s in my_students(owner):
        kb.add(types.InlineKeyboardButton(
            f"{status_icon(rec_of(day, s['id']))} {s['name']}",
            callback_data=f"s:{s['id']}"))
    return kb


ATT_HEADER = ("📅 Bugungi davomat ({d})\n"
              "O'quvchi ustiga bosing.\n"
              "⬜ belgilanmagan  ✅ keldi  ❌ kelmadi  📚 vazifa qilmadi")


def detail_text(s):
    day = data["attendance"].get(str(today()), {})
    rec = rec_of(day, s["id"])
    st = {"keldi": "✅ Keldi", "kelmadi": "❌ Kelmadi"}.get(rec["s"], "⬜ Belgilanmagan")
    hw = "📚 Vazifa qilmadi" if rec.get("hw") else "—"
    link = "🟢 ulangan" if s.get("tg_id") else "⚪ hali botga ulanmagan"
    return (f"👤 {s['name']}\n📅 {today()}\n\n"
            f"Davomat: {st}\nVazifa: {hw}\nTelegram: {link}")


def detail_kb(sid):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("✅ Keldi", callback_data=f"k:{sid}"))
    kb.add(types.InlineKeyboardButton("❌ Kelmadi", callback_data=f"n:{sid}"))
    kb.add(types.InlineKeyboardButton("📚 Vazifa qilmadi", callback_data=f"h:{sid}"))
    kb.add(types.InlineKeyboardButton("⬅️ Ro'yxatga qaytish", callback_data="back"))
    return kb


@bot.message_handler(func=lambda m: m.text == "✅ Davomat")
def attendance(message):
    states.pop(message.from_user.id, None)
    if not teacher_only(message):
        return
    owner = message.from_user.id
    if not my_students(owner):
        bot.send_message(
            message.chat.id,
            "Hali o'quvchi yo'q. Avval \"➕ O'quvchi qo'shish\" ni bosing.")
        return
    bot.send_message(message.chat.id, ATT_HEADER.format(d=today()),
                     reply_markup=attendance_kb(owner))


def safe_edit(call, text, kb):
    try:
        bot.edit_message_text(text, call.message.chat.id,
                              call.message.message_id, reply_markup=kb)
    except telebot.apihelper.ApiTelegramException:
        pass  # "message is not modified" kabi xatolar e'tiborsiz


@bot.callback_query_handler(func=lambda c: c.data == "back")
def att_back(call):
    owner = call.from_user.id
    safe_edit(call, ATT_HEADER.format(d=today()), attendance_kb(owner))
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data[:2] in ("s:", "k:", "n:", "h:"))
def att_action(call):
    act, sid = call.data[0], int(call.data[2:])
    uid = call.from_user.id
    notify_text = None

    with lock:
        s = find_student(sid)
        if not s or s["owner"] != uid:
            bot.answer_callback_query(call.id, "Ruxsat yo'q")
            return
        day = data["attendance"].setdefault(str(today()), {})
        rec = rec_of(day, sid)

        if act == "k":
            rec["s"] = "keldi"
        elif act == "n":
            if rec["s"] != "kelmadi":  # qayta bosilsa, xabar ikkinchi marta ketmaydi
                notify_text = (f"❗️ Hurmatli ota-ona, farzandingiz {s['name']} "
                               f"bugun ({today()}) darsga kelmadi.")
            rec["s"] = "kelmadi"
        elif act == "h":
            if rec.get("hw"):
                rec["hw"] = 0  # xato bosilgan bo'lsa, qayta bosib bekor qilinadi
            else:
                rec["hw"] = 1
                if rec["s"] is None:
                    rec["s"] = "keldi"
                notify_text = (f"📚 Hurmatli ota-ona, farzandingiz {s['name']} "
                               f"bugun ({today()}) uyga vazifani qilmadi.")

        if act != "s":
            day[str(sid)] = rec
            save()

    if act == "s":
        bot.answer_callback_query(call.id)
    elif notify_text:
        if notify(s, notify_text):
            bot.answer_callback_query(call.id, "✅ Belgilandi, xabar yuborildi")
        else:
            bot.answer_callback_query(
                call.id,
                "⚠️ Belgilandi, lekin o'quvchi hali botga ulanmagani uchun "
                "xabar yuborilmadi.", show_alert=True)
    else:
        bot.answer_callback_query(call.id, "Belgilandi")

    safe_edit(call, detail_text(s), detail_kb(sid))


# ---------- Hisobot ----------
@bot.message_handler(func=lambda m: m.text == "📊 Hisobot")
def report(message):
    states.pop(message.from_user.id, None)
    if not teacher_only(message):
        return
    owner = message.from_user.id
    t = str(today())
    month = t[:7]
    studs = my_students(owner)
    if not studs:
        bot.send_message(message.chat.id, "Hali o'quvchi yo'q.")
        return

    today_att = data["attendance"].get(t, {})
    absent = [s["name"] for s in studs if rec_of(today_att, s["id"])["s"] == "kelmadi"]
    nohw = [s["name"] for s in studs if rec_of(today_att, s["id"]).get("hw")]

    text = f"📊 Hisobot ({t})\n\n"
    if absent:
        text += "❌ Bugun kelmaganlar:\n" + "\n".join("• " + n for n in absent) + "\n\n"
    else:
        text += "Bugun kelmagan o'quvchi yo'q (yoki davomat olinmagan).\n\n"
    if nohw:
        text += "📚 Bugun vazifa qilmaganlar:\n" + "\n".join("• " + n for n in nohw) + "\n\n"

    text += f"📆 {month} oyi bo'yicha (kelmagan/jami dars, vazifa qilmagan):\n"
    lines = []
    for s in studs:
        total = miss = hwm = 0
        for d, day in data["attendance"].items():
            if d.startswith(month) and str(s["id"]) in day:
                r = rec_of(day, s["id"])
                if r["s"] is None:
                    continue
                total += 1
                if r["s"] == "kelmadi":
                    miss += 1
                if r.get("hw"):
                    hwm += 1
        lines.append(f"• {s['name']}: {miss}/{total}, vazifa: {hwm}")
    send_long(message.chat.id, text + "\n".join(lines))


# ---------- To'lovlar ----------
@bot.message_handler(func=lambda m: m.text == "💰 To'lovlar")
def payments(message):
    states.pop(message.from_user.id, None)
    if not teacher_only(message):
        return
    bot.send_message(message.chat.id, "To'lovlar bo'limi tez orada tayyor bo'ladi.")


# ---------- Admin: o'qituvchi qo'shish ----------
@bot.message_handler(func=lambda m: m.text == "➕ O'qituvchi qo'shish")
def add_teacher(message):
    states.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id):
        bot.send_message(message.chat.id, "Ruxsat yo'q.")
        return
    states[message.from_user.id] = {"step": "t_name"}
    bot.send_message(message.chat.id, "O'qituvchining ism-familiyasini yozing:")


# ---------- Admin: o'qituvchilar ro'yxati ----------
@bot.message_handler(func=lambda m: m.text == "👨‍🏫 O'qituvchilar")
def admin_teachers(message):
    states.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id):
        return
    if not data["teachers"]:
        bot.send_message(message.chat.id, "Hali o'qituvchi yo'q.")
        return
    lines, kb = [], types.InlineKeyboardMarkup()
    for i, (tid, t) in enumerate(data["teachers"].items(), 1):
        cnt = sum(1 for s in data["students"] if str(s["owner"]) == tid)
        lines.append(f"{i}. {t.get('name') or '—'} | {tid} | o'quvchilar: {cnt}")
        kb.add(types.InlineKeyboardButton(f"🗑 {t.get('name') or tid}",
                                          callback_data=f"td:{tid}"))
    bot.send_message(
        message.chat.id,
        "👨‍🏫 O'qituvchilar:\n" + "\n".join(lines) +
        "\n\nO'qituvchini olib tashlash uchun nomini bosing "
        "(uning o'quvchilari saqlanib qoladi):",
        reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("td:"))
def delete_teacher(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Ruxsat yo'q")
        return
    tid = call.data[3:]
    with lock:
        t = data["teachers"].pop(tid, None)
        if t:
            save()
    if not t:
        bot.answer_callback_query(call.id, "Topilmadi")
        return
    bot.answer_callback_query(call.id, "O'qituvchi olib tashlandi")
    bot.edit_message_text(f"🗑 {t.get('name') or tid} olib tashlandi. Ro'yxatni qayta oching.",
                          call.message.chat.id, call.message.message_id)


# ---------- Admin: foydalanuvchilar ----------
@bot.message_handler(func=lambda m: m.text == "👥 Foydalanuvchilar")
def admin_users(message):
    states.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id):
        return
    teachers = {int(k) for k in data["teachers"]}
    students = {s["tg_id"] for s in data["students"] if s.get("tg_id")}
    rows = sorted(data["users"].items(),
                  key=lambda kv: (kv[1].get("joined", ""), kv[1].get("name", "")))
    if not rows:
        bot.send_message(message.chat.id, "Hali foydalanuvchi yo'q.")
        return
    lines = [f"👥 Jami: {len(rows)} ta foydalanuvchi",
             "👨‍🏫 o'qituvchi  🎓 o'quvchi  👤 oddiy\n"]
    for i, (tid, u) in enumerate(rows, 1):
        tid = int(tid)
        role = "👨‍🏫" if tid in teachers else ("🎓" if tid in students else "👤")
        un = f" @{u['username']}" if u.get("username") else ""
        lines.append(f"{i}. {role} {u.get('name', '').strip() or '—'}{un} "
                     f"| {tid} | {u.get('joined', '')}")
    send_long(message.chat.id, "\n".join(lines))


# ---------- Admin: barcha o'quvchilar ----------
@bot.message_handler(func=lambda m: m.text == "🎓 Barcha o'quvchilar")
def admin_students(message):
    states.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id):
        return
    rows = sorted(data["students"], key=lambda s: (s["owner"], s["name"].lower()))
    if not rows:
        bot.send_message(message.chat.id, "Hali o'quvchi yo'q.")
        return
    lines = [f"🎓 Jami: {len(rows)} ta o'quvchi", "🟢 ulangan  ⚪ ulanmagan\n"]
    for i, s in enumerate(rows, 1):
        lines.append(f"{i}. {'🟢' if s.get('tg_id') else '⚪'} {s['name']} "
                     f"— {s.get('phone') or '—'} (o'qituvchi: {teacher_name(s['owner'])})")
    send_long(message.chat.id, "\n".join(lines))


# ---------- Admin: statistika ----------
@bot.message_handler(func=lambda m: m.text == "📈 Statistika")
def admin_stats(message):
    states.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id):
        return
    users = len(data["users"])
    teachers = len(data["teachers"])
    total = len(data["students"])
    linked = sum(1 for s in data["students"] if s.get("tg_id"))
    day = data["attendance"].get(str(today()), {})
    absent = sum(1 for s in data["students"] if rec_of(day, s["id"])["s"] == "kelmadi")
    nohw = sum(1 for s in data["students"] if rec_of(day, s["id"]).get("hw"))
    bot.send_message(
        message.chat.id,
        "📈 Statistika\n\n"
        f"👤 Foydalanuvchilar: {users}\n"
        f"👨‍🏫 O'qituvchilar: {teachers}\n"
        f"🎓 O'quvchilar: {total} (ulangan: {linked})\n"
        f"❌ Bugun kelmaganlar: {absent}\n"
        f"📚 Bugun vazifa qilmaganlar: {nohw}")


# ---------- Admin: e'lon yuborish ----------
def audience(kind):
    ids = set()
    if kind in ("students", "all"):
        ids |= {s["tg_id"] for s in data["students"] if s.get("tg_id")}
    if kind in ("teachers", "all"):
        ids |= {int(k) for k in data["teachers"]}
    if kind == "all":
        ids |= {int(u) for u in data["users"]}
    return [i for i in ids if i]


@bot.message_handler(func=lambda m: m.text == "📢 E'lon yuborish")
def announce_start(message):
    states.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id):
        return
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton(
        f"👥 Hammaga ({len(audience('all'))})", callback_data="a:all"))
    kb.add(types.InlineKeyboardButton(
        f"🎓 Faqat o'quvchilarga ({len(audience('students'))})",
        callback_data="a:students"))
    kb.add(types.InlineKeyboardButton(
        f"👨‍🏫 Faqat o'qituvchilarga ({len(audience('teachers'))})",
        callback_data="a:teachers"))
    bot.send_message(message.chat.id, "📢 E'lon kimlarga yuborilsin?",
                     reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("a:"))
def announce_audience(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "Ruxsat yo'q")
        return
    states[call.from_user.id] = {"step": "announce", "aud": call.data[2:]}
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id,
                     "✍️ E'lon matnini yuboring (rasm, video yoki fayl ham bo'ladi).\n"
                     "Bekor qilish: ⬅️ Orqaga")


@bot.message_handler(
    content_types=["text", "photo", "video", "document", "audio", "voice"],
    func=lambda m: states.get(m.from_user.id, {}).get("step") == "announce")
def announce_got(message):
    st = states[message.from_user.id]
    st.update(step="confirm", chat=message.chat.id, msg=message.message_id)
    n = len(audience(st["aud"]))
    bot.send_message(message.chat.id, "👇 E'lon ko'rinishi:")
    bot.copy_message(message.chat.id, message.chat.id, message.message_id)
    kb = types.InlineKeyboardMarkup()
    kb.row(types.InlineKeyboardButton("✅ Yuborish", callback_data="bc:ok"),
           types.InlineKeyboardButton("❌ Bekor", callback_data="bc:no"))
    bot.send_message(message.chat.id, f"{n} ta odamga yuborilsinmi?",
                     reply_markup=kb)


def do_broadcast(admin_id, chat_id, msg_id, ids):
    ok = fail = 0
    for uid in ids:
        for attempt in range(2):
            try:
                bot.copy_message(uid, chat_id, msg_id)
                ok += 1
                break
            except telebot.apihelper.ApiTelegramException as e:
                if e.error_code == 429 and attempt == 0:
                    wait = (e.result_json or {}).get("parameters", {}) \
                        .get("retry_after", 3)
                    time.sleep(wait + 1)
                    continue
                fail += 1
                break
            except Exception:
                fail += 1
                break
        time.sleep(0.05)
    bot.send_message(admin_id,
                     f"📢 E'lon yuborildi.\n✅ Yetib bordi: {ok}\n❌ Yetmadi: {fail}")


@bot.callback_query_handler(func=lambda c: c.data.startswith("bc:"))
def announce_confirm(call):
    uid = call.from_user.id
    st = states.get(uid)
    if not is_admin(uid) or not st or st.get("step") != "confirm":
        bot.answer_callback_query(call.id, "Eskirgan")
        return
    states.pop(uid)
    if call.data == "bc:no":
        bot.edit_message_text("❌ Bekor qilindi.", call.message.chat.id,
                              call.message.message_id)
        return
    ids = audience(st["aud"])
    bot.edit_message_text(f"⏳ {len(ids)} ta odamga yuborilmoqda...",
                          call.message.chat.id, call.message.message_id)
    threading.Thread(target=do_broadcast,
                     args=(uid, st["chat"], st["msg"], ids),
                     daemon=True).start()


# ---------- Qo'shish bosqichlari (eng oxirida turishi kerak) ----------
@bot.message_handler(
    content_types=["text"],
    func=lambda m: states.get(m.from_user.id, {}).get("step") == "name")
def got_name(message):
    states[message.from_user.id] = {"step": "phone",
                                    "name": message.text.strip()}
    bot.send_message(message.chat.id,
                     "Telefon raqamini yozing (masalan: +998901234567):")


@bot.message_handler(
    content_types=["text"],
    func=lambda m: states.get(m.from_user.id, {}).get("step") == "phone")
def got_phone(message):
    phone = re.sub(r"[\s\-()]", "", message.text)
    if not re.fullmatch(r"\+?\d{9,13}", phone):
        bot.send_message(message.chat.id,
                         "Raqam noto'g'ri. Qayta yozing (+998901234567):")
        return

    name = states.pop(message.from_user.id)["name"]
    with lock:
        code = new_code()
        sid = data["next_id"]
        data["next_id"] += 1
        data["students"].append({"id": sid, "owner": message.from_user.id,
                                 "name": name, "phone": phone,
                                 "code": code, "tg_id": None})
        save()
    link = f"https://t.me/{BOT_USERNAME}?start={code}"
    bot.send_message(
        message.chat.id,
        f"✅ {name} qo'shildi.\n📞 {phone}\n\n"
        f"Shu havolani o'quvchiga (ota-onasiga) yuboring:\n"
        f"{link}\n\nU havolani bossa, bot unga ulanadi va xabarlar shu yerga keladi.",
        reply_markup=main_menu(message.from_user.id))


@bot.message_handler(
    content_types=["text"],
    func=lambda m: states.get(m.from_user.id, {}).get("step") == "t_name")
def got_teacher_name(message):
    states[message.from_user.id] = {"step": "t_id", "name": message.text.strip()}
    bot.send_message(
        message.chat.id,
        "O'qituvchining Telegram ID raqamini yozing (faqat raqam).\n"
        "ID ni bilish uchun o'qituvchi botga /id deb yozsin.")


@bot.message_handler(
    content_types=["text"],
    func=lambda m: states.get(m.from_user.id, {}).get("step") == "t_id")
def got_teacher_id(message):
    raw = message.text.strip()
    if not re.fullmatch(r"\d{5,15}", raw):
        bot.send_message(message.chat.id,
                         "ID faqat raqamlardan iborat bo'lishi kerak. Qayta yozing:")
        return
    name = states.pop(message.from_user.id)["name"]
    tid = int(raw)
    with lock:
        if str(tid) in data["teachers"]:
            bot.send_message(message.chat.id, "Bu o'qituvchi allaqachon qo'shilgan.",
                             reply_markup=admin_menu())
            return
        data["teachers"][str(tid)] = {"name": name, "added": str(today())}
        save()
    bot.send_message(message.chat.id,
                     f"✅ O'qituvchi qo'shildi:\n👨‍🏫 {name}\n🆔 {tid}",
                     reply_markup=admin_menu())
    try:
        bot.send_message(
            tid,
            f"✅ {name}, siz o'qituvchi sifatida qo'shildingiz!\n"
            "Boshlash uchun /start bosing.")
    except Exception:
        bot.send_message(message.chat.id,
                         "ℹ️ O'qituvchiga xabar bormadi (u botni hali /start qilmagan). "
                         "Unga botga kirib /start bosishini ayting.")


if __name__ == "__main__":
    print(f"Bot ishga tushdi: @{BOT_USERNAME}")
    bot.infinity_polling(skip_pending=True)