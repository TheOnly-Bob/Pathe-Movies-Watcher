import json
import os
import re
import requests
from playwright.sync_api import sync_playwright

FILM_URL = "https://www.pathe.tn/en/films/sahbek-rajel-3-3-57186"
CINEMA_NAME = "Pathé Azur City"
STATE_FILE = "state.json"

# Seat & showtime preferences
GROUP_SIZE = 1          # Change to 2, 3, or 4 if going with a group
PREFERRED_TIME = None   # Set e.g. "21:00" to target a specific hour, or None for earliest

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def send_telegram(message: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": CHAT_ID, "text": message, "disable_web_page_preview": False},
        timeout=20,
    )
    resp.raise_for_status()


def load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {"schedule_notified": False, "booking_notified": False}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def pick_best_seats(available_seats: list[dict], group_size: int) -> str:
    """
    Scores available seats by proximity to the ideal auditorium sweet spot
    (~65% back from the screen, dead center horizontally) and finds
    `group_size` adjacent seats in the same row.
    """
    if not available_seats:
        return "Seat map loaded, but no free seat coordinates were exposed."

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
            # Require contiguous seat numbers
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


def inspect_screenings() -> dict:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(FILM_URL, wait_until="networkidle", timeout=45000)
        page.wait_for_timeout(2500)

        body_text = page.inner_text("body")
        not_yet_showing = "this movie is not yet showing in cinemas" in body_text.lower()

        # Find all session cards/buttons mentioning Azur City and a HH:MM time
        sessions = []
        candidates = page.locator("a, button").all()
        for el in candidates:
            try:
                txt = " ".join(el.inner_text().split())
            except Exception:
                continue
            time_match = re.search(r"\b([01]?\d|2[0-3]):[0-5]\d\b", txt)
            if not time_match:
                continue

            # Check parent container text for cinema & version tags (VO, VOSTFR, VA)
            parent_txt = el.evaluate(
                "el => (el.closest('section, article, li, div') || el).innerText"
            )
            if CINEMA_NAME.lower() not in parent_txt.lower():
                continue

            is_original = any(
                tag in parent_txt.upper() for tag in ["VOSTFR", "VOST", " VO", "VA"]
            ) and "VF" not in parent_txt.upper()

            sessions.append(
                {
                    "time": time_match.group(0),
                    "is_original": is_original,
                    "raw": txt,
                    "locator": el,
                }
            )

        # Filter for original version first (fallback to any session if tag not explicit)
        ov_sessions = [s for s in sessions if s["is_original"]] or sessions
        ov_sessions.sort(key=lambda s: s["time"])

        chosen = None
        if PREFERRED_TIME:
            chosen = next((s for s in ov_sessions if s["time"] == PREFERRED_TIME), None)
        if not chosen and ov_sessions:
            chosen = ov_sessions[0]

        seat_recommendation = "Select a session on the page to view live seats."
        booking_found = False

        if chosen:
            booking_found = True
            try:
                chosen["locator"].click(timeout=5000)
                page.wait_for_load_state("networkidle", timeout=20000)
                page.wait_for_timeout(2500)

                # Extract available seat elements from the interactive seat plan
                raw_seats = page.evaluate(
                    """() => {
                        const nodes = document.querySelectorAll('[data-seat], [aria-label*="seat" i], [aria-label*="siège" i], button[class*="seat" i]');
                        const free = [];
                        for (const n of nodes) {
                            const cls = (n.className || '').toString().toLowerCase();
                            const disabled = n.disabled || cls.includes('occupied') || cls.includes('unavailable') || cls.includes('sold') || cls.includes('taken');
                            if (disabled) continue;
                            const label = n.getAttribute('data-seat') || n.getAttribute('aria-label') || n.innerText || '';
                            const m = label.match(/([A-Z])\\s*-?\\s*(\\d+)/i);
                            if (m) free.push({ row: m[1].toUpperCase(), num: parseInt(m[2], 10) });
                        }
                        return free;
                    }"""
                )
                if raw_seats:
                    seat_recommendation = pick_best_seats(raw_seats, GROUP_SIZE)
            except Exception:
                pass

        browser.close()
        return {
            "schedule_available": (not not_yet_showing) or len(sessions) > 0,
            "booking_available": booking_found,
            "first_ov_time": chosen["time"] if chosen else None,
            "seat_suggestion": seat_recommendation,
        }


def main() -> None:
    state = load_state()
    result = inspect_screenings()
    changed = False

    if result["schedule_available"] and not state["schedule_notified"]:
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
        changed = True

    if result["booking_available"] and not state["booking_notified"]:
        send_telegram(
            f"🎟️ Ticket reservations open at {CINEMA_NAME}!\n"
            f"🕒 First Original Version showtime: {result['first_ov_time']}\n"
            f"💺 Best available seat(s) for {GROUP_SIZE}: {result['seat_suggestion']}\n"
            f"🔗 Book now: {FILM_URL}"
        )
        state["booking_notified"] = True
        changed = True

    if changed:
        save_state(state)


if __name__ == "__main__":
    main()
