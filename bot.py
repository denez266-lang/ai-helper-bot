# -*- coding: utf-8 -*-
"""AI Telegram bot with an in-bot admin panel.
Env: BOT_TOKEN (required), GEMINI_API_KEY (optional, AI off without it),
ADMIN_ID (default 6938948183), GEMINI_MODEL, DATA_DIR, PORT.
"""
import os, json, time, threading, traceback, re
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID", "6938948183"))
GKEY = os.environ.get("GEMINI_API_KEY", "").strip()
MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")
DATA_DIR = os.environ.get("DATA_DIR", "/tmp/data")
PORT = int(os.environ.get("PORT", "10000"))
API = "https://api.telegram.org/bot%s/" % TOKEN
STATE_FILE = os.path.join(DATA_DIR, "state.json")
LOCK = threading.RLock()

DEFAULT = {
    "welcome": "هلا بيك! آني مساعد ذكي. اسألني أي شي وأجاوبك.",
    "prompt": "انت مساعد ذكي ودود. جاوب بالعربي بلهجة عراقية بسيطة وبشكل مختصر وواضح. اعتمد على المعلومات المخزونة اذا موجودة، واذا ما تعرف الجواب كُل بصراحة انك ما تعرف ولا تخترع معلومات.",
    "ai_on": True,
    "knowledge": [],   # [{"id":n,"title":..,"text":..}]
    "rules": [],       # [{"id":n,"kw":..,"reply":..}]
    "buttons": [],     # [{"id":n,"label":..,"reply":..}]
    "users": {},       # id -> {"name":..,"first":ts,"msgs":n}
    "next_id": 1,
    "no_answer": [],   # last questions AI could not answer
    "admins": [],      # extra admin telegram ids (owner = ADMIN_ID)
}
STATE = {}
PENDING = {}   # admin pending input
HIST = {}      # user id -> list of turns
DIRTY = {"t": 0}
LAST_BACKUP = {"t": 0}


def load():
    global STATE
    os.makedirs(DATA_DIR, exist_ok=True)
    data = None
    if os.path.exists(STATE_FILE):
        try:
            data = json.load(open(STATE_FILE, encoding="utf-8"))
        except Exception:
            data = None
    if data is None:
        data = restore_backup()
    STATE = dict(DEFAULT)
    if data:
        STATE.update(data)
    for k, v in DEFAULT.items():
        if isinstance(v, (list, dict)) and k not in STATE:
            STATE[k] = json.loads(json.dumps(v))


def save():
    with LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        json.dump(STATE, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
        DIRTY["t"] = time.time()


def tg(method, **params):
    try:
        r = requests.post(API + method, json=params, timeout=60)
        return r.json()
    except Exception as e:
        print("tg error", method, e)
        return {"ok": False}


def send(chat, text, kb=None, parse=None):
    p = {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = kb
    if parse:
        p["parse_mode"] = parse
    return tg("sendMessage", **p)


# ---- backup: state.json sent as a pinned document in the admin chat ----
def backup_now():
    try:
        with LOCK:
            payload = json.dumps(STATE, ensure_ascii=False).encode("utf-8")
        r = requests.post(API + "sendDocument", data={"chat_id": ADMIN_ID, "caption": "STATE backup", "disable_notification": True},
                          files={"document": ("state.json", payload)}, timeout=60).json()
        if r.get("ok"):
            mid = r["result"]["message_id"]
            old = STATE.get("backup_mid")
            tg("pinChatMessage", chat_id=ADMIN_ID, message_id=mid, disable_notification=True)
            if old:
                tg("deleteMessage", chat_id=ADMIN_ID, message_id=old)
            with LOCK:
                STATE["backup_mid"] = mid
                json.dump(STATE, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
            LAST_BACKUP["t"] = time.time()
    except Exception as e:
        print("backup error", e)


def restore_backup():
    try:
        c = tg("getChat", chat_id=ADMIN_ID)
        pm = c.get("result", {}).get("pinned_message")
        if pm and pm.get("document"):
            f = tg("getFile", file_id=pm["document"]["file_id"])
            path = f["result"]["file_path"]
            raw = requests.get("https://api.telegram.org/file/bot%s/%s" % (TOKEN, path), timeout=60).content
            return json.loads(raw.decode("utf-8"))
    except Exception as e:
        print("restore error", e)
    return None


def backup_loop():
    while True:
        time.sleep(20)
        if DIRTY["t"] > LAST_BACKUP["t"] and time.time() - DIRTY["t"] > 15:
            backup_now()


# ---- AI ----
def ai_answer(uid, text):
    if not GKEY:
        return None
    with LOCK:
        kn = "\n\n".join("## %s\n%s" % (k["title"], k["text"]) for k in STATE["knowledge"])
        sysmsg = STATE["prompt"]
    if kn:
        sysmsg += "\n\nالمعلومات المخزونة (اعتمد عليها):\n" + kn[:30000]
    sysmsg += "\n\nاذا ما لقيت الجواب بالمعلومات ولا تعرفه، اكتب بالضبط كلمة [NOANSWER] بالاخير."
    h = HIST.setdefault(uid, [])
    h.append({"role": "user", "parts": [{"text": text}]})
    del h[:-12]
    body = {"systemInstruction": {"parts": [{"text": sysmsg}]}, "contents": h,
            "generationConfig": {"temperature": 0.5, "maxOutputTokens": 800}}
    url = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % MODEL
    for attempt in range(2):
        try:
            r = requests.post(url, headers={"x-goog-api-key": GKEY}, json=body, timeout=60)
            if r.status_code == 429:
                time.sleep(3)
                continue
            j = r.json()
            out = j["candidates"][0]["content"]["parts"][0]["text"].strip()
            h.append({"role": "model", "parts": [{"text": out}]})
            return out
        except Exception as e:
            print("gemini error", e)
            time.sleep(2)
    h.pop()
    return None


# ---- keyboards ----
def ikb(rows):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def admin_menu():
    ai = "شغال ✅" if STATE["ai_on"] else "مطفي ⛔"
    return ikb([
        [("🧠 تعليمات البوت", "a:prompt"), ("👋 رسالة الترحيب", "a:welcome")],
        [("📚 المعلومات", "a:kn"), ("💬 الردود الجاهزة", "a:rules")],
        [("🔘 الأزرار", "a:btns"), ("🤖 الذكاء: " + ai, "a:ai")],
        [("📊 إحصائيات", "a:stats"), ("❓ أسئلة بلا جواب", "a:noans")],
        [("📢 رسالة للكل", "a:bc"), ("👥 الأدمنية", "a:adm")],
    ])


def user_kb():
    with LOCK:
        btns = STATE["buttons"]
    if not btns:
        return None
    rows = [[{"text": b["label"], "callback_data": "u:%d" % b["id"]}] for b in btns]
    return {"inline_keyboard": rows}


def list_menu(kind, items, labelkey):
    rows = [[("🗑 " + (i[labelkey][:30]), "d:%s:%d" % (kind, i["id"]))] for i in items]
    rows.append([("➕ إضافة", "n:" + kind)])
    rows.append([("⬅️ رجوع", "a:main")])
    return ikb(rows)


def nid():
    with LOCK:
        n = STATE["next_id"]
        STATE["next_id"] = n + 1
        return n


# ---- admin ----
def is_admin(uid):
    return uid == ADMIN_ID or uid in STATE.get("admins", [])


def show_main(chat):
    send(chat, "🛠 لوحة التحكم. من هنا تضيف وتعدل كل شي.", admin_menu())


def admin_cb(chat, data):
    if data == "a:adm":
        if chat != ADMIN_ID:
            return send(chat, "إدارة الأدمنية للمالك فقط.")
        ids = STATE["admins"]
        txt = "👥 الأدمنية\nالمالك: %d" % ADMIN_ID
        for i in ids:
            nm = STATE["users"].get(str(i), {}).get("name", "")
            txt += "\n• %d %s" % (i, nm)
        txt += "\n\nاضغط على أدمن لحذفه."
        rows = [[("🗑 %d" % i, "d:adm:%d" % i)] for i in ids]
        rows.append([("➕ إضافة أدمن", "n:adm")])
        rows.append([("⬅️ رجوع", "a:main")])
        return send(chat, txt, ikb(rows))
    if data == "n:adm":
        if chat != ADMIN_ID:
            return send(chat, "إدارة الأدمنية للمالك فقط.")
        PENDING[chat] = {"act": "adm1"}
        return send(chat, "أرسل رقم تليجرام (ID) للشخص، أو حوّل (Forward) لي أي رسالة منه. أو /cancel\nملاحظة: لازم يكون فتح البوت وضغط /start.")
    if data.startswith("d:adm:"):
        if chat != ADMIN_ID:
            return
        i = int(data.split(":")[2])
        with LOCK:
            STATE["admins"] = [x for x in STATE["admins"] if x != i]
        save()
        return admin_cb(chat, "a:adm")
    if data == "a:main":
        PENDING.pop(chat, None)
        return show_main(chat)
    if data == "a:prompt":
        PENDING[chat] = {"act": "prompt"}
        return send(chat, "تعليماتك الحالية:\n\n%s\n\nأرسل النص الجديد (يستبدلها)، أو /cancel" % STATE["prompt"])
    if data == "a:welcome":
        PENDING[chat] = {"act": "welcome"}
        return send(chat, "الترحيب الحالي:\n\n%s\n\nأرسل النص الجديد، أو /cancel" % STATE["welcome"])
    if data == "a:ai":
        STATE["ai_on"] = not STATE["ai_on"]
        save()
        extra = "" if GKEY else "\n(تنبيه: مفتاح Gemini غير مضاف بعد، فالذكاء ما يشتغل لحد ما ينضاف)"
        return send(chat, "الذكاء الاصطناعي: " + ("شغال" if STATE["ai_on"] else "مطفي") + extra, admin_menu())
    if data == "a:kn":
        items = STATE["knowledge"]
        txt = "📚 المعلومات اللي يعرفها البوت (%d). اضغط على وحدة لحذفها." % len(items)
        for i in items:
            txt += "\n• %s" % i["title"]
        return send(chat, txt, list_menu("kn", items, "title"))
    if data == "a:rules":
        items = STATE["rules"]
        txt = "💬 ردود جاهزة (لو الرسالة تحتوي الكلمة، يرد بدون ذكاء). اضغط للحذف."
        for i in items:
            txt += "\n• %s ← %s" % (i["kw"], i["reply"][:40])
        return send(chat, txt, list_menu("rules", items, "kw"))
    if data == "a:btns":
        items = STATE["buttons"]
        txt = "🔘 الأزرار اللي تطلع للطلاب تحت رسالة /start. اضغط للحذف."
        for i in items:
            txt += "\n• %s" % i["label"]
        return send(chat, txt, list_menu("btns", items, "label"))
    if data == "a:stats":
        u = STATE["users"]
        total = sum(x.get("msgs", 0) for x in u.values())
        day = sum(1 for x in u.values() if time.time() - x.get("last", 0) < 86400)
        return send(chat, "📊 المستخدمين: %d\nنشطين آخر 24 ساعة: %d\nمجموع الرسائل: %d\nمعلومات: %d | ردود: %d | أزرار: %d" % (
            len(u), day, total, len(STATE["knowledge"]), len(STATE["rules"]), len(STATE["buttons"])), admin_menu())
    if data == "a:noans":
        q = STATE["no_answer"][-15:]
        return send(chat, "❓ آخر أسئلة ما عرف يجاوبها:\n\n" + ("\n".join("• " + x for x in q) if q else "ماكو"), admin_menu())
    if data == "a:bc":
        PENDING[chat] = {"act": "bc"}
        return send(chat, "أرسل النص اللي تريد يوصل لكل المستخدمين، أو /cancel")
    if data.startswith("n:"):
        kind = data[2:]
        if kind == "kn":
            PENDING[chat] = {"act": "kn1"}
            return send(chat, "أرسل عنوان المعلومة (مثلاً: جدول المحاضرات)، أو /cancel")
        if kind == "rules":
            PENDING[chat] = {"act": "r1"}
            return send(chat, "أرسل الكلمة المفتاحية (مثلاً: الدوام)، أو /cancel")
        if kind == "btns":
            PENDING[chat] = {"act": "b1"}
            return send(chat, "أرسل اسم الزر (مثلاً: 📅 الجدول)، أو /cancel")
    if data.startswith("d:"):
        _, kind, i = data.split(":")
        key = {"kn": "knowledge", "rules": "rules", "btns": "buttons"}[kind]
        with LOCK:
            STATE[key] = [x for x in STATE[key] if x["id"] != int(i)]
        save()
        return admin_cb(chat, "a:" + kind)


def admin_text(chat, text, msg=None):
    p = PENDING.get(chat)
    if text.strip() == "/cancel":
        PENDING.pop(chat, None)
        return show_main(chat)
    if not p:
        return False
    act = p["act"]
    if act == "adm1":
        uid2 = None
        fwd = (msg or {}).get("forward_origin", {}) or {}
        if fwd.get("type") == "user":
            uid2 = fwd["sender_user"]["id"]
        elif (msg or {}).get("forward_from"):
            uid2 = msg["forward_from"]["id"]
        elif re.fullmatch(r"\d{5,15}", text.strip()):
            uid2 = int(text.strip())
        if uid2 is None:
            return send(chat, "ما فهمت. أرسل رقم ID (أرقام فقط) أو حوّل رسالة منه، أو /cancel")
        PENDING.pop(chat)
        with LOCK:
            if uid2 != ADMIN_ID and uid2 not in STATE["admins"]:
                STATE["admins"].append(uid2)
        save()
        send(chat, "تمت إضافة الأدمن %d ✅ يكدر يفتح /admin" % uid2)
        try:
            send(uid2, "صرت أدمن بالبوت. اكتب /admin لفتح لوحة التحكم.")
        except Exception:
            pass
        return admin_cb(chat, "a:adm")
    if act in ("prompt", "welcome"):
        STATE[act] = text
        save()
        PENDING.pop(chat)
        send(chat, "تم ✅")
        return show_main(chat)
    if act == "kn1":
        PENDING[chat] = {"act": "kn2", "title": text[:80]}
        return send(chat, "هسه أرسل نص المعلومة كامل (تكدر تبعث رسائل طويلة).")
    if act == "kn2":
        STATE["knowledge"].append({"id": nid(), "title": p["title"], "text": text})
        save()
        PENDING.pop(chat)
        send(chat, "تمت إضافة المعلومة ✅")
        return admin_cb(chat, "a:kn")
    if act == "r1":
        PENDING[chat] = {"act": "r2", "kw": text.strip()[:60]}
        return send(chat, "هسه أرسل الرد اللي يطلع لما أحد يكتب هالكلمة.")
    if act == "r2":
        STATE["rules"].append({"id": nid(), "kw": p["kw"], "reply": text})
        save()
        PENDING.pop(chat)
        send(chat, "تم ✅")
        return admin_cb(chat, "a:rules")
    if act == "b1":
        PENDING[chat] = {"act": "b2", "label": text.strip()[:40]}
        return send(chat, "هسه أرسل النص اللي يطلع لما يضغطون الزر.")
    if act == "b2":
        STATE["buttons"].append({"id": nid(), "label": p["label"], "reply": text})
        save()
        PENDING.pop(chat)
        send(chat, "تم ✅ يظهر بـ /start")
        return admin_cb(chat, "a:btns")
    if act == "bc":
        PENDING.pop(chat)
        n = 0
        for uid in list(STATE["users"].keys()):
            if send(int(uid), text).get("ok"):
                n += 1
            time.sleep(0.06)
        return send(chat, "وصلت لـ %d مستخدم." % n)
    return False


# ---- users ----
def track(msg):
    u = msg["from"]
    with LOCK:
        d = STATE["users"].setdefault(str(u["id"]), {"name": u.get("first_name", ""), "first": time.time(), "msgs": 0})
        d["msgs"] = d.get("msgs", 0) + 1
        d["last"] = time.time()
    DIRTY["t"] = time.time()


def handle_message(msg):
    chat = msg["chat"]["id"]
    if msg["chat"]["type"] != "private":
        return
    text = msg.get("text") or ""
    uid = msg["from"]["id"]
    is_admin_ = is_admin(uid)
    track(msg)
    if is_admin_:
        if text in ("/admin", "/panel", "/menu"):
            return show_main(chat)
        if text.startswith("/start"):
            send(chat, STATE["welcome"], user_kb())
            return send(chat, "أنت الأدمن. اكتب /admin لفتح لوحة التحكم.")
        if PENDING.get(chat) is not None or text.strip() == "/cancel":
            r = admin_text(chat, text, msg)
            if r is not False:
                return
    if text.startswith("/start"):
        return send(chat, STATE["welcome"], user_kb())
    if not text:
        return send(chat, "أستقبل رسائل نصية بس حالياً.")
    low = text.lower()
    for r in STATE["rules"]:
        if r["kw"].lower() in low:
            return send(chat, r["reply"], user_kb())
    if STATE["ai_on"] and GKEY:
        tg("sendChatAction", chat_id=chat, action="typing")
        out = ai_answer(uid, text)
        if out:
            if "[NOANSWER]" in out:
                out = out.replace("[NOANSWER]", "").strip() or "ما عندي معلومة مؤكدة عن هذا، راح أخلي المسؤول يشوفه."
                with LOCK:
                    STATE["no_answer"].append(text[:200])
                    del STATE["no_answer"][:-50]
                save()
            return send(chat, out, user_kb())
    return send(chat, "هسه ما أكدر أجاوب، جرب بعدين أو استخدم الأزرار.", user_kb())


def handle_cb(cb):
    chat = cb["message"]["chat"]["id"]
    uid = cb["from"]["id"]
    data = cb.get("data", "")
    tg("answerCallbackQuery", callback_query_id=cb["id"])
    if data.startswith("u:"):
        i = int(data[2:])
        for b in STATE["buttons"]:
            if b["id"] == i:
                return send(chat, b["reply"], user_kb())
        return
    if not is_admin(uid):
        return
    admin_cb(chat, data)


def poll():
    off = None
    while True:
        r = tg("getUpdates", offset=off, timeout=30, allowed_updates=["message", "callback_query"])
        if not r.get("ok"):
            time.sleep(3)
            continue
        for u in r["result"]:
            off = u["update_id"] + 1
            try:
                if "message" in u:
                    handle_message(u["message"])
                elif "callback_query" in u:
                    handle_cb(u["callback_query"])
            except Exception:
                traceback.print_exc()


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def keepalive():
    url = os.environ.get("RENDER_EXTERNAL_URL")
    while url:
        time.sleep(600)
        try:
            requests.get(url, timeout=20)
        except Exception:
            pass


def main():
    if not TOKEN:
        raise SystemExit("BOT_TOKEN missing")
    load()
    tg("deleteWebhook")
    threading.Thread(target=lambda: HTTPServer(("0.0.0.0", PORT), H).serve_forever(), daemon=True).start()
    threading.Thread(target=keepalive, daemon=True).start()
    threading.Thread(target=backup_loop, daemon=True).start()
    print("bot started, ai=%s" % bool(GKEY))
    poll()


if __name__ == "__main__":
    main()
