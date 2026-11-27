"""Alerty Telegram przy awarii sieci (OK <-> AWARIA).

Token i chat id: plik telegram.env poza repozytorium.
Domyślnie /home/maly/trading-bots/solana-scanner/telegram.env
(nadpisanie: PANEL_TELEGRAM_ENV).
Token nigdy nie jest logowany ani zapisywany w kodzie.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


def _from_env(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


TELEGRAM_ENV = Path(
    _from_env(
        "PANEL_TELEGRAM_ENV",
        "/home/maly/trading-bots/solana-scanner/telegram.env",
    )
)
STAN_PLIK = Path.home() / "maly-solana-panel/historia/alert_sieci.json"
WARSAW = ZoneInfo("Europe/Warsaw")
AWARIA_TRWA_PO_S = 120

_lock = threading.Lock()


def _stan_sieci(dane: dict) -> str:
    dziala = (
        dane.get("dns") == "OK"
        and dane.get("api") == "OK"
        and dane.get("http") == 200
    )
    return "OK" if dziala else "AWARIA"


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _fmt_warsaw(dt: datetime) -> str:
    return dt.astimezone(WARSAW).strftime("%H:%M:%S")


def _load_telegram_env() -> tuple[str, str]:
    values: dict[str, str] = {}
    with TELEGRAM_ENV.open("r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            values[key.strip()] = val.strip().strip('"').strip("'")
    token = (values.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (values.get("TELEGRAM_CHAT_ID") or "").strip()
    return token, chat_id


def _send_telegram(text: str) -> bool:
    try:
        token, chat_id = _load_telegram_env()
    except OSError:
        return False
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps(
        {"chat_id": chat_id, "text": text},
        ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "MalyPanel/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            return response.status == 200
    except (HTTPError, URLError, TimeoutError, OSError):
        return False


def _wczytaj_stan() -> dict:
    if not STAN_PLIK.is_file():
        return {}
    try:
        data = json.loads(STAN_PLIK.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _zapisz_stan(state: dict) -> None:
    STAN_PLIK.parent.mkdir(parents=True, exist_ok=True)
    STAN_PLIK.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def obsluz_alert_sieci(dane: dict) -> None:
    """Reaguje na zmiany stanu sieci: pamięta awarię, wysyła alerty."""
    with _lock:
        stan = _stan_sieci(dane)
        state = _wczytaj_stan()
        poprzedni = state.get("ostatni_stan")
        teraz = datetime.now(timezone.utc)
        blad = (dane.get("blad") or state.get("blad") or "brak")

        if poprzedni is None:
            nowy = {"ostatni_stan": stan}
            if stan == "AWARIA":
                nowy["awaria_od"] = teraz.isoformat(timespec="seconds")
                nowy["blad"] = dane.get("blad") or "brak"
                nowy["wyslano_trwa"] = False
            _zapisz_stan(nowy)
            return

        if poprzedni == "OK" and stan == "AWARIA":
            _zapisz_stan({
                "ostatni_stan": "AWARIA",
                "awaria_od": teraz.isoformat(timespec="seconds"),
                "blad": dane.get("blad") or "brak",
                "wyslano_trwa": False,
            })
            return

        if poprzedni == "AWARIA" and stan == "AWARIA":
            if state.get("wyslano_trwa"):
                return
            awaria_od = _parse_iso(state.get("awaria_od"))
            if awaria_od is None:
                return
            if (teraz - awaria_od).total_seconds() <= AWARIA_TRWA_PO_S:
                return
            msg = (
                f"⚠️ MALY panel: awaria sieci trwa od {_fmt_warsaw(awaria_od)}, "
                f"błąd: {blad}"
            )
            if _send_telegram(msg):
                state["wyslano_trwa"] = True
                state["blad"] = blad
                _zapisz_stan(state)
            return

        if poprzedni == "AWARIA" and stan == "OK":
            awaria_od = _parse_iso(state.get("awaria_od")) or teraz
            sekundy = max(0, int((teraz - awaria_od).total_seconds()))
            msg = (
                f"⚠️ MALY panel: awaria sieci od {_fmt_warsaw(awaria_od)} "
                f"do {_fmt_warsaw(teraz)} (czas trwania {sekundy} s), "
                f"błąd: {blad}"
            )
            if _send_telegram(msg):
                _zapisz_stan({"ostatni_stan": "OK"})
            return
