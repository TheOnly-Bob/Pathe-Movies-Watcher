import json
import os
import re
from bs4 import BeautifulSoup
from curl_cffi import requests

FILM_URL = "https://www.pathe.tn/en/films/sahbek-rajel-3-3-57186"
CINEMA_URL = "https://www.pathe.tn/en/cinemas/cinema-pathe-azur-city"
CINEMA_NAME = "Pathé Azur City"
STATE_FILE = "state.json"
PREFERRED_TIME = None  # Set e.g. "21:00" or None for earliest Original Version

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


def fetch_html(url: str) -> str:
    resp = requests.get(
        url,
        impersonate="chrome120",
        headers={
            "Accept-Language": "en-US,en;q=0.9,fr;q=0.8",
            "Referer": "https://www.pathe.tn/",
        },
        timeout=25,
    )
    resp.raise_for_status()
    return resp.text


def is_blocked_page(text: str) -> bool:
    low = text.lower()
    return "access error" in low or "allo houston" in low or "reference :" in low


def extract_ov_times(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    found: dict[str, bool] = {}

    # 1. Look at elements containing HH:MM times
    for tag in soup.find_all(["a", "button", "span", "div", "li"]):
        txt = " ".join(tag.get_text(" ", strip=True).split())
        if len(txt) > 120:
            continue
        m = re.search(r"\b([01]?\d|2[0-3]):[0-5]\d\b", txt)
        if not m:
            continue
        t = m.group(0)
        parent = tag.find_parent(["section", "article", "li", "div"])
        ctx = (" ".join(parent.get_text(" ", strip=True).split()) if parent else txt).upper()
        is_vf = "VF" in ctx and "VO" not in ctx
        is_ov = any(k in ctx for k in ["VOSTFR", "VOST", "VO", "VA"]) and not is_vf
        if t not in found or is_ov:
            found[t] = is_ov

    # 2. Also check any JSON/script blocks for showtime hours
    for script in soup.find_all("script"):
        raw = script.string or ""
        if not raw:
            continue
        for m in re.finditer(r'"(?:start|time|hour|showtime|seance|date)[^"]*"\s*:\s*"[^"]*?([01]?\d|2[0-3]):([0-5]\d)', raw, re.I):
            t = f"{int(m.group(1)):02d}:{m.group(2)}"
            found.setdefault(t, True)

    ov_times = sorted([t for t, is_ov in found.items() if is_ov])
    return ov_times if ov_times else sorted(found.keys())


def seat_tip_for_group(group_size: int) -> str:
    if group_size == 1:
        return "Aim for a single aisle-adjacent or dead-center seat ~2/3 back from the screen."
    return f"Aim for {group_size} adjacent seats in the middle rows (~2/3 back) so nobody gets split."


def inspect_screenings(group_size: int) -> dict:
    film_html = fetch_html(FILM_URL)
    cinema_html = fetch_html(CINEMA_URL)

    if is_blocked_page(film_html) or is_blocked_page(cinema_html):
        return {
            "blocked": True,
            "schedule_available": False,
            "booking_available": False,
            "first_ov_time": None,
            "all_times": [],
            "seat_tip": seat_tip_for_group(group_size),
        }

    film_soup = BeautifulSoup(film_html, "html.parser")
    cinema_soup = BeautifulSoup(cinema_html, "html.parser")

    film_text = " ".join(film_soup.get_text(" ", strip=True).split()).lower()
    cinema_text = " ".join(cinema_soup.get_text(" ", strip=True).split()).lower()

    not_yet_showing = "this movie is not yet showing in cinemas" in film_text
    has_movie_in_cinema = "sahbek" in cinema_text and "rajel" in cinema_text

    ov_times = extract_ov_times(film_html)
    chosen_time = None
    if PREFERRED_TIME and PREFERRED_TIME in ov_times:
        chosen_time = PREFERRED_TIME
    elif ov_times:
        chosen_time = ov_times[0]

    booking_links = [
        a["href"]
        for a in film_soup.find_all("a", href=True)
        if any(w in a["href"].lower() or w in a.get_text(" ", strip=True).lower() for w in ["ticket", "billet", "book", "session", "seance"])
    ]

    schedule_available = (not not_yet_showing) or has_movie_in_cinema or (len(ov_times) > 0)
    booking_available = (len(ov_times) > 0) or (len(booking_links) > 0)

    return {
        "blocked": False,
        "schedule_available": schedule_available,
        "booking_available": booking_available,
        "first_ov_time": chosen_time,
        "all_times": ov_times,
        "seat_tip": seat_tip_for_group(group_size),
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

    if result["blocked"]:
        print("Akamai blocked request on this run; skipping state change so next run retries.")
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

    if result["booking_available"] and not state.get("booking_notified"):
        times_str = ", ".join(result["all_times"]) if result["all_times"] else "Check page"
        first_str = result["first_ov_time"] or "Check page"
        send_telegram(
            f"🎟️ Screenings / booking info at {CINEMA_NAME}!\n"
            f"🕒 First Original Version time: {first_str}\n"
            f"📅 All detected times: {times_str}\n"
            f"👥 Group size: {group_size}\n"
            f"💺 Seat strategy: {result['seat_tip']}\n"
            f"🔗 {FILM_URL}"
        )
        state["booking_notified"] = True

    if json.dumps(state, sort_keys=True) != old_state_snapshot:
        save_state(state)


if __name__ == "__main__":
    main()
