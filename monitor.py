import json
import os
import re
import requests
from playwright.sync_api import sync_playwright

FILM_URL = "https://www.pathe.tn/en/films/sahbek-rajel-3-3-57186"
CINEMA_NAME = "Pathé Azur City"
STATE_FILE = "state.json"
PREFERRED_TIME = None  # e.g. "21:00" or None for earliest Original Version

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"])


def send_telegram(message: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": CHAT_ID, "text": message, "disable_web_page_preview": False},
        timeout=20,
    )
    resp.raise_for_status()


def sync_group_size_from_telegram(state: dict) -> int:
    group_size = state.get("group_size")
    last_update_id = state.get("last_update_id")

    params = {"timeout": 2}
    if last_update_id is not None:
        params["offset"] = last_update_id + 1

    try:
        resp = requests.get(
            f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates",
            params=params,
            timeout=15,
        )
        resp.raise_for_status()
        updates = resp.json().get("result", [])
    except Exception:
        return group_size if isinstance(group_size, int) and group_size > 0 else 1

    max_seen_id = last_update_id
    for upd in updates:
        uid = upd.get("update_id")
        if isinstance(uid, int):
            max_seen_id = uid if max_seen_id is None else max(max_seen_id, uid)

        msg = upd.get("message") or upd.get("edited_message") or {}
        sender_id = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip()

        if sender_id == CHAT_ID and re.fullmatch(r"\d+", text):
            parsed = int(text)
            if 1 <= parsed <= 20:
                group_size = parsed
                state["group_size"] = parsed
                state["asked_group_size"] = True

    if max_seen_id is not None:
        state["last_update_id"] = max_seen_id

    return group_size if isinstance(group_size, int) and group_size >= 1 else 1


def load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {
            "schedule_notified": False,
            "booking_notified": False,
            "group_size": None,
            "asked_group_size": False,
            "last_update_id": None,
        }
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def pick_best_seats(available_seats: list[dict], group_size: int) -> str:
    if not available_seats:
        return "Open the booking link to select seats (seat map requires interactive session step)."

    rows = sorted({s["row"] for s in available_seats})
    ideal_row_idx = int(len(rows) * 0.65)
    ideal_row = rows[min(ideal_row_idx, len(rows) - 1)]

    by_row: dict[str, list[dict]] = {}
    for s in available_seats:
        by_row.setdefault(s["row"], []).append(s)

    best_block = None
    best_score = float("inf")

    for row_label, seats in by_row.items():
        seats.sort(key=lambda x: x["num"])
        max_num = max(x["num"] for x in seats)
        center_num = (max_num + 1) / 2.0
        row_dist = abs(rows.index(row_label) - rows.index(ideal_row))

        for i in range(len(seats) - group_size + 1):
            block = seats[i : i + group_size]
            if all(block[j + 1]["num"] == block[j]["num"] + 1 for j in range(group_size - 1)):
                block_center = sum(x["num"] for x in block) / group_size
                score = (row_dist * 2.5) + abs(block_center - center_num)
                if score < best_score:
                    best_score = score
                    best_block = block

    if not best_block:
        return f"No {group_size} adjacent seats left together in one row—check seat map manually."

    seat_labels = ", ".join(f"{s['row']}{s['num']}" for s in best_block)
    return f"{seat_labels} (Row {best_block[0]['row']}, centered ~2/3 back from screen)"


def inspect_screenings(group_size: int) -> dict:
    captured_json: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})

        def on_response(resp):
            try:
                ct = resp.headers.get("content-type", "")
                if "json" in ct and "pathe.tn" in resp.url:
                    captured_json.append(resp.text())
            except Exception:
                pass

        page.on("response", on_response)
        page.goto(FILM_URL, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)

        # 1. Dismiss cookie banner if present
        for label in ["Accept", "Accepter", "Tout accepter", "Continue"]:
            try:
                btn = page.get_by_role("button", name=re.compile(label, re.I)).first
                if btn.is_visible(timeout=1000):
                    btn.click(timeout=1500)
                    page.wait_for_timeout(1000)
            except Exception:
                pass

        # 2. Click "Book now" / "Sessions" / "Pathé Azur City" if present
        for label in ["Book", "Sessions", "Séances", "Azur City"]:
            try:
                el = page.get_by_text(re.compile(label, re.I)).first
                if el.is_visible(timeout=1500):
                    el.click(timeout=2000)
                    page.wait_for_timeout(2000)
            except Exception:
                pass

        def extract_sessions_from_dom() -> list[dict]:
            raw_items = page.evaluate(
                """() => {
                    const results = [];
                    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                    let node;
                    while ((node = walker.nextNode())) {
                        const txt = (node.nodeValue || '').trim();
                        if (/^([01]?\\d|2[0-3]):[0-5]\\d$/.test(txt)) {
                            const el = node.parentElement;
                            const card = el.closest('a, button, [role="button"], li, article, div') || el;
                            const cardText = (card.innerText || '').replace(/\\s+/g, ' ').trim();
                            results.push({ time: txt, context: cardText });
                        }
                    }
                    return results;
                }"""
            )
            found = []
            for item in raw_items:
                ctx = item["context"].upper()
                is_vf = "VF" in ctx and "VO" not in ctx
                is_original = any(tag in ctx for tag in ["VOSTFR", "VOST", "VO", "VA"]) and not is_vf
                found.append(
                    {
                        "time": item["time"],
                        "is_original": is_original,
                        "context": item["context"],
                    }
                )
            return found

        sessions = extract_sessions_from_dom()

        # 3. If today has no remaining sessions (e.g. evening), click the next date tab
        if not sessions:
            try:
                date_tabs = page.locator("button, a, [role='tab']").filter(
                    has_text=re.compile(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun|Lun|Mar|Mer|Jeu|Ven|Sam|Dim)\b", re.I)
                )
                if date_tabs.count() > 1:
                    date_tabs.nth(1).click(timeout=2500)
                    page.wait_for_timeout(2500)
                    sessions = extract_sessions_from_dom()
            except Exception:
                pass

        # 4. Fallback: scan intercepted Pathé JSON payloads for showtimes
        if not sessions and captured_json:
            blob = "\n".join(captured_json)
            for m in re.finditer(r'"(?:start|time|hour|showtime|date)[^"]*"\s*:\s*"[^"]*?([01]?\d|2[0-3]):([0-5]\d)', blob, re.I):
                sessions.append(
                    {
                        "time": f"{m.group(1)}:{m.group(2)}",
                        "is_original": True,
                        "context": "JSON API",
                    }
                )

        body_text = page.inner_text("body")
        not_yet_showing = "this movie is not yet showing in cinemas" in body_text.lower()

        unique_by_time: dict[str, dict] = {}
        for s in sessions:
            t = s["time"]
            if t not in unique_by_time or s["is_original"]:
                unique_by_time[t] = s

        ordered = sorted(unique_by_time.values(), key=lambda x: x["time"])
        ov_sessions = [s for s in ordered if s["is_original"]] or ordered

        chosen = None
        if PREFERRED_TIME:
            chosen = next((s for s in ov_sessions if s["time"] == PREFERRED_TIME), None)
        if not chosen and ov_sessions:
            chosen = ov_sessions[0]

        seat_recommendation = "Click the session time on Pathé to view live seat availability."
        booking_found = chosen is not None

        if chosen:
            try:
                time_el = page.get_by_text(chosen["time"], exact=True).first
                if time_el.is_visible(timeout=2000):
                    time_el.click(timeout=4000)
                    page.wait_for_timeout(3500)

                    raw_seats = page.evaluate(
                        """() => {
                            const nodes = document.querySelectorAll('[data-seat], [aria-label*="seat" i], [aria-label*="siège" i], button[class*="seat" i], circle[class*="seat" i], rect[class*="seat" i]');
                            const free = [];
                            for (const n of nodes) {
                                const cls = (n.className || '').toString().toLowerCase();
                                const disabled = n.disabled || cls.includes('occupied') || cls.includes('unavailable') || cls.includes('sold') || cls.includes('taken');
                                if (disabled) continue;
                                const label = n.getAttribute('data-seat') || n.getAttribute('aria-label') || n.textContent || '';
                                const m = label.match(/([A-Z])\\s*-?\\s*(\\d+)/i);
                                if (m) free.push({ row: m[1].toUpperCase(), num: parseInt(m[2], 10) });
                            }
                            return free;
                        }"""
                    )
                    if raw_seats:
                        seat_recommendation = pick_best_seats(raw_seats, group_size)
            except Exception:
                pass

        print("DEBUG_BODY_SAMPLE:", " ".join(body_text.split())[:350])
        browser.close()
        return {
            "schedule_available": (not not_yet_showing) or len(ordered) > 0,
            "booking_available": booking_found,
            "first_ov_time": chosen["time"] if chosen else None,
            "all_times": [s["time"] for s in ov_sessions],
            "seat_suggestion": seat_recommendation,
        }

def main() -> None:
    state = load_state()
    old_state_snapshot = json.dumps(state, sort_keys=True)

    group_size = sync_group_size_from_telegram(state)

    if state.get("group_size") is None and not state.get("asked_group_size"):
        send_telegram("how many of u ? (Reply with a number, e.g. 1, 2, 3, 4)")
        state["asked_group_size"] = True

    result = inspect_screenings(group_size)
    print("DEBUG:", result)

    if result["schedule_available"] and not state.get("schedule_notified"):
        time_line = (
            f"🕒 First Original Version projection at {CINEMA_NAME}: {result['first_ov_time']}\n"
            if result["first_ov_time"]
            else ""
        )
        send_telegram(
            f"🎬 Movie schedule live on Pathé Tunisia!\n"
            f"{time_line}"
            f"🔗 {FILM_URL}"
        )
        state["schedule_notified"] = True

    if result["booking_available"] and not state.get("booking_notified"):
        times_list = ", ".join(result["all_times"]) if result["all_times"] else result["first_ov_time"]
        send_telegram(
            f"🎟️ Ticket reservations open at {CINEMA_NAME}!\n"
            f"🕒 First Original Version showtime: {result['first_ov_time']}\n"
            f"📅 All detected OV times: {times_list}\n"
            f"👥 Group size: {group_size}\n"
            f"💺 Best available seat(s): {result['seat_suggestion']}\n"
            f"🔗 Book now: {FILM_URL}"
        )
        state["booking_notified"] = True

    if json.dumps(state, sort_keys=True) != old_state_snapshot:
        save_state(state)


if __name__ == "__main__":
    main()
