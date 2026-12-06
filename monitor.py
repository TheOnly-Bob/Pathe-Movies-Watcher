import json
import os
import requests
from bs4 import BeautifulSoup

FILM_URL = "https://www.pathe.tn/en/films/avengers-doomsday-55390"
CINEMA_URL = "https://www.pathe.tn/en/cinemas/cinema-pathe-azur-city"
STATE_FILE = "state.json"

BOT_TOKEN = os.environ[9172959016:AAHmFPE5uHyn4h9UZUFME7tiXakLEd5C3JU]
CHAT_ID = os.environ[7338707274]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PatheDoomsdayWatcher/1.0)"
}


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


def fetch_soup(url: str) -> BeautifulSoup:
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def main() -> None:
    state = load_state()

    film_soup = fetch_soup(FILM_URL)
    cinema_soup = fetch_soup(CINEMA_URL)

    film_text = " ".join(film_soup.get_text(" ", strip=True).split()).lower()
    cinema_text = " ".join(cinema_soup.get_text(" ", strip=True).split()).lower()

    not_yet_showing = "this movie is not yet showing in cinemas" in film_text
    has_doomsday_in_cinema = "avengers" in cinema_text and "doomsday" in cinema_text

    # Check if any link points toward ticketing / session checkout
    booking_links = []
    for a in film_soup.find_all("a", href=True):
        href = a["href"].lower()
        label = " ".join(a.get_text(" ", strip=True).split()).lower()
        if any(k in href or k in label for k in ["ticket", "billet", "book", "session", "seance"]):
            booking_links.append(a["href"])

    schedule_available = (not not_yet_showing) or has_doomsday_in_cinema
    booking_available = len(booking_links) > 0

    changed = False

    if schedule_available and not state["schedule_notified"]:
        send_telegram(
            "🎬 Avengers : Doomsday schedule/listing update detected on Pathé Tunisia!\n"
            f"Film page: {FILM_URL}\n"
            f"Azur City: {CINEMA_URL}"
        )
        state["schedule_notified"] = True
        changed = True

    if booking_available and not state["booking_notified"]:
        send_telegram(
            "🎟️ Avengers : Doomsday booking/ticket links detected on Pathé Tunisia!\n"
            f"Film page: {FILM_URL}\n"
            f"Azur City: {CINEMA_URL}"
        )
        state["booking_notified"] = True
        changed = True

    if changed:
        save_state(state)


if __name__ == "__main__":
    main()
