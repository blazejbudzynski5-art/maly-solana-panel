"""Wykres OHLCV SOL z puli Orca na Solanie.

Jedno żądanie CoinGecko Onchain, poza taktem ceny:
GET /onchain/networks/solana/pools/{adres}/ohlcv/minute?aggregate=5&limit=48
&currency=usd&token=base

Pamięć trwa co najmniej 600 s, także gdy COINGECKO_INTERWAL_S jest krótszy.
Nie wchodzi w licznik żądań cyklu ceny. Brak klucza nie woła sieci.
Awaria zostawia ostatnie poprawne świece. Klucz idzie tylko w nagłówku.
"""

from __future__ import annotations

import json
import math
import os
import ssl
import threading
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from stanowisko import (
    ATRYBUCJA_COINGECKO,
    SOL_MINT,
    baza_coingecko,
    interwal_coingecko,
    naglowek_coingecko,
    tryb_coingecko,
)
from zaufanie_ceny import PULA_SOL_USDC, USDC_MINT

PULA = PULA_SOL_USDC
SIEC = "solana"
AGREGACJA = 5
LIMIT = 48
PAMIEC_MIN_S = 600.0
PROBA_PO_BLEZIE_S = 60.0
TIMEOUT_S = 5.0
ATRYBUCJA = ATRYBUCJA_COINGECKO

_lock = threading.Lock()
_pamiec: dict = {"wynik": None, "do": 0.0, "proba_po": 0.0, "blad": ""}


def wyczysc_pamiec() -> None:
    with _lock:
        _pamiec["wynik"] = None
        _pamiec["do"] = 0.0
        _pamiec["proba_po"] = 0.0
        _pamiec["blad"] = ""


def pamiec_s() -> float:
    """Co najmniej 10 minut. Krótszy takt ceny nie przyspiesza wykresu."""
    try:
        interwal = float(interwal_coingecko())
    except (TypeError, ValueError):
        return PAMIEC_MIN_S
    if not math.isfinite(interwal) or interwal <= 0:
        return PAMIEC_MIN_S
    return max(interwal, PAMIEC_MIN_S)


def _klucz() -> str:
    return os.environ.get("COINGECKO_API_KEY", "").strip()


def _bez_sekretu(tekst: str) -> str:
    sekret = _klucz()
    if not sekret:
        return tekst
    return tekst.replace(sekret, "[redacted]")


def url_ohlcv(baza: str | None = None) -> str:
    korzen = (baza or baza_coingecko()).rstrip("/")
    return (
        f"{korzen}/onchain/networks/{SIEC}/pools/{PULA}/ohlcv/minute"
        f"?aggregate={AGREGACJA}&limit={LIMIT}&currency=usd&token=base"
    )


def _liczba(value, *, dodatnia: bool) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        liczba = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(liczba):
        return None
    if dodatnia and liczba <= 0:
        return None
    if not dodatnia and liczba < 0:
        return None
    return liczba


def _czas(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        liczba = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        liczba = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        liczba = int(value.strip())
    else:
        return None
    if liczba <= 0:
        return None
    return liczba


def _swieca(item) -> dict | None:
    if not isinstance(item, (list, tuple)) or len(item) < 6:
        return None
    otwarcie = _liczba(item[1], dodatnia=True)
    szczyt = _liczba(item[2], dodatnia=True)
    dolek = _liczba(item[3], dodatnia=True)
    zamkniecie = _liczba(item[4], dodatnia=True)
    wolumen = _liczba(item[5], dodatnia=False)
    znacznik = _czas(item[0])
    if None in (otwarcie, szczyt, dolek, zamkniecie, wolumen, znacznik):
        return None
    if szczyt < dolek:
        return None
    return {
        "t": znacznik,
        "o": otwarcie,
        "h": szczyt,
        "l": dolek,
        "c": zamkniecie,
        "v": wolumen,
    }


def _zmiana(swiece: list[dict]) -> float | None:
    if len(swiece) < 2:
        return None
    pierwsza = swiece[0]["c"]
    ostatnia = swiece[-1]["c"]
    if pierwsza <= 0:
        return None
    zmiana = (ostatnia - pierwsza) / pierwsza
    if not math.isfinite(zmiana):
        return None
    return zmiana


def parsuj_ohlcv(payload: dict) -> dict:
    """Świece od najstarszej. Wymaga potwierdzenia, że base to mint SOL."""
    if not isinstance(payload, dict):
        raise ValueError("nie_wykres")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("type") != "ohlcv_request_response":
        raise ValueError("nie_wykres")
    attributes = data.get("attributes")
    if not isinstance(attributes, dict) or not isinstance(attributes.get("ohlcv_list"), list):
        raise ValueError("nie_wykres")
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("nie_sol")
    base = meta.get("base")
    if not isinstance(base, dict) or base.get("address") != SOL_MINT:
        raise ValueError("nie_sol")
    swiece = []
    for item in attributes["ohlcv_list"]:
        swieca = _swieca(item)
        if swieca is not None:
            swiece.append(swieca)
    unikalne: dict[int, dict] = {}
    for swieca in swiece:
        unikalne[swieca["t"]] = swieca
    uporzadkowane = [unikalne[znacznik] for znacznik in sorted(unikalne)]
    if len(uporzadkowane) > LIMIT:
        uporzadkowane = uporzadkowane[-LIMIT:]
    if len(uporzadkowane) < 2:
        raise ValueError("za_malo")
    return {
        "swiece": uporzadkowane,
        "zmiana_okna": _zmiana(uporzadkowane),
        "min_okna": min(item["l"] for item in uporzadkowane),
        "max_okna": max(item["h"] for item in uporzadkowane),
        "ostatnia": uporzadkowane[-1]["c"],
    }


def _znacznik(czas: datetime) -> str:
    return czas.astimezone(timezone.utc).isoformat(timespec="seconds")


def _szkielet(czas: datetime, blad: str, http: int | None = None) -> dict:
    return {
        "dry_run": True,
        "wyslano_on_chain": "nie",
        "atrybucja": ATRYBUCJA,
        "zrodlo": "CoinGecko Onchain OHLCV",
        "siec": SIEC,
        "para": "SOL/USDC",
        "dex": "Orca",
        "adres_puli": PULA,
        "token_sol": SOL_MINT,
        "token_usdc": USDC_MINT,
        "interwal": "5 min",
        "limit": LIMIT,
        "pamiec_s": pamiec_s(),
        "z_cache": False,
        "nieaktualne": False,
        "tryb": tryb_coingecko(),
        "czas_pobrania_utc": _znacznik(czas),
        "blad": _bez_sekretu(blad),
        "http": http,
        "swiece": [],
        "zmiana_okna": None,
        "min_okna": None,
        "max_okna": None,
        "ostatnia": None,
    }


def _kopia(zapis: dict, z_cache: bool) -> dict:
    kopia = dict(zapis)
    kopia["swiece"] = [dict(item) for item in zapis.get("swiece") or []]
    kopia["z_cache"] = z_cache
    kopia["pamiec_s"] = pamiec_s()
    return kopia


def _pobierz(czas: datetime, otwieracz) -> dict:
    if not _klucz():
        return _szkielet(czas, "niedostępne")
    naglowki = {naglowek_coingecko(): _klucz()}
    try:
        kod, tresc = otwieracz(url_ohlcv(), TIMEOUT_S, naglowki)
    except (URLError, TimeoutError, OSError):
        return _szkielet(czas, "błąd API")
    except Exception as exc:
        return _szkielet(czas, _bez_sekretu(f"błąd API: {exc}"))
    if not isinstance(kod, int) or kod != 200:
        http = kod if isinstance(kod, int) else None
        tekst = "błąd API" if http is None else f"błąd API (HTTP {http})"
        return _szkielet(czas, tekst, http=http)
    try:
        payload = json.loads(tresc.decode("utf-8"))
        sparsowane = parsuj_ohlcv(payload)
    except (UnicodeError, json.JSONDecodeError, AttributeError, ValueError):
        return _szkielet(czas, "odpowiedź nie jest wykresem SOL", http=kod)
    wynik = _szkielet(czas, "")
    wynik.update(sparsowane)
    wynik["http"] = kod
    wynik["blad"] = ""
    return wynik


def _z_poprzednich(zapis: dict, czas: datetime, blad: str, http: int | None) -> dict:
    kopia = _kopia(zapis, False)
    kopia["blad"] = _bez_sekretu(blad)
    kopia["nieaktualne"] = True
    kopia["http"] = http
    kopia["czas_pobrania_utc"] = zapis.get("czas_pobrania_utc") or _znacznik(czas)
    return kopia


def _odczyt(*, teraz: float | None, czas: datetime | None, otwieracz) -> dict:
    moment = time.monotonic() if teraz is None else float(teraz)
    znacznik = czas if isinstance(czas, datetime) else datetime.now(timezone.utc)
    tryb = tryb_coingecko()
    zapis = _pamiec.get("wynik")
    swiezy = (
        isinstance(zapis, dict)
        and zapis.get("tryb") == tryb
        and moment < float(_pamiec.get("do") or 0.0)
    )
    if swiezy:
        return _kopia(zapis, True)
    if moment < float(_pamiec.get("proba_po") or 0.0):
        if isinstance(zapis, dict) and zapis.get("swiece") and zapis.get("tryb") == tryb:
            return _z_poprzednich(zapis, znacznik, _pamiec.get("blad") or "błąd API", None)
        return _szkielet(znacznik, _pamiec.get("blad") or "błąd API")
    wynik = _pobierz(znacznik, otwieracz or _pobierz_siec)
    if wynik.get("blad") == "niedostępne":
        return wynik
    if wynik.get("swiece") and not wynik.get("blad"):
        _pamiec["wynik"] = _kopia(wynik, False)
        _pamiec["do"] = moment + pamiec_s()
        _pamiec["proba_po"] = 0.0
        _pamiec["blad"] = ""
        wynik["nieaktualne"] = False
        return wynik
    blad = wynik.get("blad") or "błąd API"
    _pamiec["blad"] = blad
    _pamiec["proba_po"] = moment + PROBA_PO_BLEZIE_S
    if isinstance(zapis, dict) and zapis.get("swiece") and zapis.get("tryb") == tryb:
        return _z_poprzednich(zapis, znacznik, blad, wynik.get("http"))
    wynik["nieaktualne"] = True
    return wynik


def odczyt(*, teraz: float | None = None, czas: datetime | None = None, otwieracz=None) -> dict:
    """Jedno pobranie albo świeży wpis z pamięci. Nie woła sieci przy braku klucza."""
    with _lock:
        return _odczyt(teraz=teraz, czas=czas, otwieracz=otwieracz)


def _pobierz_siec(url: str, timeout: float, naglowki: dict) -> tuple[int, bytes]:
    zadanie = Request(
        url,
        method="GET",
        headers={
            "Accept": "application/json",
            "User-Agent": "MalyPanel/1.0",
        },
    )
    for nazwa, wartosc in naglowki.items():
        if wartosc:
            zadanie.add_unredirected_header(str(nazwa), str(wartosc))
    opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(zadanie, timeout=timeout) as odpowiedz:
            kod = getattr(odpowiedz, "status", None) or odpowiedz.getcode()
            return int(kod), odpowiedz.read(1_000_000)
    except HTTPError as exc:
        tresc = exc.read(1_000_000) if exc.fp is not None else b""
        return int(exc.code), tresc
