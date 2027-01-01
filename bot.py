"""Send scheduled Telegram messages with catch-up and persistent deduplication."""
import asyncio
import base64
from collections import Counter
import json
import os
import secrets
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

from admin_id import private_id
import hybrid
import sources
from zoneinfo import ZoneInfo

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

WIB = ZoneInfo("Asia/Jakarta")
# Local WIB hours and minutes, in posting order.
TIMES = [
    (10, 25, "CAMBODIA"),
    (10, 55, "BULLSEYE"),
    (11, 55, "TTM 13"),
    (12, 25, "SYDNEY"),
    (14, 0, "CHINA"),
    (14, 55, "TTM 16"),
    (15, 55, "JAPAN"),
    (16, 0, "SGP"),
    (17, 55, "TTM 19"),
    (18, 45, "PCSO"),
    (19, 20, "TAIWAN"),
    (19, 25, "HONGKONG"),
    (20, 55, "TTM 22"),
    (21, 55, "TTM 23"),
    (22, 55, "TTM 24"),
]
STATE_PATH = ".telegram-sent.json"
CATCHUP_MINUTES = 15
VIP_MARKETS = frozenset({"CAMBODIA", "SYDNEY", "SGP", "TAIWAN", "HONGKONG"})
VIP_LINKS = (
    "https://mez.ink/mbahpola",
    "https://heylink.me/mbahpola",
)


# Shared sample for every market. The first 12 archive entries also occur
# in the November Hong Kong series and are included only once.
HISTORICAL_RESULTS = """
7792 6948 9854 1184 8277 4153 5872 1680 1510 3834 4580 0509 7256 7231 4830
7174 4597 9532 5480 1269 3581 5096 8280 3778 8385 8262 5379 6297 7345 3967
5805 6754 2615 3534 6469 8270 6196 3268 9181 7176 6962 3686 2164 6987 5232
3159 5872 6807 2771 0823 9540 4659 9608 2036 0860 3725 9059 5065 0379 4332
9298 0040 1401 0076 6140 9348 3462 4146 5162 0752 0096 0841 4207 2055 8129
7085 4795 4953 6492 6038 9598 6190 9925 8710 3732 0507 0863 9160 0747 9487
5905 0578 4877 3714 0025 1430 9146 3843 0433 9274 7281 6479 5530 7839 5091
2045 0528 8981 8127 5370 6395 9765 5072 9583 1079 6187 5091 9007 8214 7617
9761 2081 8145 9432 5078
""".split()
MODEL_VERSION = "pooled-last-three-v3"
DIGITS = "0123456789"


def generate_digits(rng=None) -> str:
    """Draw five digits with replacement, weighted by historical 3D endings."""
    results = HISTORICAL_RESULTS
    if not results or any(
        len(result) != 4 or any(digit not in DIGITS for digit in result)
        for result in results
    ):
        raise ValueError("Historical results must contain four ASCII digits each")
    counts = Counter(digit for result in results for digit in result[-3:])
    weights = [counts[digit] + 1 for digit in DIGITS]
    rng = rng if rng is not None else secrets.SystemRandom()
    return "".join(rng.choices(DIGITS, weights=weights, k=5))


def make_message(name: str, now: datetime, vip_url: str, digits: str = None) -> str:
    digits = generate_digits() if digits is None else digits

    bbfs = " * ".join(digits)
    three_digit = " * ".join((digits[:3], digits[2:]))
    two_digit = " * ".join((digits[:2], digits[1:3], digits[2:4], digits[3:]))

    parts = [
        f"🔮 {name} · {now:%d/%m}",
        f"⚡BBFS⚡\n{bbfs}",
        f"🎯\n{three_digit}\n{two_digit}",
        "──────────",
    ]
    if off_today(now.weekday()):
        parts.append(f"💤 OFF HARI INI: {' • '.join(off_today(now.weekday()))}")
    parts.append("🤞 SALAM JP PAUS & TETAP UPS!")
    if name in VIP_MARKETS:
        parts.append(f"Mau Main? Di Sini 👇\n🔗 {vip_url}")
    return "\n\n".join(parts)


def github_state(method="GET", payload=None, path=STATE_PATH):
    """Read/write persistent sent-state on the default branch."""
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if method == "GET" and exc.code == 404:
            return None
        raise


def read_state():
    result = github_state()
    if result is None:
        return {}, None
    contents = base64.b64decode(result["content"]).decode()
    state = json.loads(contents)
    for market in ("TAIWAN", "CAMBODIA", "CHINA"):
        marker = f"META:{market.lower()}_source"
        if state.get(marker) == "itotodata-last4":
            continue
        state.get("META:results", {}).pop(market, None)
        for key, record in state.items():
            if key.endswith(":" + market) and isinstance(record, dict):
                record.pop("result", None)
                record.pop("evaluation", None)
        state[marker] = "itotodata-last4"
    return state, result["sha"]


def save_state(state, sha):
    # Keep only recent days to avoid growing the file forever.
    cutoff = (datetime.now(WIB).date() - timedelta(days=35)).isoformat()
    state = {key: value for key, value in state.items() if (key.startswith("META:") or key[:10] >= cutoff)}
    payload = {
        "message": "Record Telegram schedule delivery",
        "content": base64.b64encode(
            (json.dumps(state, indent=2, ensure_ascii=False) + "\n").encode()
        ).decode(),
    }
    if sha:
        payload["sha"] = sha
    github_state("PUT", payload)


def is_off(name, day):
    return ((name == "PCSO" and day == 6) or
            (name == "SGP" and day in (1, 4)))


def off_today(day):
    return [name for _, _, name in TIMES if is_off(name, day)]


def menu_keyboard(state):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔮 BUKA LIST PASARAN / PROGRESS", url="https://t.me/theprediksitogelbot/pasaran"),
    ]])


async def admin(bot, message):
    await bot.send_message(chat_id=private_id(), text=message)


def refresh(cache, name, today, dates):
    history = cache.setdefault(name, {})
    if not all(d in history for d in dates):
        rows = sources.fetch(name, today, dates)
        history.update(rows)
    return [history[d] for d in dates if d in history]


def weekly_hit_lines(entries):
    groups = {"3D acak": [], "2D depan": [], "2D tengah": [], "2D belakang": [], "2D persis format lama": []}
    for key, record in sorted(entries.items()):
        evaluation = record.get("evaluation")
        digits, result = record.get("digits"), record.get("result")
        if not evaluation or not digits or not result:
            continue
        day, _, name = key.partition(":")
        prefix = f"{date.fromisoformat(day):%d/%m} {name} | {digits} → {result}"
        if evaluation["3d"]:
            groups["3D acak"].append(f"{prefix} | Kena {result[-3:]}")
        positions = evaluation.get("2d_positions")
        if positions is None:
            if evaluation["2d"]:
                groups["2D persis format lama"].append(f"{prefix} | Kena {result[-2:]}")
        else:
            for label, pair in (("depan", result[:2]), ("tengah", result[1:3]), ("belakang", result[-2:])):
                if positions[label]:
                    groups[f"2D {label}"].append(f"{prefix} | Kena {pair}")

    lines = []
    for category, hits in groups.items():
        if hits:
            lines.extend(["", category, *hits])
    return lines


def make_report(entries, title):
    scored = [v["evaluation"] for v in entries.values() if "evaluation" in v]
    waiting = sum(k.partition(":")[2] in sources.MARKETS and "evaluation" not in v
                  for k, v in entries.items())
    outside_evaluation = len(entries) - len(scored) - waiting
    report = (
        f"{title}\n\n"
        f"Prediksi terkirim: {len(entries)}\n"
        f"Sudah dinilai: {len(scored)}\n\n"
        f"3D acak: {sum(x['3d'] for x in scored)}\n"
        f"2D depan: {sum(x.get('2d_positions', {}).get('depan', False) for x in scored)}\n"
        f"2D tengah: {sum(x.get('2d_positions', {}).get('tengah', False) for x in scored)}\n"
        f"2D belakang: {sum(x.get('2d_positions', {}).get('belakang', False) for x in scored)}\n"
        f"2D persis format lama: {sum(x['2d'] for x in scored if '2d_positions' not in x)}\n\n"
        f"Hasil undian belum terbaca: {waiting}\n"
        f"Di luar evaluasi otomatis: {outside_evaluation}"
    )
    hit_lines = weekly_hit_lines(entries)
    if hit_lines:
        report += "\n\nRincian angka yang cocok\n" + "\n".join(hit_lines)
    return report, waiting


def report_messages(report, title, max_chars=3800):
    message = ""
    for line in report.split("\n"):
        if len(message) + 1 + len(line) > max_chars:
            yield message.rstrip()
            message = title
        message = f"{message}\n{line}" if message else line
    if message:
        yield message.rstrip()


async def maintain(bot, now, state, sha):
    today = now.date()
    cache = state.setdefault("META:results", {})
    cutoff = (today - timedelta(days=35)).isoformat()
    pending = []
    for name in sources.MARKETS:
        dates = hybrid.previous_dates(name, today, is_off)
        values = refresh(cache, name, today, dates)
        if len(values) < 4 and name not in {"HONGKONG", "PCSO"}:
            pending.append(name)
        cache[name] = {d: v for d, v in cache[name].items() if d >= cutoff}
    for key, record in state.items():
        if key.startswith("META:") or not isinstance(record, dict):
            continue
        day, _, name = key.partition(":")
        if name not in sources.MARKETS or not record.get("digits") or day >= today.isoformat():
            continue
        result_day = hybrid.draw_date(name, date.fromisoformat(day)).isoformat()
        result = cache[name].get(result_day)
        if result:
            record["result"] = result
            record["evaluation"] = hybrid.score(
                record["digits"], result, record.get("2d_format") == "four-position-v1"
            )
    state["META:last_review"] = today.isoformat()
    if pending and state.get("META:review_alert") != today.isoformat():
        await admin(bot, "⚠️ Data belum lengkap, akan dicek ulang sebelum pengiriman: " + ", ".join(pending))
        state["META:review_alert"] = today.isoformat()
    save_state(state, sha)
    state, sha = read_state()

    # Keep incomplete daily reports pending for the following morning.
    previous_day = (today - timedelta(days=1)).isoformat()
    if now.hour == 9:
        pending_days = state.setdefault("META:daily_pending", [])
        if state.get("META:daily_last_considered") != previous_day:
            pending_days.append(previous_day)
            state["META:daily_last_considered"] = previous_day
        for report_day in list(pending_days):
            daily_entries = {k: v for k, v in state.items()
                             if k.startswith(report_day + ":") and isinstance(v, dict)}
            for key, record in daily_entries.items():
                name = key.partition(":")[2]
                if name not in sources.MARKETS or record.get("evaluation") or not record.get("digits"):
                    continue
                result_day = hybrid.draw_date(name, date.fromisoformat(report_day)).isoformat()
                values = refresh(state.setdefault("META:results", {}), name, today, [result_day])
                if values:
                    record["result"] = values[0]
                    record["evaluation"] = hybrid.score(
                        record["digits"], values[0], record.get("2d_format") == "four-position-v1"
                    )
            if not daily_entries:
                pending_days.remove(report_day)
                continue
            daily_title = f"📊 Rekap Harian | {date.fromisoformat(report_day):%d/%m/%Y} WIB"
            daily_report, daily_waiting = make_report(daily_entries, daily_title)
            if daily_waiting:
                continue
            for message in report_messages(daily_report, f"{daily_title} (lanjutan)"):
                await admin(bot, message)
            pending_days.remove(report_day)
            save_state(state, sha)
            state, sha = read_state()
            pending_days = state.setdefault("META:daily_pending", [])
        save_state(state, sha)
        state, sha = read_state()

    # Archive each completed prediction week. Rebuild while results are pending.
    end = today - timedelta(days=today.weekday())
    start = end - timedelta(days=7)
    label = start.isoformat()
    entries = {k: v for k, v in state.items()
               if label <= k[:10] < end.isoformat() and isinstance(v, dict)}
    if not entries:
        return
    last_day = end - timedelta(days=1)
    title = f"📊 Rekap Mingguan | {start:%d/%m}–{last_day:%d/%m/%Y} WIB"
    report, waiting = make_report(entries, title)
    path = f"history/{label}.json"
    archive = {"summary": report, "predictions": entries}
    old = github_state(path=path)
    if not old or json.loads(base64.b64decode(old["content"])) != archive:
        payload = {"message": f"Archive Telegram week {label}",
                   "content": base64.b64encode(json.dumps(archive, ensure_ascii=False,
                                                          indent=2).encode()).decode()}
        if old:
            payload["sha"] = old["sha"]
        github_state("PUT", payload, path=path)
    if state.get("META:weekly") != label and (not waiting or today > end):
        for message in report_messages(report, f"{title} (lanjutan)"):
            await admin(bot, message)
        state["META:weekly"] = label
        save_state(state, sha)


async def main():
    now = datetime.now(WIB)
    manual = os.getenv("MANUAL_NAME", "").strip().upper()
    if manual == "AUTO":
        manual = ""
    names = {name for _, _, name in TIMES}
    if manual and manual not in names:
        raise ValueError(f"Unknown prediction name: {manual}")
    if manual and is_off(manual, now.weekday()):
        print(f"{manual} is OFF today; skipping manual prediction.")
        return

    state, sha = read_state()
    due = []
    if manual:
        due.append((manual, now))
    else:
        for hour, minute, name in TIMES:
            planned = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            delay = (now - planned).total_seconds() / 60
            if 0 <= delay <= CATCHUP_MINUTES:
                if is_off(name, now.weekday()):
                    continue
                due.append((name, planned))

    if not due:
        print("No scheduled messages due.")

    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    async with Bot(token=token) as bot:
        if os.getenv("REVIEW_ONLY") == "true":
            await maintain(bot, now, state, sha)
            return
        alert_failed = False
        cache = state.setdefault("META:results", {})
        for name, planned in due:
            key = f"{planned:%Y-%m-%d}:{name}"
            if key in state:
                print(f"Already sent {key}; skipping.")
                continue
            vip_index = int(state.get("META:VIP_NEXT", 0)) % len(VIP_LINKS)
            inputs = []
            if name in sources.MARKETS:
                dates = hybrid.previous_dates(name, planned.date(), is_off)
                inputs = refresh(cache, name, now.date(), dates)
                if len(inputs) < 4:
                    if name in {"HONGKONG", "PCSO"}:
                        print(f"{key}: hasil belum lengkap, kiriman ditahan.")
                        continue
                    alert_key = "META:alert:" + name
                    if state.get(alert_key) != key:
                        try:
                            await admin(bot, f"⚠️ {key} WIB: hasil belum lengkap. Kiriman ditahan. Cek sumber.")
                        except Exception as exc:
                            print("Admin alert failed", type(exc).__name__)
                            alert_failed = True
                            continue
                        state[alert_key] = key
                        save_state(state, sha)
                        state, sha = read_state()
                        cache = state.setdefault("META:results", {})
                    continue
                digits = hybrid.generate(inputs)
            else:
                digits = generate_digits()
            sent = await bot.send_message(chat_id=chat_id, text=make_message(name, now, VIP_LINKS[vip_index], digits), reply_markup=menu_keyboard(state), link_preview_options=LinkPreviewOptions(is_disabled=True))
            state[key] = {
                "sent_at": datetime.now(WIB).isoformat(),
                "message_id": sent.message_id,
                "digits": digits,
                "2d_format": "four-position-v1",
                "model": hybrid.VERSION if inputs else MODEL_VERSION,
                "inputs": inputs,
                "sample_size": len(inputs) or len(HISTORICAL_RESULTS),
            }
            if name in VIP_MARKETS:
                state["META:VIP_NEXT"] = (vip_index + 1) % len(VIP_LINKS)
            save_state(state, sha)
            # Reload the new SHA before recording the next delivery.
            state, sha = read_state()
            cache = state.setdefault("META:results", {})
            print(f"Sent {key}.")
        if alert_failed:
            raise RuntimeError('Failed to notify admin about unavailable results')
        if not manual and not due:
            if now.hour >= 6 and state.get("META:last_review") != now.date().isoformat():
                await maintain(bot, now, state, sha)
                return
            previous_day = (now.date() - timedelta(days=1)).isoformat()
            if now.hour == 9 and (state.get("META:daily_pending") or
                                  state.get("META:daily_last_considered") != previous_day):
                await maintain(bot, now, state, sha)
                return
            for h, m, name in TIMES:
                minutes = (now.replace(hour=h, minute=m, second=0, microsecond=0) - now).total_seconds()/60
                if name in sources.MARKETS and 0 < minutes <= 30 and not is_off(name, now.weekday()):
                    dates = hybrid.previous_dates(name, now.date(), is_off)
                    if not all(d in cache.get(name, {}) for d in dates):
                        refresh(cache, name, now.date(), dates)
                        save_state(state, sha)
                        return

if __name__ == "__main__":
    asyncio.run(main())

