"""Odczyt jednej puli SOL/USDC na żądanie.

Adres puli Orca SOL/USDC zweryfikowany 2026-12-03 w CoinGecko on-chain
(`GET /onchain/networks/solana/pools/{address}`, `data.type` = `pool`).
Mint SOL i mint USDC są tokenami tej puli. Ten sam endpoint dla mintu SOL
zwraca HTTP 404, więc do ścieżki puli nie trafia adres tokena.

Pobranie idzie tylko z zakładki, z krótką pamięcią podręczną. Nie wchodzi
w takt stanowiska ani w odświeżanie reszty panelu. Brak portfela i brak zleceń.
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

from stanowisko import ATRYBUCJA_COINGECKO, baza_coingecko, naglowek_coingecko

PULA_SOL_USDC = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SIEC = "solana"
PAMIEC_S = 15.0
TIMEOUT_S = 5.0
ATRYBUCJA = ATRYBUCJA_COINGECKO

_lock = threading.Lock()
_pamiec: dict = {"wynik": None, "do": 0.0}


def wyczysc_pamiec() -> None:
    with _lock:
        _pamiec["wynik"] = None
        _pamiec["do"] = 0.0


def _klucz() -> str:
    return os.environ.get("COINGECKO_API_KEY", "").strip()


def _bez_sekretu(tekst: str) -> str:
    sekret = _klucz()
    if not sekret:
        return tekst
    return tekst.replace(sekret, "[redacted]")


def url_puli(baza: str | None = None) -> str:
    if PULA_SOL_USDC in (SOL_MINT, USDC_MINT):
        raise RuntimeError("adres puli nie może być adresem tokena")
    korzen = (baza or baza_coingecko()).rstrip("/")
    return (
        f"{korzen}/onchain/networks/{SIEC}/pools/{PULA_SOL_USDC}"
        "?include=base_token,quote_token,dex"
    )


def _liczba_nieujemna(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        tekst = value.strip()
        if not tekst:
            return None
        value = tekst
    try:
        liczba = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(liczba) or liczba < 0:
        return None
    return liczba


def _calkowita_nieujemna(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        liczba = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        liczba = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        liczba = int(value.strip())
    else:
        return None
    if liczba < 0:
        return None
    return liczba


def _stan_transakcji(liczba: int | None) -> str:
    if liczba is None:
        return "brak"
    if liczba == 0:
        return "zero"
    return "liczba"


def _adres_tokenu(payload: dict, relacja: str) -> str | None:
    data = payload.get("data")
    if not isinstance(data, dict):
        return None
    relationships = data.get("relationships")
    if not isinstance(relationships, dict):
        return None
    wskazanie = relationships.get(relacja)
    if not isinstance(wskazanie, dict):
        return None
    rekord = wskazanie.get("data")
    if not isinstance(rekord, dict):
        return None
    ident = rekord.get("id")
    if not isinstance(ident, str) or not ident:
        return None
    included = payload.get("included")
    if not isinstance(included, list):
        return None
    for item in included:
        if not isinstance(item, dict) or item.get("type") != "token" or item.get("id") != ident:
            continue
        attributes = item.get("attributes")
        if not isinstance(attributes, dict):
            return None
        adres = attributes.get("address")
        if isinstance(adres, str) and adres:
            return adres
        return None
    return None


def _nazwa_dex(payload: dict) -> str | None:
    included = payload.get("included")
    if not isinstance(included, list):
        return None
    for item in included:
        if not isinstance(item, dict) or item.get("type") != "dex":
            continue
        attributes = item.get("attributes")
        if not isinstance(attributes, dict):
            return None
        nazwa = attributes.get("name")
        if isinstance(nazwa, str) and nazwa.strip():
            return nazwa.strip()
        return None
    return None


def _transakcje_24h(attributes: dict) -> int | None:
    transakcje = attributes.get("transactions")
    if not isinstance(transakcje, dict) or "h24" not in transakcje:
        return None
    h24 = transakcje.get("h24")
    if not isinstance(h24, dict) or "buys" not in h24 or "sells" not in h24:
        return None
    kupna = _calkowita_nieujemna(h24.get("buys"))
    sprzedaze = _calkowita_nieujemna(h24.get("sells"))
    if kupna is None or sprzedaze is None:
        return None
    return kupna + sprzedaze


def parsuj_pule(payload: dict) -> dict:
    """Wyciąga cenę SOL, płynność, wolumen i liczbę transakcji z odpowiedzi puli."""
    if not isinstance(payload, dict):
        raise ValueError("nie_pula")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("type") != "pool":
        raise ValueError("nie_pula")
    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        raise ValueError("nie_pula")
    adres = attributes.get("address")
    if adres != PULA_SOL_USDC or adres in (SOL_MINT, USDC_MINT):
        raise ValueError("nie_pula")
    bazowy = _adres_tokenu(payload, "base_token")
    kwotowany = _adres_tokenu(payload, "quote_token")
    para = {bazowy, kwotowany}
    if para != {SOL_MINT, USDC_MINT}:
        raise ValueError("brak_pary")
    if bazowy == SOL_MINT:
        cena = _liczba_nieujemna(attributes.get("base_token_price_usd"))
    else:
        cena = _liczba_nieujemna(attributes.get("quote_token_price_usd"))
    wolumen = attributes.get("volume_usd")
    if isinstance(wolumen, dict) and "h24" in wolumen:
        wolumen_24h = _liczba_nieujemna(wolumen.get("h24"))
    else:
        wolumen_24h = None
    transakcje = _transakcje_24h(attributes)
    return {
        "dex": _nazwa_dex(payload),
        "cena_sol_usd": cena,
        "plynnosc_usd": _liczba_nieujemna(attributes.get("reserve_in_usd")),
        "wolumen_24h_usd": wolumen_24h,
        "transakcje_24h": transakcje,
        "transakcje_24h_stan": _stan_transakcji(transakcje),
    }


def _szkielet(czas: datetime, blad: str, http: int | None = None) -> dict:
    return {
        "dry_run": True,
        "wyslano_on_chain": "nie",
        "rodzaj": "pool",
        "adres_puli": PULA_SOL_USDC,
        "siec": SIEC,
        "para": "SOL/USDC",
        "dex": None,
        "token_sol": SOL_MINT,
        "token_usdc": USDC_MINT,
        "cena_sol_usd": None,
        "plynnosc_usd": None,
        "wolumen_24h_usd": None,
        "transakcje_24h": None,
        "transakcje_24h_stan": "brak",
        "czas_pobrania_utc": czas.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "atrybucja": ATRYBUCJA,
        "z_cache": False,
        "pamiec_s": PAMIEC_S,
        "blad": _bez_sekretu(blad),
        "http": http,
    }


def _pobierz(czas: datetime, otwieracz) -> dict:
    if not _klucz():
        return _szkielet(czas, "niedostępne")
    url = url_puli()
    naglowki = {naglowek_coingecko(): _klucz()}
    try:
        kod, tresc = otwieracz(url, TIMEOUT_S, naglowki)
    except (URLError, TimeoutError, OSError):
        return _szkielet(czas, "błąd API")
    except Exception as exc:
        return _szkielet(czas, _bez_sekretu(f"błąd API: {exc}"))
    if not isinstance(kod, int):
        return _szkielet(czas, "błąd API")
    if kod != 200:
        return _szkielet(czas, f"błąd API (HTTP {kod})", http=kod)
    try:
        payload = json.loads(tresc.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, AttributeError):
        return _szkielet(czas, "błąd API", http=kod)
    try:
        sparsowane = parsuj_pule(payload)
    except ValueError as exc:
        powod = str(exc)
        if powod == "brak_pary":
            return _szkielet(czas, "brak potwierdzenia pary SOL/USDC", http=kod)
        return _szkielet(czas, "odpowiedź nie jest pulą SOL/USDC", http=kod)
    wynik = _szkielet(czas, "")
    wynik.update(sparsowane)
    wynik["http"] = kod
    wynik["rodzaj"] = "pool"
    return wynik


def _odczyt(*, teraz: float | None, czas: datetime | None, otwieracz) -> dict:
    moment = time.monotonic() if teraz is None else float(teraz)
    znacznik = czas if isinstance(czas, datetime) else datetime.now(timezone.utc)
    zapis = _pamiec.get("wynik")
    if isinstance(zapis, dict) and moment < float(_pamiec.get("do") or 0.0):
        kopia = dict(zapis)
        kopia["z_cache"] = True
        kopia["pamiec_s"] = PAMIEC_S
        return kopia
    wynik = _pobierz(znacznik, otwieracz or _pobierz_siec)
    wynik["z_cache"] = False
    wynik["pamiec_s"] = PAMIEC_S
    if not wynik.get("blad"):
        _pamiec["wynik"] = dict(wynik)
        _pamiec["do"] = moment + PAMIEC_S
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
