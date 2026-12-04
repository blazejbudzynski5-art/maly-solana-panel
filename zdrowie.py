"""GET /health: wiek cen, świeżość i ostatni błąd. Bez sekretów."""

from __future__ import annotations

import math
import time

import stanowisko
from cenzura import krotki_blad, sekrety


ZRODLA = ("Jupiter", "Binance", "OKX", "Kraken", "CoinGecko")


def _prog_zrodla(nazwa: str) -> float | None:
    if nazwa == "CoinGecko":
        try:
            return float(stanowisko.interwal_coingecko())
        except ValueError:
            return None
    return float(stanowisko.SWIEZOSC_S)


def _wiek(zrodlo: dict, teraz: float) -> float | None:
    cena = zrodlo.get("cena")
    if not stanowisko._cena_ok(cena):
        return None
    pobrano = zrodlo.get("pobrano")
    if not isinstance(pobrano, (int, float)) or isinstance(pobrano, bool):
        return None
    if not math.isfinite(pobrano):
        return None
    wiek = teraz - float(pobrano)
    if not math.isfinite(wiek):
        return None
    return round(max(0.0, wiek), 3)


def _wiersz(nazwa: str, zrodlo: dict | None, teraz: float, zakazane: list[str]) -> dict:
    prog = _prog_zrodla(nazwa)
    if zrodlo is None:
        return {
            "nazwa": nazwa,
            "wiek_s": None,
            "swieze": False,
            "prog_s": prog,
            "ostatni_blad": "brak danych",
        }
    swieza = False
    if prog is not None:
        swieza, _ = stanowisko._do_sygnalu(zrodlo, teraz, prog)
    blad = zrodlo.get("blad") or ""
    if not blad and nazwa == "CoinGecko" and prog is None:
        blad = "niepoprawny interwał CoinGecko"
    return {
        "nazwa": nazwa,
        "wiek_s": _wiek(zrodlo, teraz),
        "swieze": bool(swieza),
        "prog_s": prog,
        "ostatni_blad": krotki_blad(blad, zakazane) if blad else "",
    }


def widok_zdrowia(czas_dzialania_s: float, teraz: float | None = None) -> dict:
    """Wiek ostatniej poprawnej ceny, świeżość i krótki błąd. Bez env i tokenów."""
    if (
        isinstance(czas_dzialania_s, bool)
        or not isinstance(czas_dzialania_s, (int, float))
        or not math.isfinite(czas_dzialania_s)
        or czas_dzialania_s < 0
    ):
        czas = 0.0
    else:
        czas = round(float(czas_dzialania_s), 3)
    moment = time.monotonic() if teraz is None else teraz
    zakazane = sekrety()
    with stanowisko._lock:
        kopie = {nazwa: dict(stanowisko._cache.get(nazwa) or {}) for nazwa in ZRODLA}
        puste = {nazwa: nazwa not in stanowisko._cache for nazwa in ZRODLA}
    return {
        "czas_dzialania_s": czas,
        "zrodla": [
            _wiersz(nazwa, None if puste[nazwa] else kopie[nazwa], moment, zakazane)
            for nazwa in ZRODLA
        ],
    }
