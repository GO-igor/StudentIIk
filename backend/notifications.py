"""Сообщения для сайта и VK вычисляются из тех же записей и расписания студента."""
import datetime as dt

from dates import fmt
from records import HOMEWORK_EVENING, reminder_line

WD = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
BRIEF_FROM, BRIEF_TO = dt.time(7, 30), dt.time(12)


def when(s):
    """'2026-10-17 10:00' → 'сб 17.10 в 10:00', '2026-10-17' → 'сб 17.10'."""
    d = dt.datetime.fromisoformat(s if " " in s else s + " 00:00")
    return f"{WD[d.weekday()]} {d:%d.%m}" + (f" в {d:%H:%M}" if " " in s else "")


def post_text(p, due=None):
    """Объявление или Д/З от старосты одним сообщением."""
    if p["kind"] == "homework":
        return f"📚 Староста задал Д/З по предмету «{p['subject']}»: {p['task']}" + (f" (к {when(due or p['due'])})")
    return f"📢 Объявление от старосты: {p['text']}" + (f" ({when(p['at'])})" if p.get("at") else "")


def brief_text(s):
    """Утренний брифинг, включая свободный день, из get_daily_brief без модели."""
    lines = [f"☀️ Доброе утро! Сегодня {WD[dt.date.fromisoformat(s['date']).weekday()]} "
             f"{dt.date.fromisoformat(s['date']):%d.%m}, {s['week']} неделя."]
    if s.get("holiday"):
        lines.append("Нерабочий день, пар нет 🎉")
    elif s["lessons"]:
        for l in s["lessons"]:
            where = f" — {l['building']}, ауд. {l['room']}" if l.get("building") else ""
            sub = f" (подгруппа {l['subgroup']})" if l.get("subgroup") else ""
            walk = f" 🚶 ~{l['walk_from_prev_minutes']} мин от прошлой" if l.get("walk_from_prev_minutes") else ""
            lines.append(f"• {l['time'][:5]} {l['subject']}, {l['type']}{sub}{where}{walk}")
    else:
        lines.append("Пар нет 🎉")
    if s.get("from_starosta"):
        lines += ["", "📢 От старосты:"] + [
            f"• Д/З по предмету «{x['subject']}»: {x['task']} (к {when(x['due'])})" if x["kind"] == "homework"
            else f"• {x['text']}" + (f" ({when(x['at'])})" if x.get("at") else "") for x in s["from_starosta"]]
    if s.get("reminders"):
        lines += ["", "⏰ Напоминания:"] + [
            f"• {when(r['fire_at'])} — " + (f"Д/З к паре «{r['subject']}»" + (f": {r['text']}" if r.get("text") else "")
                                         if r.get("subject") else r["text"]) for r in s["reminders"]]
    return "\n".join(lines)


def pending_notifications(backend, channel):
    sent = backend.store.delivered_ids(backend.account_id, channel)
    now = backend.now
    cutoff = fmt(now - dt.timedelta(days=7))
    for note in backend.due_reminders(delete=False):
        key = ("note", note["id"])
        if key not in sent and note["fire_at"] > cutoff:
            yield key[0], key[1], reminder_line(note)
    for post in backend._posts():
        key = ("post", post["id"])
        if key in sent or post["author_id"] == backend.account_id or post["created"] > fmt(now):
            continue
        due = None
        if post["kind"] == "homework":
            due = backend._post_due(post)
            deadline = dt.datetime.fromisoformat(due if " " in due else due + " 23:59")
            fire = (dt.datetime.fromisoformat(post["remind_at"]) if post.get("remind_at") else
                    dt.datetime.combine(deadline.date() - dt.timedelta(days=1), HOMEWORK_EVENING))
            if now < fire or now >= deadline:
                continue
        yield key[0], key[1], post_text(post, due)
