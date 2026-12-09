import json
import os
import re
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from curl_cffi import requests

FILM_URL = "https://www.pathe.tn/en/films/sahbek-rajel-3-3-57186"
CINEMA_URL = "https://www.pathe.tn/en/cinemas/cinema-pathe-azur-city"
CINEMA_SLUG = "cinema-pathe-azur-city"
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


def sync_group_size_from_telegram(state: dict) -> int | None:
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
        return group_size if isinstance(group_size, int) and group_size > 0 else None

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

    return group_size if isinstance(group_size, int) and group_size >= 1 else None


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


def fetch_get(url: str) -> requests.Response:
    return requests.get(
        url,
        impersonate="chrome120",
        headers={
            "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,fr;q=0.8",
            "Referer": FILM_URL,
        },
        timeout=25,
    )


def is_blocked_page(text: str) -> bool:
    low = text.lower()
    return "access error" in low or "allo houston" in low or "reference :" in low


def fetch_showtimes_from_pathe_api(film_url: str, film_html: str = "") -> list[dict]:
    m = re.search(r"-(\d+)/?$", film_url.strip())
    if not m:
        return []
    show_id = m.group(1)

    # 1. Inspect embedded JSON (__NEXT_DATA__ / Nuxt / inline JSON) in film_html
    if film_html:
        api_paths = set(re.findall(r'["\'](/api/[^"\']+)["\']', film_html))
        if api_paths:
            print("DEBUG_API_PATHS:", sorted(api_paths))

        next_data = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', film_html, re.S)
        if next_data:
            print("DEBUG_NEXT_DATA_SAMPLE:", next_data.group(1)[:400])
    return []

def seat_tip_for_group(group_size: int) -> str:
    if group_size == 1:
        return "Aim for a single aisle-adjacent or dead-center seat ~2/3 back from the screen."
    return f"Aim for {group_size} adjacent seats in the middle rows (~2/3 back) so nobody gets split."


def inspect_screenings(group_size: int) -> dict:
    film_resp = fetch_get(FILM_URL)
    if film_resp.status_code == 403 or is_blocked_page(film_resp.text):
        return {"blocked": True}
    film_resp.raise_for_status()

    cinema_text_content = ""
    try:
        cinema_resp = fetch_get(CINEMA_URL)
        if cinema_resp.status_code == 200 and not is_blocked_page(cinema_resp.text):
            cinema_soup = BeautifulSoup(cinema_resp.text, "html.parser")
            cinema_text_content = " ".join(cinema_soup.get_text(" ", strip=True).split()).lower()
    except Exception:
        pass

    film_soup = BeautifulSoup(film_resp.text, "html.parser")
    film_text = " ".join(film_soup.get_text(" ", strip=True).split()).lower()

    not_yet_showing = "this movie is not yet showing in cinemas" in film_text
    has_movie_in_cinema = "sahbek" in cinema_text_content and "rajel" in cinema_text_content

    sessions = fetch_showtimes_from_pathe_api(FILM_URL, film_resp.text)
    ov_sessions = [s for s in sessions if s["is_ov"]] or sessions

    chosen = None
    if PREFERRED_TIME:
        chosen = next((s for s in ov_sessions if s["time"] == PREFERRED_TIME), None)
    if not chosen and ov_sessions:
        chosen = ov_sessions[0]

    schedule_available = (not not_yet_showing) or has_movie_in_cinema or len(sessions) > 0
    booking_available = len(sessions) > 0

    return {
        "blocked": False,
        "schedule_available": schedule_available,
        "booking_available": booking_available,
        "first_ov_time": chosen["time"] if chosen else None,
        "all_times": [s["time"] for s in ov_sessions],
        "seat_tip": seat_tip_for_group(group_size),
    }

def main() -> None:
    state = load_state()
    old_state_snapshot = json.dumps(state, sort_keys=True)

    group_size = sync_group_size_from_telegram(state)
    if json.dumps(state, sort_keys=True) != old_state_snapshot:
        save_state(state)

    # 1. Ask for group size first and WAIT until user answers before sending seat advice
    if group_size is None:
        if not state.get("asked_group_size"):
            send_telegram("how many of u ? (Reply with a number, e.g. 1, 2, 3, 4)")
            state["asked_group_size"] = True
        if json.dumps(state, sort_keys=True) != old_state_snapshot:
            save_state(state)
        return

    result = inspect_screenings(group_size)
    print("DEBUG:", result)

    if result.get("blocked"):
        print("Akamai blocked request on this run; retrying next run.")
        if json.dumps(state, sort_keys=True) != old_state_snapshot:
            save_state(state)
        return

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
        save_state(state)

    if result["booking_available"] and not state.get("booking_notified"):
        times_str = ", ".join(result["all_times"])
        send_telegram(
            f"🎟️ Screenings open at {CINEMA_NAME}!\n"
            f"🕒 First Original Version time: {result['first_ov_time']}\n"
            f"📅 All detected OV times: {times_str}\n"
            f"👥 Group size: {group_size}\n"
            f"💺 Seat strategy: {result['seat_tip']}\n"
            f"🔗 Book now: {FILM_URL}"
        )
        state["booking_notified"] = True
        save_state(state)
    if json.dumps(state, sort_keys=True) != old_state_snapshot:
        save_state(state)


if __name__ == "__main__":
    main()
