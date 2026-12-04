"""Usuwa sekrety z tekstów pokazywanych przez panel.

Czyta wartości tylko po to, żeby je wyciąć. Samych wartości nie zwraca.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote


_FRAGMENTY = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "CHAT_ID")


def _dopisz(wynik: list[str], wartosc: str) -> None:
    tekst = str(wartosc).strip().strip('"').strip("'")
    if len(tekst) < 8 or tekst in wynik:
        return
    wynik.append(tekst)
    zakodowany = quote(tekst, safe="")
    if zakodowany != tekst and zakodowany not in wynik:
        wynik.append(zakodowany)


def _z_pliku_telegram() -> list[str]:
    surowe = os.environ.get("PANEL_TELEGRAM_ENV")
    if surowe is not None and surowe.strip():
        sciezka = Path(surowe.strip()).expanduser()
    else:
        try:
            from network_alert import TELEGRAM_ENV
        except Exception:
            return []
        sciezka = TELEGRAM_ENV
    try:
        linie = sciezka.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    znalezione: list[str] = []
    for raw in linie:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        klucz, wartosc = line.split("=", 1)
        nazwa = klucz.strip().upper()
        if any(fragment in nazwa for fragment in _FRAGMENTY):
            _dopisz(znalezione, wartosc)
    return znalezione


def sekrety() -> list[str]:
    wynik: list[str] = []
    for nazwa, wartosc in os.environ.items():
        upper = nazwa.upper()
        if any(fragment in upper for fragment in _FRAGMENTY):
            _dopisz(wynik, wartosc)
    for wartosc in _z_pliku_telegram():
        _dopisz(wynik, wartosc)
    return wynik


def cenzuruj_tekst(tekst: str, zakazane: list[str] | None = None) -> str:
    czysty = str(tekst)
    for sekret in zakazane if zakazane is not None else sekrety():
        if sekret and sekret in czysty:
            czysty = czysty.replace(sekret, "[redacted]")
    return czysty


def krotki_blad(tekst: str, zakazane: list[str] | None = None, limit: int = 160) -> str:
    czysty = " ".join(cenzuruj_tekst(tekst, zakazane).split())
    if len(czysty) <= limit:
        return czysty
    return czysty[: limit - 1] + "…"
