import json
import os
from curl_cffi import requests
from bs4 import BeautifulSoup

FILM_URL = "https://www.pathe.tn/en/films/avengers-doomsday-55390"
CINEMA_URL = "https://www.pathe.tn/en/cinemas/cinema-pathe-azur-city"
STATE_FILE = "state.json"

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


def fetch_soup(url: str) -> BeautifulSoup:
    resp = requests.get(url, impersonate="chrome", timeout=20)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")
