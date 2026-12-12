"""Stanowisko transakcyjne panelu MALY SOLANA.

Osiem agentów porównuje cenę SOL i ocenia monety. Validator sprawdza
poprawność, błędy i świeżość czterech cen używanych do decyzji SOL.
Risk Engine spina Shield i Tripwire: wyłącznie KUP albo SPRZEDAJ,
35% kapitału, poślizg 1,5%, stop-loss −5%. ExecutionTrader wykonuje
zatwierdzone KUP i SPRZEDAJ wyłącznie na osobnym portfelu
symulacyjnym. Portfolio Manager trzyma gotówkę, SOL i wynik.
Scout porządkuje kandydatów z ocen już obecnych w panelu, bez HTTP
i bez zleceń. Sniper wskazuje okazję SOL według obecnej strategii
i oddaje decyzję tej samej ścieżce Trigger → Conductor → zapis →
ExecutionTrader. Nie otwiera drugiej pętli sygnałów ani równoległego
wykonania. Każda decyzja ląduje w dzienniku z uzasadnieniem.

Quant Candle analizuje zamknięte świece SOL/USD z publicznego REST
OHLC Krakena (interwał 5 min). To nie są świece puli DEX. Pobranie
idzie osobnym połączeniem, najwyżej raz na 60 s, poza porównaniem
cen. Analiza nie składa zleceń i nie zmienia strategii.

Strategy Researcher bada historię tych zamkniętych świec (formacje
doji, młot, objęcie oraz oznaczenia star, inside, outside) i osobno
zgłasza brak historii zsynchronizowanych
kwotowań do testu strategii luk. Liczy po aktualizacji świec, poza
pętlą 400 ms. Nie składa zleceń, nie zmienia parametrów i nie steruje
Sniperem.

RSI + EMA200 jest osobnym badaniem tych samych zamkniętych świec.
Nie pobiera ich drugi raz. Sygnał jest na zamknięciu, wejście na
następnym otwarciu, a SL/TP od ceny wykonania. Nie steruje Sniperem,
strategią luk ani portfelem ExecutionTrader.

On-chain Solana czyta publiczny JSON-RPC: potwierdzony slot i czas
jego bloku. Najwyżej dwa żądania na cykl, nie częściej niż co 60 s,
z limitem czasu i bez ponowień. Poza porównaniem cen i poza świecami.
Kontekst pul SOL pochodzi z już dostępnej pamięci. To kontekst
analityczny: bez nowej zgody i bez nowej blokady handlu.

Wypłata środków jest zablokowana w kodzie: nie ma funkcji, która
przenosi środki, a żądanie wypłaty dostaje status ZAKAZANA.
Panel nie podpisuje i nie wysyła transakcji on-chain.

CoinGecko jest źródłem tylko do odczytu. Cena SOL pochodzi z pul DEX
na Solanie. Klucz zostaje w COINGECKO_API_KEY i w nagłówku HTTP.
Pobranie ma własny takt i nie wchodzi w porównanie co 400 ms.
COINGECKO_DEMO wybiera bazę i nagłówek. Domyślnie Analyst idzie co 1,5 s
i wchodzi do mediany, a Demo co 600 s zostaje ceną referencyjną.
COINGECKO_INTERWAL_S i COINGECKO_REFERENCYJNA rozdzielają te ustawienia.
"""

from __future__ import annotations

import csv
from collections import deque
import fcntl
import http.client
import inspect
import io
import json
import logging
import math
import os
import socket
import ssl
import tempfile
import threading
import time
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from statistics import median
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import HTTPHandler, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from quant_candle import (
    URL_KRAKEN_OHLC,
    analizuj_swiece,
    pusty_widok,
    stan_agenta,
    widok_bledu_pobrania,
    zamkniete_z_payload,
)
import strategy_researcher
import rsi_ema
import onchain_solana
from widok_zrodel import pola_widoku


INTERWAL_S = 0.4
# Pomiar przed rozdzieleniem: Jupiter, OKX i Kraken wracały szybciej niż 400 ms,
# więc kolejne HTTP szło co 400 ms (około 2,5 zapytania/s na źródło). Binance
# trwało około 600 ms, więc wychodziło około 1,5 zapytania/s. Porównanie zostaje
# co 400 ms i nie czeka na sieć. Pobieranie HTTP ma własny takt.
INTERWAL_POBRANIA_S = 1.0
# 0,9 s ucina data-api.binance.vision: z dalszej sieci sam TLS i odpowiedź
# trwają dłużej, a api.binance.com zwraca HTTP 451 i nie podaje ceny.
# Laptop, 12/12 zapytań OK: jedna odpowiedź OKX trwała 1,420 s, Kraken
# maksymalnie 0,550 s. OKX dostaje ten sam limit co Binance. Kraken zostaje
# przy 0,9 s. Próg świeżości zostaje 2,5 s. Każde źródło ma jeden deadline.
# Binance, trzy pary HTTP 200: nowe połączenie 1,151 / 1,314 / 1,255 s,
# to samo połączenie ponownie 0,319 / 0,330 / 0,321 s.
# Kraken, trzy pary HTTP 200 i error=[]: nowe 0,297 / 0,301 / 0,502 s,
# ponownie użyte 0,071 / 0,097 / 0,073 s. Binance, Kraken i Jupiter trzymają
# po jednym połączeniu na host. Każde żądanie HTTP Krakena — zwykłe, ponowione
# i ponowienie — jest sprawdzane i zapisywane tuż przed wysłaniem, po TCP/TLS.
# Odstęp to 1 s, a czekanie wchodzi w deadline 0,9 s. Następne pobranie
# jest ustawiane od startu cyklu, a odstęp HTTP od chwili wysłania, więc
# start bywa wcześniejszy niż dozwolony moment wysłania i to czekanie
# zużywa ten sam deadline. KRAKEN_DEADLINE_S=1.2 włącza tylko wariant
# testowy Krakena. Domyślne zostaje 0,9 s. Żądanie, które się nie
# mieści, idzie w następnym cyklu; zdrowe połączenie zostaje.
# Jupiter, trzy pary HTTP 200: nowe 0,058 / 0,055 / 0,056 s, ponownie użyte
# 0,011 / 0,009 / 0,009 s. Deadline zostaje 0,9 s. Między faktycznymi
# wysłaniami HTTP, już po TCP/TLS, zostaje co najmniej 2,0 s, także na
# zachowanym połączeniu. Czekanie wchodzi w ten deadline. Gdy się nie mieści,
# żądanie jest odłożone, a zdrowe gniazdo oraz poprzednia cena zostają.
# x-ratelimit-reset to moment, w którym zwalnia się jeden slot, nie koniec
# całego okna. Przy remaining ≥ 1 zostaje harmonogram 2 s: jeden wolny slot
# jeszcze można wysłać, a czekanie do resetu plus 1 s przekracza próg 2,5 s.
# Reset plus 1 s zostaje, gdy remaining ≤ 0. Po HTTP 429 zostaje Retry-After
# albo ten sam reset z zapasem. Zerwane połączenie nie wysyła drugiego
# żądania w tym samym pobraniu. OKX bez zmian.
TIMEOUT_POBRANIA_S = 0.9
TIMEOUT_BINANCE_S = 2.2
TIMEOUT_OKX_S = 2.2
LIMIT_ADRESU_S = 0.8
# getaddrinfo nie da się przerwać. Wiszące odpytanie zajmuje miejsce
# i nie wolno po timeoutcie odpalać kolejnego wątku bez końca.
LIMIT_DNS = 8
# Ostatnie próby pobrania cen. Pomiar czyta te same zapytania, bez dodatkowego HTTP.
# Bufor 500 nie jest podsumowaniem sesji: liczniki błędów od startu są osobno
# i trzymają stałą liczbę pól, bez listy wszystkich prób.
LIMIT_DIAGNOSTYKI = 500
# Keyless GET /price/v3: 0,5 zapytania/s, kubełek 5 zapytań na około 10 s.
# x-ratelimit-reset jest unixowym znacznikiem w pełnych sekundach: zwalnia się
# wtedy jeden najstarszy slot. Zapas 1 s dochodzi dopiero przy remaining ≤ 0
# albo po HTTP 429, bo przy remaining 1 czekanie do resetu plus 1 s starzeje
# cenę powyżej 2,5 s, choć budżet jeszcze pozwala wysłać ten slot co 2 s.
# Próg świeżości zostaje 2,5 s.
INTERWAL_JUPITER_S = 2.0
ZAPAS_OKNA_S = 1.0
MAX_UDZIAL = 0.35
MAX_POSLIZG = 0.015
STOP_LOSS = -0.05
PROG_LUKI = 0.004
OCENA_CO_S = 15.0
SWIEZOSC_S = 2.5
KAPITAL_DOMYSLNY = 1000.0
SOL_MINT = "So11111111111111111111111111111111111111112"
WYSLANO_ON_CHAIN = "nie"


def wykonanie_dozwolone() -> bool:
    """Paper fills and the order endpoint. Off unless PANEL_TRADING_EXECUTION is set.

    Public mode is read-only: no simulated fill and no order endpoint.
    1, true, yes, or on enables the paper path only. There is still no
    wallet, signature, on-chain send, or withdrawal.
    """
    raw = os.environ.get("PANEL_TRADING_EXECUTION", "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}
# Własny takt, poza pętlą 400 ms i poza pobieraniem Jupitera oraz giełd.
# Deadline jest osobny: nie zmienia 0,9 s ani 2,2 s.
# Plan Analyst zostaje przy 1,5 s. Plan Demo (COINGECKO_DEMO=1) ma 600 s,
# żeby pełny cykl — cena onchain i odniesienie simple/price — mieścił się
# w bezpłatnym limicie. COINGECKO_INTERWAL_S nadpisuje ten domyślny takt
# niezależnie od bazy. Po HTTP 429 dolną granicą czekania jest Retry-After.
INTERWAL_COINGECKO_S = 1.5
INTERWAL_COINGECKO_DEMO_S = 600.0
TIMEOUT_COINGECKO_S = 1.5
# Świece Kraken OHLC: osobny takt i osobne gniazdo. Nie wchodzi w 400 ms
# ani w limit 1 s tickera. Deadline nie zmienia 0,9 s tickera.
INTERWAL_POBRANIA_SWIEC_S = 60.0
TIMEOUT_OHLC_S = 2.2
# Sieć Solana: getSlot + getBlockTime. Osobny takt, poza 400 ms i poza OHLC.
INTERWAL_POBRANIA_ONCHAIN_S = onchain_solana.INTERWAL_S
TIMEOUT_ONCHAIN_S = onchain_solana.TIMEOUT_CYKLU_S
DNI_PROGNOZY_COINGECKO = 31
COINGECKO_PRO_BASE = "https://pro-api.coingecko.com/api/v3"
COINGECKO_DEMO_BASE = "https://api.coingecko.com/api/v3"
COINGECKO_NAGLOWEK_PRO = "x-cg-pro-api-key"
COINGECKO_NAGLOWEK_DEMO = "x-cg-demo-api-key"
ATRYBUCJA_COINGECKO = "Data by Coingecko API"
_dziennik_cg = logging.getLogger("maly.coingecko")
_cg_stan_logu = {"klucz": None}

ZAKAZANE_AKCJE = frozenset({
    "WYPLATA",
    "WYPŁATA",
    "WITHDRAW",
    "TRANSFER",
    "PRZELEW",
    "SEND",
    "DRAIN",
})
AKCJE_HANDLOWE = frozenset({"KUP", "SPRZEDAJ"})
WERDYKTY_DO_HANDLU = frozenset({"CZYSTO", "OSTRZEZENIE", "BAZOWY"})

POLA_DZIENNIKA = [
    "czas_utc",
    "moneta",
    "akcja",
    "udzial_kapitalu",
    "kwota_usd",
    "poslizg_max",
    "stop_loss",
    "status",
    "wyslano_on_chain",
    "uzasadnienie",
    "id_decyzji",
]
POLA_TOZSAMOSCI_DECYZJI = (
    "moneta",
    "akcja",
    "udzial_kapitalu",
    "kwota_usd",
    "poslizg_max",
    "stop_loss",
    "status",
    "wyslano_on_chain",
)
POLA_LICZBOWE_DECYZJI = frozenset({
    "udzial_kapitalu",
    "kwota_usd",
    "poslizg_max",
    "stop_loss",
})
WERSJA_PORTFELA = 1
POLA_PORTFELA = (
    "wersja",
    "gotowka_usd",
    "ilosc_sol",
    "cena_wejscia",
    "koszt_wejscia_usd",
    "zrealizowany_usd",
    "koszty_usd",
    "kapital_poczatkowy",
    "wykonane_id",
)

AGENCI = (
    "Radar",
    "Validator",
    "Shield",
    "Trigger",
    "Sniper",
    "Orca",
    "Tripwire",
    "Risk Engine",
    "Harvest",
    "ExecutionTrader",
    "Portfolio Manager",
    "Pulse",
    "Scout",
    "Quant Candle",
    "Strategy Researcher",
    "RSI + EMA200",
    "On-chain Solana",
    "Conductor",
)
# Cztery ceny decyzji SOL. CoinGecko jest obok nich i, gdy jest referencyjne,
# nie wchodzi do tej listy ani do powodu blokady.
ZRODLA_DECYZJI = ("Jupiter", "Binance", "OKX", "Kraken")

_JUPITER = (
    "https://lite-api.jup.ag/price/v3?ids=" + SOL_MINT
)
_BINANCE = (
    "https://data-api.binance.vision/api/v3/ticker/price?symbol=SOLUSDT",
    "https://api.binance.com/api/v3/ticker/price?symbol=SOLUSDT",
)
_OKX = "https://www.okx.com/api/v5/market/ticker?instId=SOL-USDT"
_KRAKEN = "https://api.kraken.com/0/public/Ticker?pair=SOLUSD"
_KRAKEN_OHLC = URL_KRAKEN_OHLC
_DEX = "https://api.dexscreener.com/latest/dex/tokens/"
_RUG = "https://api.rugcheck.xyz/v1/tokens/"
_RPC = "https://api.mainnet-beta.solana.com"

SPECYFIKACJE = (
    ("Jupiter", _JUPITER, "parsuj_jupiter"),
    ("Binance", _BINANCE, "parsuj_binance"),
    ("OKX", _OKX, "parsuj_okx"),
    ("Kraken", _KRAKEN, "parsuj_kraken"),
)

_lock = threading.RLock()
_portfel_lock = threading.RLock()
_stop = threading.Event()
_start_lock = threading.Lock()
_started = False
_threads: list[threading.Thread] = []
_pool: ThreadPoolExecutor | None = None
_inflight: set[str] = set()
_nastepne: dict[str, float] = {}
_udane_url: dict[str, str] = {}
_serie_429: dict[str, int] = {}
_cache: dict[str, dict] = {}
_cache_swiec: dict = {}
_historia_swiec: list[dict] = []
_cache_badacza: dict = {}
_cache_rsi: dict = {}
_cache_onchain: dict = {}
_ostatnie_pobranie_swiec: float | None = None
_ostatnie_pobranie_onchain: float | None = None
_liczniki = {
    "porownania": 0,
    "pobrania": 0,
    "jupiter_zapytania": 0,
    "jupiter_429": 0,
    "coingecko_zapytania": 0,
}
_ostatnie_udane: dict[str, str] = {}
_dziennik: list[dict] = []
_dziennik_gotowy = False
_zapisane: dict[str, dict] = {}
_indeks_wczytane: set[str] = set()
_id_lock = threading.RLock()
_portfel: dict | None = None
_portfel_gotowy = False
_portfel_blad = ""
_cooldown: dict[tuple[str, str], float] = {}
_stany_kont: dict[str, dict[str, float]] = {}
_state: dict = {
    "cykl": 0,
    "cykl_ms": None,
    "radar": {},
    "monety": [],
    "werdykt": "Conductor czeka na pierwsze porównanie cen.",
    "agenci": {
        nazwa: {"nazwa": nazwa, "stan": "CZEKA", "tekst": "Start stanowiska."}
        for nazwa in AGENCI
    },
    "ostatnia_ocena": None,
    "blad_oceny": "",
}


def _from_env(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def sciezka_dziennika() -> Path:
    return Path(
        _from_env(
            "PANEL_DZIENNIK",
            str(Path.home() / "maly-solana-panel/historia/uzasadnienia.csv"),
        )
    )


def sciezka_portfela() -> Path:
    """Stan portfela symulacyjnego. Zostaje poza repozytorium."""
    return Path(
        _from_env(
            "PANEL_PORTFEL",
            str(Path.home() / "maly-solana-panel/historia/portfel.json"),
        )
    )


def katalog_skanera() -> Path:
    return Path(_from_env("PANEL_BASE_DIR", "/home/maly/trading-bots/solana-scanner"))


def kapital_usd() -> float:
    raw = os.environ.get("PANEL_KAPITAL_USD", "").strip()
    value = _liczba(raw) if raw else KAPITAL_DOMYSLNY
    if value is None or value <= 0:
        return KAPITAL_DOMYSLNY
    return value


def _koszt_z_env(nazwa: str) -> float | None:
    """Jawna liczba kosztu. Pusta albo błędna wartość to brak konfiguracji."""
    raw = os.environ.get(nazwa)
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    value = _liczba(raw)
    if value is None or value < 0:
        return None
    return value


def koszty_symulacji() -> tuple[float | None, float | None]:
    """Prowizja i poślizg portfela. Oba muszą być ustawione, żeby otworzyć pozycję."""
    return _koszt_z_env("PANEL_PROWIZJA"), _koszt_z_env("PANEL_POSLIZG_SYMULACJI")


def koszty_skonfigurowane() -> bool:
    prowizja, poslizg = koszty_symulacji()
    return prowizja is not None and poslizg is not None


def _clamp(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return lo
    return max(lo, min(hi, value))


def _liczba(value) -> float | None:
    """Skończona liczba albo None. NaN i nieskończoność odpadają."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        liczba = float(str(value).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(liczba):
        return None
    return liczba


def _cena_ok(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def _cena(value) -> float:
    if isinstance(value, bool):
        raise ValueError("cena nie jest skończoną liczbą dodatnią")
    try:
        liczba = float(value)
    except (TypeError, ValueError):
        raise ValueError("cena nie jest skończoną liczbą dodatnią") from None
    if not math.isfinite(liczba) or liczba <= 0:
        raise ValueError("cena nie jest skończoną liczbą dodatnią")
    return liczba


def _sekundy(timeout: float | None, domyslny: float = 10.0) -> float:
    if timeout is None:
        return domyslny
    return max(0.0, float(timeout))


def wynik_luki(luka: float | None) -> float:
    """0 przy braku luki, 100 przy luce 1% albo większej."""
    if luka is None or not math.isfinite(luka):
        return 0.0
    return _clamp(abs(luka) / 0.01 * 100.0)


def wynik_plynnosci(usd: float | None) -> float:
    """Skala logarytmiczna: 1 tys. USD → 0, 10 mln USD → 100."""
    if usd is None or not math.isfinite(usd) or usd <= 0:
        return 0.0
    rzad = math.log10(usd)
    return _clamp((rzad - 3.0) / 4.0 * 100.0)


def wynik_dynamiki(zmiana_h1_pct: float | None) -> float:
    """DexScreener podaje zmianę w punktach procentowych. 5% → 100."""
    if zmiana_h1_pct is None or not math.isfinite(zmiana_h1_pct):
        return 0.0
    return _clamp(abs(zmiana_h1_pct) / 5.0 * 100.0)


def wynik_przeplywu(buys, sells) -> float:
    """50 to równowaga. Powyżej 50 przeważa kupno, poniżej sprzedaż."""
    try:
        kupna = float(buys or 0)
        sprzedaz = float(sells or 0)
    except (TypeError, ValueError):
        return 50.0
    razem = kupna + sprzedaz
    if razem <= 0:
        return 50.0
    return _clamp(50.0 + 50.0 * (kupna - sprzedaz) / razem)


def wynik_hype(volume_h1, plynnosc_usd, txns_h1) -> float:
    """Obrót godzinowy wobec płynności plus liczba transakcji."""
    plynnosc = _liczba(plynnosc_usd) or 0.0
    volume = _liczba(volume_h1) or 0.0
    txns = _liczba(txns_h1) or 0.0
    if plynnosc <= 0 or volume <= 0:
        obrot = 0.0
    else:
        obrot = volume / plynnosc
    bazowy = _clamp(obrot / 0.5 * 100.0)
    txn = _clamp(txns / 400.0 * 100.0)
    if volume <= 0 and txns <= 0:
        return 0.0
    return _clamp(0.65 * bazowy + 0.35 * txn)


def dobierz_udzial(sila: float) -> float:
    """Od 5% do 35% kapitału. Powyżej 35% funkcja nie wychodzi."""
    sila_f = _liczba(sila)
    if sila_f is None:
        sila_f = 0.0
    sila_f = max(0.0, min(1.0, sila_f))
    return min(MAX_UDZIAL, 0.05 + sila_f * 0.30)


def parsuj_jupiter(payload: dict) -> float:
    for value in payload.values():
        if isinstance(value, dict) and "usdPrice" in value:
            return _cena(value["usdPrice"])
    raise ValueError("brak usdPrice")


def parsuj_binance(payload: dict) -> float:
    return _cena(payload["price"])


def parsuj_okx(payload: dict) -> float:
    return _cena(payload["data"][0]["last"])


def parsuj_kraken(payload: dict) -> float:
    bledy = payload.get("error") or []
    if isinstance(bledy, str):
        bledy = [bledy]
    if bledy:
        raise ValueError("Kraken: " + "; ".join(str(item) for item in bledy))
    wynik = payload["result"]
    pierwszy = next(iter(wynik.values()))
    return _cena(pierwszy["c"][0])


def _wartosc_mapy(mapa, mint: str):
    if not isinstance(mapa, dict):
        return None
    if mint in mapa:
        return mapa[mint]
    for klucz, wartosc in mapa.items():
        if str(klucz) == mint:
            return wartosc
    return None


def _znacznik_unix(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        liczba = int(float(value))
    except (TypeError, ValueError):
        return None
    if liczba <= 0:
        return None
    return liczba


def _utc_z_unix(znacznik) -> str | None:
    if not isinstance(znacznik, int):
        return None
    return datetime.fromtimestamp(znacznik, timezone.utc).isoformat(timespec="seconds")


def parsuj_coingecko_onchain(payload: dict, mint: str = SOL_MINT) -> dict:
    """Cena z pul DEX na Solanie. Nie jest to kurs giełdy CEX."""
    if not isinstance(payload, dict):
        raise ValueError("brak ceny onchain CoinGecko")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("brak ceny onchain CoinGecko")
    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        raise ValueError("brak ceny onchain CoinGecko")
    surowa = _wartosc_mapy(attributes.get("token_prices"), mint)
    if surowa is None:
        raise ValueError("brak ceny onchain CoinGecko")
    return {
        "cena": _cena(surowa),
        "zmiana_24h": _liczba(_wartosc_mapy(attributes.get("h24_price_change_percentage"), mint)),
        "ostatni_handel": _znacznik_unix(_wartosc_mapy(attributes.get("last_trade_timestamp"), mint)),
    }


def parsuj_coingecko_simple(payload: dict) -> dict:
    """Odniesienie /simple/price. Nie wchodzi do mediany zamiast ceny onchain."""
    if not isinstance(payload, dict):
        raise ValueError("brak odniesienia CoinGecko")
    sol = payload.get("solana")
    if not isinstance(sol, dict) or "usd" not in sol:
        raise ValueError("brak odniesienia CoinGecko")
    return {
        "cena": _cena(sol["usd"]),
        "last_updated_at": _znacznik_unix(sol.get("last_updated_at")),
    }


_PARSERY = {
    "parsuj_jupiter": parsuj_jupiter,
    "parsuj_binance": parsuj_binance,
    "parsuj_okx": parsuj_okx,
    "parsuj_kraken": parsuj_kraken,
}


def _kontekst_tls() -> ssl.SSLContext:
    kontekst = ssl.create_default_context()
    if kontekst.verify_mode != ssl.CERT_REQUIRED or not kontekst.check_hostname:
        raise RuntimeError("weryfikacja TLS jest wymagana")
    return kontekst


class _KoniecCzasu(TimeoutError):
    """Nasze przerwanie budżetu. To nie jest rozłączenie przez serwer."""


_watek_deadline = threading.local()
_jupiter_reset_do: float | None = None
_dns_miejsca = threading.BoundedSemaphore(LIMIT_DNS)
_koniec_gniazda: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_budzik_gniazda: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _ustaw_deadline(koniec: float):
    poprzedni = getattr(_watek_deadline, "koniec", None)
    _watek_deadline.koniec = koniec
    return poprzedni


def _czysc_deadline(poprzedni) -> None:
    if poprzedni is None:
        if hasattr(_watek_deadline, "koniec"):
            del _watek_deadline.koniec
    else:
        _watek_deadline.koniec = poprzedni


class _ProbaPobrania:
    """Czasy etapów jednego istniejącego zapytania. Bez dodatkowego HTTP."""

    def __init__(self, nazwa: str, budzet: float, start: float, koniec: float):
        self.nazwa = nazwa
        self.budzet = budzet
        self.start = start
        self.koniec = koniec
        self.dns = 0.0
        self.tcp = 0.0
        self.tls = 0.0
        self.naglowki = 0.0
        self.body = 0.0
        self.przed_wyslaniem = 0.0
        self.przerwany = ""
        self.rodzina = ""
        self.wczesniejsze: list[dict] = []
        self.polaczenie = ""
        self.wyslano_utc = None
        self.odstep_s = None
        self.status = None
        self.naglowki_limitu: dict = {}


def _proba_biezaca() -> _ProbaPobrania | None:
    return getattr(_watek_deadline, "proba", None)


def _dolicz_etap(pole: str, start: float) -> None:
    proba = _proba_biezaca()
    if proba is None:
        return
    setattr(proba, pole, getattr(proba, pole) + max(0.0, time.monotonic() - start))


def _przerwij_etap(pole: str) -> None:
    proba = _proba_biezaca()
    if proba is None or proba.przerwany:
        return
    proba.przerwany = pole


def _resetuj_etap_url(poprzedni_blad: str = "") -> None:
    """Zapasowy URL zaczyna etap od nowa. Wcześniejszy błąd zostaje obok."""
    proba = _proba_biezaca()
    if proba is None:
        return
    if proba.przerwany or poprzedni_blad:
        proba.wczesniejsze.append({
            "etap": proba.przerwany or etap_przerwania(poprzedni_blad),
            "blad": poprzedni_blad,
        })
        if len(proba.wczesniejsze) > 8:
            del proba.wczesniejsze[:-8]
    proba.przerwany = ""


def _czas_polaczenia(proba: _ProbaPobrania | None) -> float:
    if proba is None:
        return 0.0
    return proba.dns + proba.tcp + proba.tls


def _dolicz_naglowki_poza_polaczeniem(start: float, polaczenie_przed: float) -> None:
    """Czas request() obejmuje DNS, TCP i TLS. Do nagłówków idzie tylko reszta."""
    proba = _proba_biezaca()
    if proba is None or proba.przerwany:
        return
    polaczenie = max(0.0, _czas_polaczenia(proba) - polaczenie_przed)
    proba.naglowki += max(0.0, time.monotonic() - start - polaczenie)


def etap_przerwania(blad: str, zmierzony: str = "") -> str:
    """Etap, na którym próba stanęła. Zmierzony etap wygrywa z samą etykietą błędu."""
    if zmierzony in ("dns", "tcp", "tls", "przed_wyslaniem", "naglowki", "body", "deadline"):
        return zmierzony
    tekst = str(blad or "").strip()
    if tekst.startswith("deadline") and "DNS" in tekst:
        return "dns"
    if tekst.startswith("deadline"):
        return "deadline"
    if tekst.startswith("rozłączenie"):
        return "rozłączenie"
    if tekst.startswith("HTTP"):
        return "http"
    if tekst.startswith("TimeoutError"):
        return "timeout"
    if tekst:
        return "pobranie"
    return ""


_ETAPY_OD_STARTU = ("dns", "tcp", "tls", "przed_wyslaniem", "naglowki", "body", "nieznany")
_RODZAJE_BLEDU = ("timeout", "nieosiagalna", "rozlaczenie", "odlozone", "inny")
_ZRODLA_LICZNIKA = ("Jupiter", "Binance", "OKX", "Kraken")


def etap_skumulowany(etap: str) -> str:
    """Etap do licznika od startu. Poza znanymi etapami zostaje nieznany."""
    if etap in ("dns", "tcp", "tls", "przed_wyslaniem", "naglowki", "body"):
        return etap
    return "nieznany"


def rodzaj_bledu_pobrania(blad: str) -> str:
    """Rodzaj błędu jednego żądania. Odłożenie nie jest timeoutem sieciowym.

    ``URLError: timed out`` jest timeoutem. Tak samo handshake TLS i Errno 110.
    ``odłożone żądanie: deadline`` zostaje odłożeniem.
    """
    tekst = str(blad or "")
    niski = tekst.lower()
    if "odłożone żądanie" in tekst:
        return "odlozone"
    if (
        "network is unreachable" in niski
        or "network unreachable" in niski
        or "[errno 101]" in niski
    ):
        return "nieosiagalna"
    if (
        tekst.startswith("rozłączenie")
        or "connection reset" in niski
        or "broken pipe" in niski
        or "eof occurred" in niski
    ):
        return "rozlaczenie"
    if (
        tekst.startswith("deadline")
        or tekst.startswith("TimeoutError")
        or "timed out" in niski
        or "[errno 110]" in niski
        or "errno 110" in niski
        or (
            "timeout" in niski
            and any(znacznik in niski for znacznik in ("tls", "ssl", "handshake"))
        )
    ):
        return "timeout"
    return "inny"


def _pusty_wiersz_bledu() -> dict:
    return {"liczba": 0, "wykonanie_s": 0.0}


_SKLADNIKI_BUDZETU = ("dns", "tcp", "tls", "przed_wyslaniem", "naglowki", "body", "budzet")


def nowe_bledy_od_startu() -> dict:
    """Stała liczba pól. Nie trzyma listy prób."""
    return {
        nazwa: {
            "proby": 0,
            "udane": 0,
            "bledy": 0,
            "wykonanie_bledow_s": 0.0,
            "etapy": {etap: _pusty_wiersz_bledu() for etap in _ETAPY_OD_STARTU},
            "rodzaje": {rodzaj: _pusty_wiersz_bledu() for rodzaj in _RODZAJE_BLEDU},
            "skladniki": {nazwa: 0.0 for nazwa in _SKLADNIKI_BUDZETU},
        }
        for nazwa in _ZRODLA_LICZNIKA
    }


def _koniec_pobrania(timeout: float | None, domyslny: float = 10.0) -> float:
    """Jeden zegar na DNS, TCP, TLS, nagłówki i całe body."""
    z_timeoutu = time.monotonic() + _sekundy(timeout, domyslny)
    zastany = getattr(_watek_deadline, "koniec", None)
    if zastany is None:
        return z_timeoutu
    return min(float(zastany), z_timeoutu)


class _Budzik:
    """Zamyka połączenie w chwili deadline. Timer jest jeden na połączenie."""

    def __init__(self, fd: int, koniec: float):
        self.odpalony = False
        self._fd = os.dup(fd)
        self._anulowany = False
        self._lock = threading.Lock()
        opoznienie = koniec - time.monotonic()
        self._timer = threading.Timer(max(0.0, opoznienie), self._ubij)
        self._timer.daemon = True
        self._timer.start()

    def _wez_fd(self, odpal: bool) -> int | None:
        with self._lock:
            if odpal:
                if self._anulowany:
                    return None
                self.odpalony = True
            fd = self._fd
            self._fd = None
            return fd

    def _ubij(self) -> None:
        fd = self._wez_fd(True)
        if fd is None:
            return
        try:
            pomoc = socket.socket(fileno=fd)
        except OSError:
            os.close(fd)
            return
        try:
            pomoc.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        finally:
            pomoc.close()

    def anuluj(self) -> None:
        with self._lock:
            self._anulowany = True
        self._timer.cancel()
        fd = self._wez_fd(False)
        if fd is not None:
            os.close(fd)


def _getaddrinfo_limit(host: str, port: int, family: int, timeout: float) -> list:
    """DNS ma ten sam budżet co reszta połączenia. getaddrinfo nie patrzy na timeout gniazda."""
    if timeout <= 0.05:
        raise _KoniecCzasu(f"DNS {host}")
    if not _dns_miejsca.acquire(blocking=False):
        raise _KoniecCzasu(f"DNS {host}")
    holder: dict = {}

    def praca() -> None:
        try:
            try:
                holder["adresy"] = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
            except socket.gaierror as exc:
                holder["gai"] = exc
            except Exception as exc:
                holder["err"] = exc
        finally:
            _dns_miejsca.release()

    try:
        watek = threading.Thread(target=praca, name="dns-" + host, daemon=True)
        watek.start()
    except Exception:
        _dns_miejsca.release()
        raise
    watek.join(timeout)
    if watek.is_alive():
        raise _KoniecCzasu(f"DNS {host}")
    if "err" in holder:
        raise holder["err"]
    if "gai" in holder:
        return []
    return list(holder.get("adresy") or [])


def _adresy_hosta(
    host: str,
    port: int,
    timeout: float | None = None,
    family: int = socket.AF_INET,
) -> list:
    """Jedna rodzina adresów. IPv6 nie wchodzi do tego wywołania."""
    zostalo = _sekundy(timeout)
    if zostalo <= 0.05:
        _przerwij_etap("dns")
        raise _KoniecCzasu(f"DNS {host}")
    t_dns = time.monotonic()
    try:
        paczka = _getaddrinfo_limit(host, port, family, zostalo)
    except TimeoutError:
        _dolicz_etap("dns", t_dns)
        _przerwij_etap("dns")
        raise
    else:
        _dolicz_etap("dns", t_dns)
    return list(paczka)


_adres_lock = threading.Lock()
_ostatni_adres: dict[str, tuple] = {}


def _rodzina_gniazda(af: int) -> str:
    if af == socket.AF_INET6:
        return "ipv6"
    if af == socket.AF_INET:
        return "ipv4"
    return ""


def _ustaw_rodzina_proby(rodzina: str) -> None:
    proba = _proba_biezaca()
    if proba is not None and rodzina:
        proba.rodzina = rodzina


def _ustaw_etap_proby(etap: str) -> None:
    """Etap przyczyny, którą zostawiamy. Późniejszy etap tej samej próby go nie zastępuje."""
    proba = _proba_biezaca()
    if proba is not None and etap:
        proba.przerwany = etap


def _dopisz_probe_adresu(rodzina: str, etap: str, blad: BaseException | str) -> None:
    """Drugi powód tej samej próby. Nie zastępuje błędu, który już wystąpił."""
    proba = _proba_biezaca()
    if proba is None:
        return
    proba.wczesniejsze.append({
        "etap": etap,
        "rodzina": rodzina,
        "blad": str(blad or ""),
    })
    nadmiar = len(proba.wczesniejsze) - 8
    if nadmiar > 0:
        del proba.wczesniejsze[:nadmiar]


def _sprobuj_polaczenia(host: str, adresy: list, koniec: float):
    """TCP po kolei. Zwraca gniazdo albo ostatni błąd, rodzinę i etap.

    Nie woła DNS. Martwy adres kończy się po LIMIT_ADRESU_S.
    Etap to tcp tylko po wywołaniu connect, deadline gdy budżet
    skończył się przed połączeniem.
    """
    with _adres_lock:
        wybrany = _ostatni_adres.get(host)
    if wybrany is not None:
        adresy = sorted(adresy, key=lambda item: 0 if item[4] == wybrany else 1)
    ostatni: Exception | None = None
    rodzina = ""
    etap = ""
    for af, socktype, proto, _canon, sa in adresy:
        pozostalo = koniec - time.monotonic()
        if pozostalo <= 0.05:
            ostatni = _KoniecCzasu(f"koniec czasu na {host}")
            etap = "deadline"
            if not rodzina:
                rodzina = _rodzina_gniazda(af)
            _przerwij_etap("deadline")
            break
        sock = socket.socket(af, socktype, proto)
        t_tcp = time.monotonic()
        try:
            sock.settimeout(min(LIMIT_ADRESU_S, pozostalo))
            sock.connect(sa)
        except OSError as exc:
            _dolicz_etap("tcp", t_tcp)
            ostatni = exc
            rodzina = _rodzina_gniazda(af)
            etap = "tcp"
            sock.close()
            continue
        _dolicz_etap("tcp", t_tcp)
        zostalo = koniec - time.monotonic()
        sock.settimeout(zostalo if zostalo > 0.05 else 0.05)
        with _adres_lock:
            _ostatni_adres[host] = sa
        _koniec_gniazda[sock] = koniec
        rodzina = _rodzina_gniazda(af)
        _ustaw_rodzina_proby(rodzina)
        return sock, None, rodzina, "tcp"
    return None, ostatni, rodzina, etap


def _gniazdo_tls(host: str, port: int, timeout: float | None):
    """Po adresach IPv4 od razu TCP. IPv6 tylko gdy nie ma IPv4 albo IPv4
    nie połączyło się i został budżet. Jeden deadline obejmuje DNS, TCP,
    TLS i odczyt. Martwy adres dostaje co najwyżej LIMIT_ADRESU_S.
    Certyfikat i nazwa hosta są nadal sprawdzane.

    Błąd IPv6 nie zastępuje wcześniejszego błędu IPv4. IPv4 zostaje
    przyczyną próby razem z etapem zwróconym przez próbę połączenia,
    a IPv6 trafia do diagnostyki z własną rodziną i własnym etapem.
    """
    koniec = _koniec_pobrania(timeout)
    try:
        v4 = _adresy_hosta(host, port, max(0.0, koniec - time.monotonic()), socket.AF_INET)
    except TimeoutError as exc:
        _ustaw_rodzina_proby("ipv4")
        raise URLError(exc) from exc
    sock = None
    ostatni: Exception | None = None
    rodzina = ""
    etap = ""
    if v4:
        sock, ostatni, rodzina, etap = _sprobuj_polaczenia(host, v4, koniec)
        if sock is not None:
            return sock
    if time.monotonic() >= koniec - 0.05:
        if ostatni is not None:
            _ustaw_rodzina_proby(rodzina)
            _ustaw_etap_proby(etap)
            raise URLError(ostatni)
        _przerwij_etap("dns")
        raise URLError(_KoniecCzasu(f"DNS {host}"))
    try:
        v6 = _adresy_hosta(host, port, max(0.0, koniec - time.monotonic()), socket.AF_INET6)
    except TimeoutError as exc:
        if ostatni is not None:
            _dopisz_probe_adresu("ipv6", "dns", exc)
            _ustaw_rodzina_proby(rodzina)
            _ustaw_etap_proby(etap)
            raise URLError(ostatni) from exc
        _ustaw_rodzina_proby("ipv6")
        raise URLError(exc) from exc
    if v6:
        sock, ostatni_v6, rodzina6, etap6 = _sprobuj_polaczenia(host, v6, koniec)
        if sock is not None:
            if ostatni is not None:
                _dopisz_probe_adresu(rodzina, etap, ostatni)
            return sock
        if ostatni is not None and ostatni_v6 is not None:
            _dopisz_probe_adresu(rodzina6, etap6, ostatni_v6)
            _ustaw_rodzina_proby(rodzina)
            _ustaw_etap_proby(etap)
            raise URLError(ostatni)
        if ostatni_v6 is not None:
            ostatni = ostatni_v6
            rodzina = rodzina6
            etap = etap6
    if not v4 and not v6:
        _przerwij_etap("dns")
        raise URLError(f"brak adresu dla {host}")
    _ustaw_rodzina_proby(rodzina)
    _ustaw_etap_proby(etap)
    raise URLError(ostatni or TimeoutError(host))


class _PolaczenieTLS(http.client.HTTPSConnection):
    def connect(self):
        surow = _gniazdo_tls(self.host, self.port, self.timeout)
        koniec = _koniec_gniazda.get(surow)
        if koniec is None:
            koniec = _koniec_pobrania(self.timeout)
        fd = surow.fileno()
        budzik = _Budzik(fd, koniec)
        t_tls = time.monotonic()
        try:
            kontekst = self._context or _kontekst_tls()
            self.sock = kontekst.wrap_socket(surow, server_hostname=self.host)
        except BaseException as exc:
            _dolicz_etap("tls", t_tls)
            if not isinstance(exc, (KeyboardInterrupt, SystemExit)):
                _przerwij_etap("tls")
            nasze = budzik.odpalony or isinstance(exc, TimeoutError)
            budzik.anuluj()
            if nasze and not isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise _KoniecCzasu("koniec czasu pobrania") from exc
            raise
        _dolicz_etap("tls", t_tls)
        self._maly_budzik = budzik
        self._maly_koniec = koniec
        _budzik_gniazda[self.sock] = budzik
        _koniec_gniazda[self.sock] = koniec

    def _nasz_koniec(self) -> bool:
        budzik = getattr(self, "_maly_budzik", None)
        if budzik is not None and budzik.odpalony:
            return True
        koniec = getattr(self, "_maly_koniec", None)
        if koniec is None:
            koniec = getattr(_watek_deadline, "koniec", None)
        return koniec is not None and time.monotonic() >= koniec

    def _przeksztalc_przerwanie(self, exc: BaseException, *, naglowki: bool) -> None:
        """Budzik przy nagłówkach zamyka gniazdo i wygląda jak rozłączenie serwera."""
        if isinstance(exc, (KeyboardInterrupt, SystemExit, _KoniecCzasu)):
            raise
        objaw = isinstance(
            exc,
            (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ssl.SSLEOFError),
        ) or _tekst_rozlaczenia(str(exc))
        if (naglowki and isinstance(exc, TimeoutError)) or (
            self._nasz_koniec() and (isinstance(exc, TimeoutError) or objaw)
        ):
            raise _KoniecCzasu("koniec czasu pobrania") from exc
        raise

    def request(self, method, url, body=None, headers={}, *, encode_chunked=False):
        proba = _proba_biezaca()
        przed = _czas_polaczenia(proba)
        t0 = time.monotonic()
        try:
            super().request(method, url, body, headers, encode_chunked=encode_chunked)
        except BaseException as exc:
            _dolicz_naglowki_poza_polaczeniem(t0, przed)
            if not isinstance(exc, (KeyboardInterrupt, SystemExit)):
                _przerwij_etap("naglowki")
            self._przeksztalc_przerwanie(exc, naglowki=False)

    def getresponse(self):
        t0 = time.monotonic()
        try:
            odpowiedz = super().getresponse()
        except BaseException as exc:
            _dolicz_etap("naglowki", t0)
            if not isinstance(exc, (KeyboardInterrupt, SystemExit)):
                _przerwij_etap("naglowki")
            self._przeksztalc_przerwanie(exc, naglowki=True)
        else:
            _dolicz_etap("naglowki", t0)
            return odpowiedz


class _ObslugaTLS(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PolaczenieTLS, req, context=_kontekst_tls())


class _PrzekierowanieCoinGecko(HTTPRedirectHandler):
    """Klucz CoinGecko nie przechodzi na inny host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        nowe = super().redirect_request(req, fp, code, msg, headers, newurl)
        if nowe is None:
            return None
        stary = urlparse(req.full_url).netloc
        nowy_adres = getattr(nowe, "full_url", "") or ""
        if stary == urlparse(nowy_adres).netloc:
            return nowe
        for zbior in (getattr(nowe, "headers", None), getattr(nowe, "unredirected_hdrs", None)):
            if not isinstance(zbior, dict):
                continue
            for nazwa in list(zbior):
                niska = str(nazwa).lower()
                if "api-key" in niska and "cg-" in niska:
                    if hasattr(nowe, "remove_header") and zbior is nowe.headers:
                        nowe.remove_header(nazwa)
                    else:
                        zbior.pop(nazwa, None)
        return nowe


_otwieracz_tls = None
_otwieracz_cg = None


def _otwieracz_http():
    global _otwieracz_tls
    if _otwieracz_tls is None:
        # Puste proxy: http_proxy z otoczenia nie omija DNS ani deadline giełdy.
        _otwieracz_tls = build_opener(ProxyHandler({}), _ObslugaTLS())
    return _otwieracz_tls


def _otwieracz_coingecko():
    global _otwieracz_cg
    if _otwieracz_tls is None:
        _otwieracz_cg = None
    if _otwieracz_cg is None:
        _otwieracz_cg = build_opener(ProxyHandler({}), _ObslugaTLS(), _PrzekierowanieCoinGecko)
    return _otwieracz_cg


class OdpowiedzHTTP:
    def __init__(self, dane, naglowki):
        self.dane = dane
        self.naglowki = naglowki


def _zadanie(url: str, data: bytes | None, nie_przekierowuj: dict | None = None) -> Request:
    headers = {
        "User-Agent": "MalyPanel/1.0",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    zadanie = Request(url, data=data, headers=headers)
    for nazwa, wartosc in (nie_przekierowuj or {}).items():
        if wartosc is None or wartosc == "":
            continue
        zadanie.add_unredirected_header(str(nazwa), str(wartosc))
    return zadanie


def _gniazdo_z_odpowiedzi(response):
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    return getattr(raw, "_sock", None)


def _budzik_gniazda_dla(sock):
    if sock is None:
        return None
    return _budzik_gniazda.get(sock)


def _anuluj_budzik(response) -> None:
    budzik = _budzik_gniazda_dla(_gniazdo_z_odpowiedzi(response))
    if budzik is not None:
        budzik.anuluj()


def _czytaj_tresc(response, koniec: float | None, limit: int = 2_000_000) -> bytes:
    """Całe body. Kolejne fragmenty nie przedłużają deadline jak timeout gniazda."""
    if koniec is None:
        return response.read(limit)
    t_body = time.monotonic()
    try:
        return _czytaj_tresc_do_deadline(response, koniec, limit)
    except BaseException as exc:
        if not isinstance(exc, (KeyboardInterrupt, SystemExit)):
            _przerwij_etap("body")
        raise
    finally:
        _dolicz_etap("body", t_body)


def _czytaj_tresc_do_deadline(response, koniec: float, limit: int) -> bytes:
    czesci = []
    razem = 0
    while razem < limit:
        if time.monotonic() >= koniec:
            raise _KoniecCzasu("koniec czasu pobrania")
        sock = _gniazdo_z_odpowiedzi(response)
        if sock is not None:
            zostalo = koniec - time.monotonic()
            if zostalo <= 0:
                raise _KoniecCzasu("koniec czasu pobrania")
            try:
                sock.settimeout(zostalo)
            except OSError as exc:
                raise _KoniecCzasu("koniec czasu pobrania") from exc
        try:
            blok = response.read1(min(65536, limit - razem))
        except TimeoutError:
            raise _KoniecCzasu("koniec czasu pobrania") from None
        except (OSError, http.client.IncompleteRead) as exc:
            budzik = _budzik_gniazda_dla(sock)
            if (budzik is not None and budzik.odpalony) or time.monotonic() >= koniec:
                raise _KoniecCzasu("koniec czasu pobrania") from exc
            raise
        if not blok:
            break
        czesci.append(blok)
        razem += len(blok)
    if time.monotonic() > koniec:
        raise _KoniecCzasu("koniec czasu pobrania")
    return b"".join(czesci)


def _odczytaj_odpowiedz(response, koniec: float | None, limit: int = 2_000_000) -> bytes:
    try:
        return _czytaj_tresc(response, koniec, limit)
    finally:
        _anuluj_budzik(response)


class _UtrzymanyHost:
    """Jedno połączenie HTTPS na host. Zamek nie puszcza drugiego wątku na to samo gniazdo."""

    def __init__(self):
        self.lock = threading.Lock()
        self.conn: _PolaczenieTLS | None = None


_utrzymane: dict[tuple[str, int], _UtrzymanyHost] = {}
_utrzymane_lock = threading.Lock()
# Czas ostatniego żądania HTTP do Krakena. Liczy się każde, także ponowienie.
_ostatnie_zadanie_kraken: float | None = None
# Czas ostatniego faktycznego wysłania HTTP do Jupitera, po TCP/TLS.
_ostatnie_zadanie_jupiter: float | None = None
_jupiter_slad: dict = {
    "wyslano_utc": None,
    "odstep_s": None,
    "polaczenie": "",
    "status": None,
    "naglowki_limitu": {},
    "powod_czekania": "",
}
# Faza wątku Jupitera: "" | "polaczenie" | "pobranie".
# Pusta faza przy zadaniu w _inflight to kolejka przed startem wątku,
# nie rozpoczęte pobranie. Czyta ją pomiar świeżości. Nie wysyła HTTP.
_jupiter_faza = ""


def _slot_utrzymany(klucz: tuple) -> _UtrzymanyHost:
    with _utrzymane_lock:
        slot = _utrzymane.get(klucz)
        if slot is None:
            slot = _UtrzymanyHost()
            _utrzymane[klucz] = slot
        return slot


def _oznacz_polaczenie(rodzaj: str) -> None:
    proba = _proba_biezaca()
    if proba is not None:
        proba.polaczenie = rodzaj


def _polaczenie_otwarte(conn) -> bool:
    sock = getattr(conn, "sock", None)
    if conn is None or sock is None:
        return False
    try:
        return sock.fileno() >= 0
    except OSError:
        return False


def _budzik_odpalony(conn) -> bool:
    budzik = getattr(conn, "_maly_budzik", None)
    return budzik is not None and budzik.odpalony


def _rozbroj_polaczenie(conn) -> None:
    """Budzik poprzedniego pobrania nie może zamknąć gniazda w następnym."""
    if conn is None:
        return
    budzik = getattr(conn, "_maly_budzik", None)
    if budzik is not None:
        budzik.anuluj()
    sock = getattr(conn, "sock", None)
    if sock is None:
        return
    wpis = _budzik_gniazda.get(sock)
    if wpis is not None and wpis is not budzik:
        wpis.anuluj()
    _budzik_gniazda.pop(sock, None)


def _porzuc_polaczenie(slot: _UtrzymanyHost) -> None:
    conn = slot.conn
    slot.conn = None
    if conn is None:
        return
    _rozbroj_polaczenie(conn)
    try:
        conn.close()
    except OSError:
        pass


def _zamknij_utrzymane() -> None:
    with _utrzymane_lock:
        sloty = list(_utrzymane.values())
        _utrzymane.clear()
    for slot in sloty:
        with slot.lock:
            _porzuc_polaczenie(slot)


def _przezbroj_polaczenie(conn: _PolaczenieTLS, koniec: float) -> None:
    _rozbroj_polaczenie(conn)
    sock = conn.sock
    if sock is None:
        raise ConnectionError("połączenie zamknięte")
    zostalo = koniec - time.monotonic()
    if zostalo <= 0.05:
        raise _KoniecCzasu("koniec czasu pobrania")
    try:
        sock.settimeout(zostalo)
        fd = sock.fileno()
    except OSError as exc:
        raise ConnectionError("połączenie zamknięte") from exc
    budzik = _Budzik(fd, koniec)
    conn._maly_budzik = budzik
    conn._maly_koniec = koniec
    conn.timeout = zostalo
    _budzik_gniazda[sock] = budzik
    _koniec_gniazda[sock] = koniec


def _zamkniecie_polaczenia(exc: BaseException) -> bool:
    if isinstance(exc, (KeyboardInterrupt, SystemExit, _KoniecCzasu)) or _czy_nasz_deadline(exc):
        return False
    if isinstance(exc, (http.client.CannotSendRequest, http.client.ResponseNotReady)):
        return True
    rdzen = _rdzen_bledu(exc)
    if isinstance(
        rdzen,
        (
            BrokenPipeError,
            ConnectionResetError,
            ConnectionAbortedError,
            ssl.SSLEOFError,
            http.client.RemoteDisconnected,
        ),
    ):
        return True
    return _tekst_rozlaczenia(str(rdzen or exc))


def _sciezka_http(url: str) -> str:
    parsed = urlparse(url)
    sciezka = parsed.path or "/"
    if parsed.query:
        sciezka += "?" + parsed.query
    return sciezka


def _odlozone_zadanie(exc: BaseException) -> bool:
    return isinstance(exc, URLError) and "odłożone żądanie" in str(getattr(exc, "reason", "") or "")


def _przed_wyslaniem(ostatnie: float | None, odstep: float, koniec: float, powod: str) -> None:
    """Po TCP/TLS, tuż przed HTTP. Czekanie zużywa deadline tego pobrania."""
    start = time.monotonic()
    try:
        if ostatnie is None:
            return
        granica = ostatnie + odstep
        if time.monotonic() + 0.001 < granica:
            if granica > koniec - 0.05:
                raise URLError(f"odłożone żądanie: {powod}")
            while True:
                zostalo = granica - time.monotonic()
                if zostalo <= 0.001:
                    break
                if time.monotonic() + zostalo > koniec - 0.05:
                    raise URLError(f"odłożone żądanie: {powod}")
                time.sleep(min(0.05, zostalo))
        if time.monotonic() > koniec - 0.05:
            raise URLError("odłożone żądanie: deadline")
    except URLError:
        _przerwij_etap("przed_wyslaniem")
        raise
    finally:
        _dolicz_etap("przed_wyslaniem", start)


def _przed_zadaniem_kraken(koniec: float) -> None:
    _przed_wyslaniem(_ostatnie_zadanie_kraken, INTERWAL_POBRANIA_S, koniec, "limit żądań Kraken")


def _przed_zadaniem_jupiter(koniec: float) -> None:
    _przed_wyslaniem(_ostatnie_zadanie_jupiter, INTERWAL_JUPITER_S, koniec, "harmonogram Jupiter")


def _zostaw_zdrowe_polaczenie(slot: _UtrzymanyHost) -> None:
    """Odłożone żądanie nie zamyka gniazda, które nadal nadaje się do wysłania."""
    conn = slot.conn
    if conn is None:
        return
    if not _polaczenie_otwarte(conn) or _budzik_odpalony(conn):
        _porzuc_polaczenie(slot)
        return
    _rozbroj_polaczenie(conn)
    conn._maly_koniec = None


def _zapytanie_utrzymane(
    conn: _PolaczenieTLS,
    url: str,
    koniec: float,
    limituj_zadania: bool = False,
    harmonogram: str | None = None,
):
    if conn.sock is None:
        conn.timeout = max(0.05, koniec - time.monotonic())
        conn.connect()
    if limituj_zadania:
        _przed_zadaniem_kraken(koniec)
        _zarejestruj_zadanie_kraken()
    elif harmonogram == "jupiter":
        _przed_zadaniem_jupiter(koniec)
        _zarejestruj_zadanie_jupiter()
    conn.timeout = max(0.05, koniec - time.monotonic())
    conn.request(
        "GET",
        _sciezka_http(url),
        headers={
            "User-Agent": "MalyPanel/1.0",
            "Accept": "application/json",
            "Connection": "keep-alive",
        },
    )
    odpowiedz = conn.getresponse()
    _odnotuj_status_limitu(odpowiedz.status, odpowiedz.headers)
    raw = _odczytaj_odpowiedz(odpowiedz, koniec)
    utrzymac = (not odpowiedz.will_close) and conn.sock is not None and not _budzik_odpalony(conn)
    if odpowiedz.status >= 400:
        error = HTTPError(url, odpowiedz.status, odpowiedz.reason, odpowiedz.headers, None)
        error.utrzymac = utrzymac
        raise error
    return OdpowiedzHTTP(json.loads(raw.decode("utf-8")), odpowiedz.headers), utrzymac


def _zachowaj_albo_usun(slot: _UtrzymanyHost, utrzymac: bool) -> None:
    conn = slot.conn
    if conn is None:
        return
    if utrzymac and _budzik_odpalony(conn):
        utrzymac = False
    _rozbroj_polaczenie(conn)
    if utrzymac and _polaczenie_otwarte(conn):
        conn._maly_koniec = None
        return
    _porzuc_polaczenie(slot)


def _zarejestruj_zadanie_kraken() -> None:
    global _ostatnie_zadanie_kraken
    _ostatnie_zadanie_kraken = time.monotonic()


def _zarejestruj_zadanie_jupiter() -> None:
    """Znacznik tuż przed request(). Bez _lock, żeby czekanie na niego nie skróciło odstępu."""
    global _ostatnie_zadanie_jupiter
    teraz = time.monotonic()
    poprzednie = _ostatnie_zadanie_jupiter
    _ostatnie_zadanie_jupiter = teraz
    proba = _proba_biezaca()
    if proba is None:
        return
    proba.wyslano_utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    proba.odstep_s = None if poprzednie is None else round(teraz - poprzednie, 6)


def _uzyj_utrzymanego(
    slot: _UtrzymanyHost,
    url: str,
    host: str,
    port: int,
    koniec: float,
    limituj_zadania: bool = False,
    ponawiaj_po_zerwaniu: bool = True,
    harmonogram: str | None = None,
):
    """Jedno gniazdo. Po zamknięciu przez serwer najwyżej jedno nowe w tym samym budżecie.

    Kraken i Jupiter sprawdzają odstęp tuż przed HTTP, już po TCP/TLS. Żądanie,
    które się nie mieści w deadline, nie wychodzi, a zdrowe gniazdo zostaje.
    Jupiter nie wysyła drugiego żądania po zerwaniu w tym samym pobraniu.
    """
    ponowienie = False
    while True:
        if koniec - time.monotonic() <= 0.05:
            _porzuc_polaczenie(slot)
            _przerwij_etap("deadline")
            raise _KoniecCzasu("koniec czasu pobrania")
        conn = slot.conn
        ponownie = _polaczenie_otwarte(conn)
        if not ponownie:
            if conn is not None:
                _porzuc_polaczenie(slot)
                if ponowienie:
                    raise URLError("połączenie zamknięte")
                ponowienie = True
            zostalo = max(0.05, koniec - time.monotonic())
            conn = _PolaczenieTLS(host, port, timeout=zostalo, context=_kontekst_tls())
            slot.conn = conn
            _oznacz_polaczenie("nowe")
        else:
            _oznacz_polaczenie("ponowione")
            try:
                _przezbroj_polaczenie(conn, koniec)
            except _KoniecCzasu:
                _porzuc_polaczenie(slot)
                raise
            except OSError:
                _porzuc_polaczenie(slot)
                if ponowienie:
                    raise
                ponowienie = True
                _resetuj_etap_url("połączenie zamknięte")
                continue
        try:
            wynik, utrzymac = _zapytanie_utrzymane(
                conn,
                url,
                koniec,
                limituj_zadania=limituj_zadania,
                harmonogram=harmonogram,
            )
        except HTTPError as error:
            _zachowaj_albo_usun(slot, bool(getattr(error, "utrzymac", False)))
            raise
        except _KoniecCzasu:
            _porzuc_polaczenie(slot)
            raise
        except BaseException as exc:
            if _odlozone_zadanie(exc):
                _zostaw_zdrowe_polaczenie(slot)
                raise
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                _porzuc_polaczenie(slot)
                raise
            zamkniete = _zamkniecie_polaczenia(exc) and ponownie and not ponowienie
            _porzuc_polaczenie(slot)
            if zamkniete and ponawiaj_po_zerwaniu and koniec - time.monotonic() > 0.05:
                ponowienie = True
                _resetuj_etap_url(_blad_pobrania(exc))
                continue
            raise
        else:
            _zachowaj_albo_usun(slot, utrzymac)
            return wynik


def _ustaw_faze_jupiter(faza: str) -> None:
    global _jupiter_faza
    with _lock:
        _jupiter_faza = faza


def _pobierz_utrzymane(
    url: str,
    timeout: float,
    *,
    limituj_zadania: bool,
    ponawiaj_po_zerwaniu: bool = True,
    harmonogram: str | None = None,
    kanal: str | None = None,
):
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise URLError("brak hosta")
    port = parsed.port or 443
    koniec = _koniec_pobrania(timeout)
    klucz: tuple = (host, port, kanal) if kanal else (host, port)
    slot = _slot_utrzymany(klucz)
    jupiter = harmonogram == "jupiter"
    if jupiter:
        _ustaw_faze_jupiter("polaczenie")
    try:
        zostalo = max(0.0, koniec - time.monotonic())
        if not slot.lock.acquire(timeout=zostalo):
            _przerwij_etap("deadline")
            raise _KoniecCzasu("koniec czasu oczekiwania na połączenie")
        if jupiter:
            _ustaw_faze_jupiter("pobranie")
        try:
            return _uzyj_utrzymanego(
                slot,
                url,
                host,
                port,
                koniec,
                limituj_zadania=limituj_zadania,
                ponawiaj_po_zerwaniu=ponawiaj_po_zerwaniu,
                harmonogram=harmonogram,
            )
        finally:
            slot.lock.release()
    finally:
        if jupiter:
            _ustaw_faze_jupiter("")


def _pobierz_binance_utrzymane(url: str, data: bytes | None = None, timeout: float = 5.0):
    """Cena Binance po utrzymanym HTTPS. OKX zostaje przy urllib."""
    del data
    return _pobierz_utrzymane(url, timeout, limituj_zadania=False)


def _pobierz_jupiter_utrzymane(url: str, data: bytes | None = None, timeout: float = 5.0):
    """Cena Jupiter po utrzymanym HTTPS. Odstęp 2 s liczy się od wysłania HTTP."""
    del data
    return _pobierz_utrzymane(
        url,
        timeout,
        limituj_zadania=False,
        ponawiaj_po_zerwaniu=False,
        harmonogram="jupiter",
    )


def _pobierz_kraken_utrzymane(url: str, data: bytes | None = None, timeout: float = 5.0):
    """Cena Kraken po utrzymanym HTTPS. Deadline obejmuje zamek i limit żądań."""
    del data
    return _pobierz_utrzymane(url, timeout, limituj_zadania=True)


def _pobierz_kraken_ohlc(url: str, data: bytes | None = None, timeout: float = 5.0):
    """Świece OHLC osobnym połączeniem. Nie dzieli gniazda ani limitu 1 s z tickerem."""
    del data
    return _pobierz_utrzymane(url, timeout, limituj_zadania=False, kanal="ohlc")


def _pobierz_surowe(
    url: str,
    data: bytes | None,
    timeout: float,
    nie_przekierowuj: dict | None = None,
    otwieracz=None,
) -> tuple[bytes, object]:
    koniec = _koniec_pobrania(timeout)
    poprzedni = _ustaw_deadline(koniec)
    klient = otwieracz or _otwieracz_http()
    try:
        odpowiedz = klient.open(
            _zadanie(url, data, nie_przekierowuj),
            timeout=_sekundy(timeout),
        )
    except BaseException:
        _czysc_deadline(poprzedni)
        raise
    _czysc_deadline(poprzedni)
    try:
        raw = _odczytaj_odpowiedz(odpowiedz, koniec)
        naglowki = odpowiedz.headers
    finally:
        odpowiedz.close()
    return raw, naglowki


def pobierz_json(url: str, data: bytes | None = None, timeout: float = 5.0):
    raw, _naglowki = _pobierz_surowe(url, data, timeout)
    return json.loads(raw.decode("utf-8"))


def pobierz_z_naglowkami(url: str, data: bytes | None = None, timeout: float = 5.0):
    raw, naglowki = _pobierz_surowe(url, data, timeout)
    return OdpowiedzHTTP(json.loads(raw.decode("utf-8")), naglowki)


def _czy_nasz_deadline(error) -> bool:
    if isinstance(error, _KoniecCzasu):
        return True
    if isinstance(error, URLError):
        powod = error.reason
        if isinstance(powod, BaseException):
            return _czy_nasz_deadline(powod)
        return "koniec czasu" in str(powod or error)
    return isinstance(error, TimeoutError) and "koniec czasu" in str(error)


def _czy_rozlaczenie(error) -> bool:
    if error is None or _czy_nasz_deadline(error):
        return False
    if isinstance(error, URLError):
        powod = error.reason
        if isinstance(powod, BaseException):
            return _czy_rozlaczenie(powod)
        return _tekst_rozlaczenia(str(powod or error))
    if isinstance(error, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
        return True
    if isinstance(error, ssl.SSLEOFError):
        return True
    return _tekst_rozlaczenia(str(error))


def _tekst_rozlaczenia(tekst: str) -> bool:
    niski = tekst.lower()
    return (
        "connection reset" in niski
        or "broken pipe" in niski
        or "eof occurred" in niski
        or "unexpected_eof" in niski
    )


def _rdzen_bledu(error):
    """Jedna warstwa URLError nie wystarcza: urllib owija URLError jeszcze raz."""
    powod = error
    while isinstance(powod, URLError) and isinstance(getattr(powod, "reason", None), BaseException):
        powod = powod.reason
    return powod


def _blad_pobrania(error: Exception) -> str:
    if _czy_nasz_deadline(error):
        powod = _rdzen_bledu(error)
        tekst = str(powod or error)
        if not tekst.startswith("koniec czasu") and not tekst.startswith("DNS "):
            tekst = "koniec czasu pobrania"
        return f"deadline: {tekst}"
    if _czy_rozlaczenie(error):
        powod = _rdzen_bledu(error)
        tekst = str(powod) if powod else str(error)
        return f"rozłączenie: URLError: {tekst}"
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, URLError):
        powod = _rdzen_bledu(error)
        tekst = str(powod) if powod else str(error)
        return f"URLError: {tekst}"
    if isinstance(error, TimeoutError):
        return f"TimeoutError: {error}"
    return f"{type(error).__name__}: {error}"


def _pary_naglowkow(naglowki):
    if naglowki is None:
        return []
    if hasattr(naglowki, "items"):
        return list(naglowki.items())
    return []


def _naglowki_limitu(naglowki) -> dict:
    """Date, Retry-After i x-ratelimit-*. Reszta nagłówków nie wchodzi do zapisu."""
    wybrane = {}
    for nazwa, wartosc in _pary_naglowkow(naglowki):
        klucz = str(nazwa).strip()
        niski = klucz.lower()
        if niski not in ("date", "retry-after") and not niski.startswith("x-ratelimit-"):
            continue
        tekst = _bez_sekretu(str(wartosc).replace("\r", " ").replace("\n", " ").strip())
        if not tekst:
            continue
        wybrane[klucz] = tekst[:120]
    return wybrane


def _odnotuj_status_limitu(status, naglowki) -> None:
    """Tylko próba bieżącego wątku. Publikacja śladu czeka na koniec pobrania."""
    proba = _proba_biezaca()
    if proba is None:
        return
    proba.status = status
    proba.naglowki_limitu = _naglowki_limitu(naglowki)


def retry_after_z_naglowka(naglowki) -> float | None:
    if naglowki is None or not hasattr(naglowki, "get"):
        return None
    raw = naglowki.get("Retry-After")
    if raw is None or str(raw).strip() == "":
        return None
    tekst = str(raw).strip()
    try:
        return max(0.0, float(tekst))
    except ValueError:
        pass
    try:
        moment = parsedate_to_datetime(tekst)
    except (TypeError, ValueError, OverflowError):
        return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (moment - datetime.now(timezone.utc)).total_seconds())


def _naglowek(naglowki, nazwa: str) -> str | None:
    if naglowki is None or not hasattr(naglowki, "get"):
        return None
    raw = naglowki.get(nazwa)
    if raw is None or str(raw).strip() == "":
        return None
    return str(raw).strip()


def reset_za_z_naglowka(naglowki) -> float | None:
    raw = _naglowek(naglowki, "x-ratelimit-reset")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw) - time.time())
    except ValueError:
        return None


def pozostalo_z_naglowka(naglowki) -> float | None:
    raw = _naglowek(naglowki, "x-ratelimit-remaining")
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _demo_wlaczone() -> bool:
    """Tylko COINGECKO_DEMO=1 wybiera bazę Demo. 0 i brak zmiennej zostają przy Pro."""
    return os.environ.get("COINGECKO_DEMO", "").strip() == "1"


def _odczytaj_interwal_coingecko(surowe: str) -> float:
    """Dodatnia, skończona liczba sekund. Zero, ujemna, inf i tekst odpadają."""
    try:
        wartosc = float(str(surowe).strip())
    except (TypeError, ValueError):
        raise ValueError(
            "COINGECKO_INTERWAL_S musi być dodatnią, skończoną liczbą"
        ) from None
    if not math.isfinite(wartosc) or wartosc <= 0:
        raise ValueError("COINGECKO_INTERWAL_S musi być dodatnią, skończoną liczbą")
    return wartosc


def interwal_coingecko() -> float:
    """Analyst: 1,5 s. Demo: 600 s. COINGECKO_INTERWAL_S ustawia takt niezależnie od API.

    Pusta zmienna zostawia domyślne. Próg świeżości czterech źródeł zostaje 2,5 s.
    """
    surowe = os.environ.get("COINGECKO_INTERWAL_S")
    if surowe is not None and surowe.strip() != "":
        return _odczytaj_interwal_coingecko(surowe)
    if _demo_wlaczone():
        return INTERWAL_COINGECKO_DEMO_S
    return INTERWAL_COINGECKO_S


def interwal_pobrania(nazwa: str) -> float:
    if nazwa == "Jupiter":
        return INTERWAL_JUPITER_S
    if nazwa == "CoinGecko":
        return interwal_coingecko()
    return INTERWAL_POBRANIA_S


def timeout_kraken() -> float:
    """Deadline tickera Krakena. Pusto zostawia 0,9 s. ``1.2`` jest wariantem testowym.

    Nie zmienia Jupitera, Binance, OKX, świec OHLC ani progu 2,5 s.
    """
    surowe = os.environ.get("KRAKEN_DEADLINE_S")
    if surowe is None or str(surowe).strip() == "":
        return TIMEOUT_POBRANIA_S
    tekst = str(surowe).strip().replace(",", ".")
    if tekst in {"0.9", "0.90"}:
        return TIMEOUT_POBRANIA_S
    if tekst in {"1.2", "1.20"}:
        return 1.2
    raise ValueError("KRAKEN_DEADLINE_S może być puste albo 1.2")


def timeout_pobrania(nazwa: str) -> float:
    if nazwa == "Binance":
        return TIMEOUT_BINANCE_S
    if nazwa == "OKX":
        return TIMEOUT_OKX_S
    if nazwa == "CoinGecko":
        return TIMEOUT_COINGECKO_S
    if nazwa == "Kraken":
        return timeout_kraken()
    return TIMEOUT_POBRANIA_S


def _okno_resetu(nazwa: str, wynik: dict) -> float | None:
    """Czekanie na reset okna Jupitera. None, gdy zostaje zwykły interwał."""
    if nazwa != "Jupiter":
        return None
    try:
        reset_za = None if wynik.get("reset_za") is None else max(0.0, float(wynik.get("reset_za")))
    except (TypeError, ValueError):
        return None
    if reset_za is None:
        return None
    try:
        pozostalo = None if wynik.get("pozostalo") is None else float(wynik.get("pozostalo"))
    except (TypeError, ValueError):
        pozostalo = None
    if str(wynik.get("blad") or "").startswith("HTTP 429") or (
        pozostalo is not None and pozostalo <= 0
    ):
        return reset_za + ZAPAS_OKNA_S
    return None


def _sekundy_tekst(wartosc: float) -> str:
    if wartosc == int(wartosc):
        return str(int(wartosc))
    return str(wartosc)


def plan_czekania(nazwa: str, wynik: dict, proba_429: int) -> tuple[float, str]:
    """Czas do następnego żądania i powód. Liczba zostaje taka jak dotychczas."""
    bazowe = interwal_pobrania(nazwa)
    harmonogram = "harmonogram " + _sekundy_tekst(bazowe) + " s"
    reset_za = wynik.get("reset_za")
    try:
        reset_za = None if reset_za is None else max(0.0, float(reset_za))
    except (TypeError, ValueError):
        reset_za = None
    if str(wynik.get("blad") or "").startswith("HTTP 429"):
        karanie = opoznienie_ponowienia(max(1, int(proba_429)), wynik.get("retry_after"))
        if wynik.get("retry_after") is None:
            powod = "HTTP 429, narastające opóźnienie"
        else:
            powod = "HTTP 429, Retry-After"
        if reset_za is not None and reset_za + ZAPAS_OKNA_S > karanie:
            return reset_za + ZAPAS_OKNA_S, "HTTP 429, x-ratelimit-reset plus zapas"
        return karanie, powod
    pozostalo = wynik.get("pozostalo")
    try:
        pozostalo = None if pozostalo is None else float(pozostalo)
    except (TypeError, ValueError):
        pozostalo = None
    # remaining ≥ 1: jest jeszcze legalny slot. Czekanie do resetu plus 1 s
    # wydłuża odstęp ponad próg 2,5 s. Reset plus zapas tylko przy braku slotu.
    if nazwa == "Jupiter" and pozostalo is not None and pozostalo <= 0 and reset_za is not None:
        czekanie = max(bazowe, reset_za + ZAPAS_OKNA_S)
        if reset_za + ZAPAS_OKNA_S > bazowe:
            return czekanie, "brak wolnego slotu, x-ratelimit-reset plus zapas"
        return czekanie, harmonogram
    return bazowe, harmonogram


def czekanie_po_odpowiedzi(nazwa: str, wynik: dict, proba_429: int) -> float:
    """Kolejna próba. Przy 429 zostaje Retry-After i narastające opóźnienie."""
    return plan_czekania(nazwa, wynik, proba_429)[0]


def odstep_coingecko(minelo: float, kara: float = 0.0) -> float:
    """Czekanie po odpowiedzi.

    Interwał liczy się od startu cyklu, więc odejmuje się czas już zużyty.
    Retry-After liczy się od otrzymania odpowiedzi i nie jest skracany
    o czas pobrania. Gdy jest dłuższy niż reszta interwału, wygrywa w całości.
    """
    try:
        kara_f = max(0.0, float(kara or 0.0))
    except (TypeError, ValueError):
        kara_f = 0.0
    try:
        minelo_f = max(0.0, float(minelo))
    except (TypeError, ValueError):
        minelo_f = 0.0
    zostalo_interwal = max(0.0, interwal_coingecko() - minelo_f)
    if kara_f > 0:
        return max(zostalo_interwal, kara_f)
    return zostalo_interwal


def zapytania_planu_coingecko() -> dict:
    """Pełny cykl: onchain i simple/price.

    Ponowienie to drugie i kolejne żądanie tego samego adresu w tym samym
    cyklu. Harmonogram go nie dokłada. Po HTTP 429 cykl czeka Retry-After,
    a następne żądanie liczy się już w kolejnym cyklu.
    """
    return {"zadania_http": 2, "ponowienia": 0}


def prognoza_coingecko(
    zadania_http: int | None = None,
    ponowienia: int | None = None,
    interwal_s: float | None = None,
    dni: int = DNI_PROGNOZY_COINGECKO,
) -> dict:
    """Zużycie = wszystkie żądania HTTP jednego cyklu, razem z ponowieniami, razy cykle."""
    plan = zapytania_planu_coingecko()
    zadania_n = plan["zadania_http"] if zadania_http is None else int(zadania_http)
    ponowienia_n = plan["ponowienia"] if ponowienia is None else int(ponowienia)
    if zadania_n < 0 or ponowienia_n < 0:
        raise ValueError("liczba żądań nie może być ujemna")
    if ponowienia_n > zadania_n:
        raise ValueError("ponowienia są częścią żądań cyklu")
    interwal = interwal_coingecko() if interwal_s is None else float(interwal_s)
    if interwal <= 0:
        raise ValueError("interwał musi być dodatni")
    dni_n = int(dni)
    cykle = (dni_n * 24 * 3600) / interwal
    zuzycie = zadania_n * cykle
    if zuzycie == int(zuzycie):
        zuzycie = int(zuzycie)
    if cykle == int(cykle):
        cykle = int(cykle)
    return {
        "zadania_http": zadania_n,
        "ponowienia": ponowienia_n,
        "na_cykl": zadania_n,
        "interwal_s": interwal,
        "dni": dni_n,
        "cykle": cykle,
        "zuzycie": zuzycie,
    }


def opoznienie_ponowienia(proba: int, retry_after: float | None = None) -> float:
    """Narastające opóźnienie po 429. Retry-After jest dolną granicą."""
    proba = max(1, int(proba))
    narastajace = min(60.0, 0.5 * (2 ** proba))
    if retry_after is None:
        return narastajace
    try:
        wymuszone = float(retry_after)
    except (TypeError, ValueError):
        return narastajace
    if wymuszone < 0:
        wymuszone = 0.0
    return max(narastajace, wymuszone)


def zrodla_do_pobrania(teraz: float, nastepne: dict, inflight) -> list[str]:
    due = []
    for nazwa, _url, _parser in SPECYFIKACJE:
        if nazwa in inflight:
            continue
        if teraz < nastepne.get(nazwa, 0.0):
            continue
        due.append(nazwa)
    return due


def _kolejnosc_url(nazwa: str, url_lub_lista) -> list[str]:
    urls = list(url_lub_lista if isinstance(url_lub_lista, (list, tuple)) else (url_lub_lista,))
    preferred = _udane_url.get(nazwa)
    if preferred in urls:
        urls.remove(preferred)
        urls.insert(0, preferred)
    return urls


def scal_kwotowanie(poprzednia: dict | None, wynik: dict, teraz: float | None = None) -> dict:
    """Błąd zostawia znacznik ostatniego poprawnego pobrania."""
    del teraz
    cena = wynik.get("cena")
    if _cena_ok(cena) and not wynik.get("blad") and not wynik.get("nieudane"):
        return {**wynik, "cena": float(cena), "blad": "", "nieudane": False}
    baza = dict(poprzednia or {})
    baza["zrodlo"] = wynik.get("zrodlo") or baza.get("zrodlo")
    baza["blad"] = wynik.get("blad") or "brak odpowiedzi"
    baza["nieudane"] = True
    if wynik.get("host"):
        baza["host"] = wynik["host"]
    baza.setdefault("cena", None)
    baza.setdefault("pobrano", None)
    return baza


class _LicznikHTTP:
    """Żądania jednego cyklu. Powtórzenie tego samego adresu jest ponowieniem."""

    def __init__(self):
        self.zadania = 0
        self.ponowienia = 0
        self._razy: dict[str, int] = {}

    def odnotuj(self, url: str) -> None:
        self._razy[url] = self._razy.get(url, 0) + 1
        if self._razy[url] > 1:
            self.ponowienia += 1
        self.zadania += 1
        with _lock:
            _liczniki["coingecko_zapytania"] = _liczniki.get("coingecko_zapytania", 0) + 1


def _sekret_coingecko() -> str:
    return os.environ.get("COINGECKO_API_KEY", "").strip()


def _bez_sekretu(tekst: str) -> str:
    sekret = _sekret_coingecko()
    if not sekret:
        return tekst
    czysty = tekst.replace(sekret, "[redacted]")
    zakodowany = quote(sekret, safe="")
    if zakodowany and zakodowany != sekret:
        czysty = czysty.replace(zakodowany, "[redacted]")
    return czysty


def _log_coingecko(wiadomosc: str, *, klucz: str | None = None) -> None:
    if klucz is not None:
        if _cg_stan_logu.get("klucz") == klucz:
            return
        _cg_stan_logu["klucz"] = klucz
    _dziennik_cg.info("%s", _bez_sekretu(wiadomosc))


def tryb_coingecko() -> str:
    demo = _demo_wlaczone()
    if not _sekret_coingecko():
        return "demo" if demo else "brak"
    return "demo" if demo else "analyst"


def _demo_coingecko(zrodlo: dict | None) -> bool:
    """Poza medianą: plan Demo albo COINGECKO_REFERENCYJNA=1, także przy Pro."""
    if os.environ.get("COINGECKO_REFERENCYJNA", "").strip() == "1":
        return True
    tryb = (zrodlo or {}).get("tryb") or tryb_coingecko()
    return tryb == "demo"


def baza_coingecko() -> str:
    if _demo_wlaczone():
        return COINGECKO_DEMO_BASE
    return COINGECKO_PRO_BASE


def naglowek_coingecko() -> str:
    if _demo_wlaczone():
        return COINGECKO_NAGLOWEK_DEMO
    return COINGECKO_NAGLOWEK_PRO


def url_coingecko_onchain(baza: str | None = None) -> str:
    korzen = (baza or baza_coingecko()).rstrip("/")
    return (
        f"{korzen}/onchain/simple/networks/solana/token_price/{SOL_MINT}"
        "?include_24hr_price_change=true"
    )


def url_coingecko_simple(baza: str | None = None) -> str:
    korzen = (baza or baza_coingecko()).rstrip("/")
    return f"{korzen}/simple/price?ids=solana&vs_currencies=usd&include_last_updated_at=true"


def _puste_coingecko() -> dict:
    klucz = _sekret_coingecko()
    return {
        "zrodlo": "CoinGecko",
        "cena": None,
        "blad": "niedostępne" if not klucz else "oczekuje",
        "nieudane": True,
        "dostepne": bool(klucz),
        "tryb": tryb_coingecko(),
        "pobrano": None,
        "atrybucja": ATRYBUCJA_COINGECKO,
    }


def scal_coingecko(poprzednia: dict | None, wynik: dict) -> dict:
    """Spóźniona, starsza albo błędna odpowiedź nie rusza ceny ani jej czasu."""
    baza = dict(poprzednia or {})
    cena = wynik.get("cena")
    poprawna = (
        not wynik.get("po_deadline")
        and not wynik.get("nieudane")
        and not wynik.get("blad")
        and _cena_ok(cena)
    )
    if poprawna:
        stary_handel = baza.get("ostatni_handel")
        nowy_handel = wynik.get("ostatni_handel")
        if (
            isinstance(stary_handel, int)
            and isinstance(nowy_handel, int)
            and nowy_handel < stary_handel
        ):
            return baza
        start = wynik.get("start")
        pobrano_baza = baza.get("pobrano")
        nowszy_handel = (
            isinstance(nowy_handel, int)
            and isinstance(stary_handel, int)
            and nowy_handel > stary_handel
        )
        if (
            start is not None
            and pobrano_baza is not None
            and float(start) < float(pobrano_baza)
            and not nowszy_handel
        ):
            return baza
        utrzymana = {
            "zrodlo": "CoinGecko",
            "cena": float(cena),
            "blad": "",
            "nieudane": False,
            "pobrano": wynik.get("pobrano"),
            "czas_utc": wynik.get("czas_utc"),
            "host": wynik.get("host") or baza.get("host") or "",
            "ostatni_handel": nowy_handel if isinstance(nowy_handel, int) else baza.get("ostatni_handel"),
            "zmiana_24h": wynik.get("zmiana_24h", baza.get("zmiana_24h")),
            "dostepne": True,
            "tryb": wynik.get("tryb") or baza.get("tryb") or tryb_coingecko(),
            "odniesienie_usd": baza.get("odniesienie_usd"),
            "odniesienie_at": baza.get("odniesienie_at"),
            "czas_pobrania_utc": wynik.get("czas_pobrania_utc") or wynik.get("czas_utc"),
            "zadania_http": wynik.get("zadania_http", baza.get("zadania_http")),
            "ponowienia": wynik.get("ponowienia", baza.get("ponowienia")),
            "atrybucja": ATRYBUCJA_COINGECKO,
        }
        if wynik.get("odniesienie_odswiezone"):
            ref_at = wynik.get("odniesienie_at")
            stary_ref = baza.get("odniesienie_at")
            ref_cena = wynik.get("odniesienie_usd")
            if isinstance(stary_ref, int) and isinstance(ref_at, int) and ref_at < stary_ref:
                pass
            elif _cena_ok(ref_cena):
                utrzymana["odniesienie_usd"] = float(ref_cena)
                utrzymana["odniesienie_at"] = ref_at if isinstance(ref_at, int) else None
        return _dopisz_znaczniki_cen(utrzymana)
    if wynik.get("stare"):
        return baza or _puste_coingecko()
    if _cena_ok(baza.get("cena")) and baza.get("pobrano") is not None:
        utrzymana = dict(baza)
        utrzymana["zrodlo"] = "CoinGecko"
        utrzymana["blad"] = _bez_sekretu(str(wynik.get("blad") or "brak odpowiedzi"))
        utrzymana["nieudane"] = True
        utrzymana["dostepne"] = bool(wynik.get("dostepne", baza.get("dostepne", False)))
        if wynik.get("tryb"):
            utrzymana["tryb"] = wynik["tryb"]
        if wynik.get("zadania_http") is not None:
            utrzymana["zadania_http"] = wynik.get("zadania_http")
            utrzymana["ponowienia"] = wynik.get("ponowienia")
        utrzymana["atrybucja"] = ATRYBUCJA_COINGECKO
        return _dopisz_znaczniki_cen(utrzymana)
    return _dopisz_znaczniki_cen({
        "zrodlo": "CoinGecko",
        "cena": None,
        "blad": _bez_sekretu(str(wynik.get("blad") or "niedostępne")),
        "nieudane": True,
        "pobrano": None,
        "czas_utc": None,
        "host": wynik.get("host") or "",
        "dostepne": bool(wynik.get("dostepne", False)),
        "tryb": wynik.get("tryb") or tryb_coingecko(),
        "ostatni_handel": None,
        "zmiana_24h": None,
        "odniesienie_usd": None,
        "odniesienie_at": None,
        "czas_pobrania_utc": None,
        "czas_aktualizacji_at": None,
        "czas_aktualizacji_utc": None,
        "zadania_http": wynik.get("zadania_http"),
        "ponowienia": wynik.get("ponowienia"),
        "atrybucja": ATRYBUCJA_COINGECKO,
    })


def _dopisz_znaczniki_cen(rekord: dict) -> dict:
    """Czas aktualizacji bierze się tylko z last_updated_at odniesienia.

    Ostatni handel zostaje osobno. Nie zastępuje czasu aktualizacji ceny.
    """
    ref_at = rekord.get("odniesienie_at")
    if isinstance(ref_at, int):
        rekord["czas_aktualizacji_at"] = ref_at
        rekord["czas_aktualizacji_utc"] = _utc_z_unix(ref_at)
    else:
        rekord["czas_aktualizacji_at"] = None
        rekord["czas_aktualizacji_utc"] = None
    handel = rekord.get("ostatni_handel")
    if isinstance(handel, int):
        rekord["czas_ostatniego_handlu_utc"] = _utc_z_unix(handel)
    else:
        rekord["czas_ostatniego_handlu_utc"] = None
    return rekord


def _czytaj_json_coingecko(url: str, naglowki: dict, koniec: float, otwieracz, licznik=None):
    zostalo = koniec - time.monotonic()
    if zostalo <= 0.05:
        raise _KoniecCzasu("koniec czasu pobrania")
    if licznik is not None:
        licznik.odnotuj(url)
    if otwieracz is not None:
        payload = otwieracz(url, timeout=zostalo, naglowki=naglowki)
        if time.monotonic() > koniec:
            raise _KoniecCzasu("koniec czasu pobrania")
        if isinstance(payload, OdpowiedzHTTP):
            return payload.dane
        return payload
    raw, _naglowki_odpowiedzi = _pobierz_surowe(
        url,
        None,
        zostalo,
        naglowki,
        _otwieracz_coingecko(),
    )
    if time.monotonic() > koniec:
        raise _KoniecCzasu("koniec czasu pobrania")
    return json.loads(raw.decode("utf-8"))


def _blad_coingecko(error: Exception, tryb: str, host: str, start: float, dostepne: bool) -> dict:
    retry_after = None
    po_deadline = isinstance(error, _KoniecCzasu) or _czy_nasz_deadline(error)
    if isinstance(error, HTTPError):
        blad = f"HTTP {error.code}"
        if error.code == 429:
            retry_after = retry_after_z_naglowka(getattr(error, "headers", None))
    else:
        blad = _bez_sekretu(_blad_pobrania(error))
    return {
        "zrodlo": "CoinGecko",
        "cena": None,
        "blad": blad,
        "nieudane": True,
        "po_deadline": po_deadline,
        "dostepne": dostepne,
        "tryb": tryb,
        "pobrano": None,
        "host": host,
        "start": start,
        "retry_after": retry_after,
    }


def pobierz_coingecko_raz(otwieracz=None, timeout: float | None = None) -> dict:
    """Jedno pobranie CoinGecko. Bez klucza nie wychodzi żądanie HTTP."""
    budzet = TIMEOUT_COINGECKO_S if timeout is None else float(timeout)
    tryb = tryb_coingecko()
    if not _sekret_coingecko():
        wynik = {
            "zrodlo": "CoinGecko",
            "cena": None,
            "blad": "niedostępne",
            "nieudane": True,
            "dostepne": False,
            "tryb": tryb,
            "pobrano": None,
            "zadania_http": 0,
            "ponowienia": 0,
        }
        with _lock:
            _cache["CoinGecko"] = scal_coingecko(_cache.get("CoinGecko"), wynik)
            zapisany = dict(_cache["CoinGecko"])
        _log_coingecko("CoinGecko niedostępne: brak COINGECKO_API_KEY", klucz="brak")
        return zapisany

    start = time.monotonic()
    koniec = start + budzet
    baza = baza_coingecko()
    url = url_coingecko_onchain(baza)
    url_ref = url_coingecko_simple(baza)
    sekret = _sekret_coingecko()
    if sekret in url or sekret in url_ref:
        raise RuntimeError("klucz CoinGecko nie może iść w URL")
    naglowki = {naglowek_coingecko(): sekret}
    host = urlparse(url).netloc
    licznik = _LicznikHTTP()
    try:
        payload = _czytaj_json_coingecko(url, naglowki, koniec, otwieracz, licznik)
        sparsowane = parsuj_coingecko_onchain(payload)
        teraz = time.monotonic()
        if teraz > koniec:
            raise _KoniecCzasu("koniec czasu pobrania")
        czas_pobrania = datetime.now(timezone.utc).isoformat(timespec="seconds")
        wynik = {
            "zrodlo": "CoinGecko",
            "cena": sparsowane["cena"],
            "zmiana_24h": sparsowane["zmiana_24h"],
            "ostatni_handel": sparsowane["ostatni_handel"],
            "blad": "",
            "nieudane": False,
            "dostepne": True,
            "tryb": tryb,
            "pobrano": teraz,
            "czas_utc": czas_pobrania,
            "czas_pobrania_utc": czas_pobrania,
            "host": host,
            "start": start,
        }
        if koniec - time.monotonic() > 0.2:
            try:
                odniesienie = _czytaj_json_coingecko(url_ref, naglowki, koniec, otwieracz, licznik)
                if time.monotonic() <= koniec:
                    proste = parsuj_coingecko_simple(odniesienie)
                    wynik["odniesienie_usd"] = proste["cena"]
                    wynik["odniesienie_at"] = proste["last_updated_at"]
                    wynik["odniesienie_odswiezone"] = True
            except Exception as error:
                retry = None
                if isinstance(error, HTTPError) and error.code == 429:
                    retry = retry_after_z_naglowka(getattr(error, "headers", None))
                    wynik["retry_after"] = retry
                    wynik["blad_odniesienia"] = "HTTP 429"
                _log_coingecko(
                    "CoinGecko odniesienie " + host + ": " + _bez_sekretu(_blad_pobrania(error))
                )
    except Exception as error:
        wynik = _blad_coingecko(error, tryb, host, start, True)
        _log_coingecko("CoinGecko błąd " + host + ": " + str(wynik.get("blad") or ""))
    wynik["zadania_http"] = licznik.zadania
    wynik["ponowienia"] = licznik.ponowienia
    with _lock:
        _cache["CoinGecko"] = scal_coingecko(_cache.get("CoinGecko"), wynik)
        zapisany = dict(_cache["CoinGecko"])
    if wynik.get("retry_after") is not None:
        zapisany = {**zapisany, "retry_after": wynik.get("retry_after")}
    if wynik.get("blad_odniesienia"):
        zapisany = {**zapisany, "blad_odniesienia": wynik.get("blad_odniesienia")}
    return zapisany


def _petla_coingecko() -> None:
    """Własny takt. Poza porównaniem co 400 ms i poza pobieraniem giełd."""
    while not _stop.is_set():
        t0 = time.monotonic()
        kara = 0.0
        try:
            wynik = pobierz_coingecko_raz()
            if wynik.get("retry_after") is not None or str(wynik.get("blad") or "").startswith("HTTP 429"):
                try:
                    kara = max(0.0, float(wynik.get("retry_after") or 0.0))
                except (TypeError, ValueError):
                    kara = 0.0
        except Exception as error:
            _log_coingecko("CoinGecko pętla: " + _bez_sekretu(_blad_pobrania(error)))
        zostalo = odstep_coingecko(time.monotonic() - t0, kara)
        if zostalo > 0 and _stop.wait(zostalo):
            return


def reset_quant_candle() -> None:
    """Czyści pamięć podręczną świec. Testy i start od zera."""
    global _cache_swiec, _ostatnie_pobranie_swiec
    with _lock:
        _cache_swiec = {}
        _ostatnie_pobranie_swiec = None
    reset_strategy_researcher()


def reset_strategy_researcher() -> None:
    """Czyści wewnętrzną historię świec i gotowy wynik badania. Testy."""
    global _historia_swiec, _cache_badacza, _cache_rsi
    with _lock:
        _historia_swiec = []
        _cache_badacza = {}
        _cache_rsi = {}


def widok_quant_candle() -> dict:
    """Wyłącznie pamięć podręczna. Odświeżenie strony nie woła HTTP."""
    with _lock:
        if not _cache_swiec:
            return pusty_widok()
        return dict(_cache_swiec)


def widok_strategy_researcher() -> dict:
    """Gotowy wynik badania. Odświeżenie strony nie woła HTTP i nie liczy od nowa."""
    with _lock:
        if not _cache_badacza:
            return strategy_researcher.pusty_widok()
        widok = dict(_cache_badacza)
    widok.pop("swiece", None)
    widok.pop("_historia", None)
    return widok


def widok_rsi_ema() -> dict:
    """Gotowy wynik RSI + EMA200. Odświeżenie strony nie woła HTTP i nie liczy od nowa."""
    with _lock:
        if not _cache_rsi:
            return rsi_ema.pusty_widok()
        widok = dict(_cache_rsi)
    widok.pop("swiece", None)
    widok.pop("_historia", None)
    return widok


def _kontekst_luk_badacza() -> tuple[dict, list]:
    """Ostatnie tickery i diagnostyka HTTP. Bez szeregu zsynchronizowanych kwotowań."""
    ticker = {nazwa: dict(_cache[nazwa]) for nazwa in ZRODLA_DECYZJI if nazwa in _cache}
    diagnostyka = list(_diagnostyka)
    return ticker, diagnostyka


def _otwieracz_swiec(otwieracz):
    if otwieracz is None or otwieracz is pobierz_z_naglowkami:
        return _pobierz_kraken_ohlc
    return otwieracz


def _klient_ohlc_przyjmuje_timeout(klient) -> bool:
    """Czy przekazać timeout przy pierwszym (i jedynym) wywołaniu HTTP."""
    try:
        parametry = inspect.signature(klient).parameters
    except (TypeError, ValueError):
        kod = getattr(klient, "__code__", None)
        if kod is None:
            return False
        return "timeout" in kod.co_varnames or bool(kod.co_flags & (0x04 | 0x08))
    return "timeout" in parametry or any(
        parametr.kind is inspect.Parameter.VAR_KEYWORD for parametr in parametry.values()
    )


def _wywolaj_klienta_ohlc(klient, url: str, timeout: float):
    """Jedno wywołanie klienta. timeout tylko gdy sygnatura go przyjmuje."""
    if _klient_ohlc_przyjmuje_timeout(klient):
        return klient(url, timeout=timeout)
    return klient(url)


def pobierz_swiece_raz(otwieracz=None, timeout: float | None = None, teraz=None, wymus: bool = False) -> dict:
    """Jedno pobranie OHLC. Poza porównaniem cen i poza gniazdem tickera Krakena."""
    global _cache_swiec, _ostatnie_pobranie_swiec, _historia_swiec, _cache_badacza, _cache_rsi
    klient = otwieracz or _pobierz_kraken_ohlc
    budzet = TIMEOUT_OHLC_S if timeout is None else float(timeout)
    with _lock:
        if (
            not wymus
            and _ostatnie_pobranie_swiec is not None
            and time.monotonic() - _ostatnie_pobranie_swiec < INTERWAL_POBRANIA_SWIEC_S
            and _cache_swiec
        ):
            return dict(_cache_swiec)
        _ostatnie_pobranie_swiec = time.monotonic()
    czas_pobrania = datetime.now(timezone.utc).isoformat(timespec="seconds")
    historia: list[dict] = []
    try:
        surowe = _wywolaj_klienta_ohlc(klient, _KRAKEN_OHLC, budzet)
        if isinstance(surowe, OdpowiedzHTTP):
            surowe = surowe.dane
    except Exception as error:
        widok = widok_bledu_pobrania(_blad_pobrania(error), czas_pobrania)
    else:
        try:
            widok = analizuj_swiece(surowe, teraz=teraz, czas_pobrania_utc=czas_pobrania)
            historia = list(zamkniete_z_payload(surowe, teraz=teraz).get("swiece") or [])
        except Exception as error:
            widok = widok_bledu_pobrania(_blad_pobrania(error), czas_pobrania)
            historia = []
    with _lock:
        ticker, diagnostyka = _kontekst_luk_badacza()
    badanie = strategy_researcher.zbadaj_formacje(
        historia,
        widok_swiec=widok,
        kwotowania_zsynchronizowane=None,
        ticker_ostatnie=ticker,
        diagnostyka_prob=diagnostyka,
        czas_analizy_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    badanie_rsi = rsi_ema.zbadaj(historia)
    stan, tekst = stan_agenta(widok)
    stan_b, tekst_b = strategy_researcher.stan_agenta(badanie)
    stan_r, tekst_r = rsi_ema.stan_agenta(badanie_rsi)
    with _lock:
        _historia_swiec = historia
        _cache_swiec = dict(widok)
        _cache_badacza = dict(badanie)
        _cache_rsi = dict(badanie_rsi)
        _ustaw_agenta("Quant Candle", stan, tekst)
        _ustaw_agenta("Strategy Researcher", stan_b, tekst_b)
        _ustaw_agenta("RSI + EMA200", stan_r, tekst_r)
        return dict(_cache_swiec)


def _petla_swiec(otwieracz=None) -> None:
    """Własny takt 60 s. Poza porównaniem co 400 ms i poza tickerem Krakena."""
    klient = _otwieracz_swiec(otwieracz)
    while not _stop.is_set():
        t0 = time.monotonic()
        try:
            pobierz_swiece_raz(otwieracz=klient, wymus=True)
        except Exception:
            pass
        zostalo = INTERWAL_POBRANIA_SWIEC_S - (time.monotonic() - t0)
        if zostalo > 0 and _stop.wait(zostalo):
            return


def reset_onchain_solana() -> None:
    """Czyści pamięć podręczną odczytu sieci. Testy i start od zera."""
    global _cache_onchain, _ostatnie_pobranie_onchain
    with _lock:
        _cache_onchain = {}
        _ostatnie_pobranie_onchain = None


def widok_onchain_solana(teraz=None) -> dict:
    """Wyłącznie pamięć podręczna. Odświeżenie strony nie woła HTTP."""
    with _lock:
        if not _cache_onchain:
            widok = onchain_solana.pusty_widok()
        else:
            widok = dict(_cache_onchain)
    return onchain_solana.odswiez_wiek(widok, teraz)


def _pule_z_pamieci():
    """Gotowa pamięć zakładki pul. Bez HTTP, nawet gdy wpis jest stary."""
    try:
        import zaufanie_ceny
    except ImportError:
        return None
    odczyt_pamieci = getattr(zaufanie_ceny, "odczyt_pamieci", None)
    if odczyt_pamieci is None:
        return None
    try:
        return odczyt_pamieci()
    except Exception:
        return None


def _moneta_sol_z_pamieci() -> dict | None:
    """Kopia SOL z już policzonej oceny. Bez skanera i bez RPC Shield."""
    with _lock:
        for moneta in _state.get("monety") or []:
            if isinstance(moneta, dict) and moneta.get("bazowy"):
                return dict(moneta)
    return None


class _PolaczenieHTTPOnchain(http.client.HTTPConnection):
    """TCP z wspólnym deadline. Osobne od tickerów i OHLC — bez keep-alive puli."""

    def connect(self):
        self.sock = _gniazdo_tls(self.host, self.port, self.timeout)
        koniec = _koniec_gniazda.get(self.sock)
        if koniec is None:
            koniec = _koniec_pobrania(self.timeout)
        fd = self.sock.fileno()
        budzik = _Budzik(fd, koniec)
        self._maly_budzik = budzik
        self._maly_koniec = koniec
        _budzik_gniazda[self.sock] = budzik
        _koniec_gniazda[self.sock] = koniec


class _ObslugaHTTPOnchain(HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PolaczenieHTTPOnchain, req)


_otwieracz_rpc_onchain_http = None


def _otwieracz_rpc_onchain():
    """Osobny opener. Nie współdzieli gniazda tickerów ani OHLC Krakena."""
    global _otwieracz_rpc_onchain_http
    if _otwieracz_rpc_onchain_http is None:
        _otwieracz_rpc_onchain_http = build_opener(
            ProxyHandler({}),
            _ObslugaHTTPOnchain(),
            _ObslugaTLS(),
        )
    return _otwieracz_rpc_onchain_http


def _pobierz_rpc_onchain(url: str, data: bytes | None = None, timeout: float = TIMEOUT_ONCHAIN_S):
    """Osobne połączenie. Jeden deadline: DNS, TCP, TLS, nagłówki i całe body."""
    koniec = _koniec_pobrania(timeout)
    poprzedni = _ustaw_deadline(koniec)
    zostalo = max(0.05, koniec - time.monotonic())
    zadanie = Request(
        url,
        data=data,
        method="POST" if data is not None else "GET",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "MalyPanel/1.0",
        },
    )
    try:
        odpowiedz = _otwieracz_rpc_onchain().open(zadanie, timeout=zostalo)
    except BaseException:
        _czysc_deadline(poprzedni)
        raise
    try:
        tresc = _odczytaj_odpowiedz(odpowiedz, koniec, limit=1_000_000)
    finally:
        _czysc_deadline(poprzedni)
        try:
            odpowiedz.close()
        except Exception:
            pass
    return json.loads(tresc.decode("utf-8"))


def _otwieracz_onchain(otwieracz):
    if otwieracz is None or otwieracz is pobierz_z_naglowkami or otwieracz is pobierz_json:
        return _pobierz_rpc_onchain
    return otwieracz


def _argumenty_klienta_rpc_onchain(klient, url: str, body: bytes, timeout: float):
    """Dopasowuje data/timeout do sygnatury. Bez wywołania klienta."""
    args = [url]
    kwargs: dict = {}
    try:
        parametry = list(inspect.signature(klient).parameters.values())
    except (TypeError, ValueError):
        kod = getattr(klient, "__code__", None)
        if kod is None:
            return [url], {"data": body, "timeout": timeout}
        nazwy = list(kod.co_varnames[: kod.co_argcount])
        if nazwy and nazwy[0] in ("self", "cls"):
            nazwy = nazwy[1:]
        zbior = set(nazwy)
        przyjmuje_var = bool(kod.co_flags & 0x08)
        przyjmuje_var_pos = bool(kod.co_flags & 0x04)
        if "data" in zbior or przyjmuje_var:
            kwargs["data"] = body
        elif przyjmuje_var_pos or (len(nazwy) >= 2 and nazwy[1] != "timeout"):
            args.append(body)
        if "timeout" in zbior or przyjmuje_var:
            kwargs["timeout"] = timeout
        return args, kwargs
    nazwy = {parametr.name for parametr in parametry}
    przyjmuje_var = any(
        parametr.kind is inspect.Parameter.VAR_KEYWORD for parametr in parametry
    )
    przyjmuje_var_pos = any(
        parametr.kind is inspect.Parameter.VAR_POSITIONAL for parametr in parametry
    )
    pozycyjne = [
        parametr
        for parametr in parametry
        if parametr.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    if "data" in nazwy or przyjmuje_var:
        kwargs["data"] = body
    else:
        pozostale = pozycyjne[1:]
        if pozostale and pozostale[0].name != "timeout":
            args.append(body)
        elif przyjmuje_var_pos:
            args.append(body)
    if "timeout" in nazwy or przyjmuje_var:
        kwargs["timeout"] = timeout
    return args, kwargs


def _klient_rpc_onchain(klient, url: str, body: bytes, timeout: float):
    """Jedno wywołanie. Argumenty dopasowane przed wywołaniem. TypeError kończy próbę."""
    args, kwargs = _argumenty_klienta_rpc_onchain(klient, url, body, timeout)
    return klient(*args, **kwargs)


def _wynik_rpc_onchain(surowe):
    if isinstance(surowe, OdpowiedzHTTP):
        return surowe.dane
    return surowe


def pobierz_onchain_raz(
    otwieracz=None,
    timeout: float | None = None,
    teraz=None,
    wymus: bool = False,
) -> dict:
    """Jedno pobranie getSlot + getBlockTime. Poza porównaniem cen. Bez globalnego zamka na HTTP."""
    global _cache_onchain, _ostatnie_pobranie_onchain
    klient = _otwieracz_onchain(otwieracz)
    budzet = TIMEOUT_ONCHAIN_S if timeout is None else float(timeout)
    with _lock:
        if (
            not wymus
            and _ostatnie_pobranie_onchain is not None
            and time.monotonic() - _ostatnie_pobranie_onchain < INTERWAL_POBRANIA_ONCHAIN_S
            and _cache_onchain
        ):
            return onchain_solana.odswiez_wiek(dict(_cache_onchain), teraz)
        _ostatnie_pobranie_onchain = time.monotonic()
    start = time.monotonic()
    koniec = start + max(0.05, budzet)
    czas_pobrania_unix = int(datetime.now(timezone.utc).timestamp())
    if teraz is not None:
        czas_pobrania_unix = onchain_solana._teraz_unix(teraz)
    url = onchain_solana.RPC_URL
    metody: list[str] = []
    zadania = 0
    slot_payload = None
    czas_payload = None
    blad_cyklu = ""
    slot = None
    poprzedni_deadline = _ustaw_deadline(koniec)
    try:
        pozostalo = koniec - time.monotonic()
        if pozostalo <= 0:
            raise TimeoutError("koniec czasu cyklu RPC przed getSlot")
        zadania += 1
        metody.append(onchain_solana.METODA_SLOT)
        surowe = _klient_rpc_onchain(
            klient, url, onchain_solana.zadanie_get_slot(), pozostalo
        )
        slot_payload = _wynik_rpc_onchain(surowe)
        slot, powod_slotu = onchain_solana.parsuj_slot(slot_payload)
        if slot is None:
            blad_cyklu = powod_slotu
        else:
            pozostalo = koniec - time.monotonic()
            if pozostalo <= 0.05:
                blad_cyklu = "limit czasu cyklu — pominięto getBlockTime"
            elif zadania >= onchain_solana.MAX_ZADAN_RPC:
                blad_cyklu = "limit dwóch żądań RPC — pominięto getBlockTime"
            else:
                zadania += 1
                metody.append(onchain_solana.METODA_CZAS_BLOKU)
                surowe_czas = _klient_rpc_onchain(
                    klient,
                    url,
                    onchain_solana.zadanie_get_block_time(slot),
                    pozostalo,
                )
                czas_payload = _wynik_rpc_onchain(surowe_czas)
    except Exception as error:
        blad_cyklu = onchain_solana.ukryj_sekret(
            _bez_sekretu(_blad_pobrania(error)),
            _sekret_coingecko(),
        )
    finally:
        _czysc_deadline(poprzedni_deadline)
    pule = _pule_z_pamieci()
    sol = _moneta_sol_z_pamieci()
    widok = onchain_solana.zbuduj_widok(
        slot_payload=slot_payload,
        czas_bloku_payload=czas_payload,
        zadania_rpc=zadania,
        metody=metody,
        czas_pobrania_unix=czas_pobrania_unix,
        teraz=teraz if teraz is not None else czas_pobrania_unix,
        blad_cyklu=blad_cyklu,
        pule_cache=pule,
        moneta_sol=sol,
        zrodlo_adres=onchain_solana.adres_rpc_diagnostyka(url),
    )
    stan, tekst = onchain_solana.stan_agenta(widok)
    with _lock:
        _cache_onchain = dict(widok)
        _ustaw_agenta("On-chain Solana", stan, tekst)
        return dict(_cache_onchain)


def _petla_onchain(otwieracz=None) -> None:
    """Własny takt 60 s. Poza porównaniem co 400 ms, poza OHLC i poza tickerami."""
    klient = _otwieracz_onchain(otwieracz)
    while not _stop.is_set():
        t0 = time.monotonic()
        try:
            pobierz_onchain_raz(otwieracz=klient, wymus=True)
        except Exception:
            pass
        zostalo = INTERWAL_POBRANIA_ONCHAIN_S - (time.monotonic() - t0)
        if zostalo > 0 and _stop.wait(zostalo):
            return


def _pobierz_zrodlo(nazwa: str, url_lub_lista, parser_nazwa: str, otwieracz, timeout: float):
    """Jedno pobranie. DNS, TCP, TLS, nagłówki, całe body i zapasowy URL mają jeden deadline."""
    parser = _PARSERY[parser_nazwa]
    urls = _kolejnosc_url(nazwa, url_lub_lista)
    blad = "brak odpowiedzi"
    retry_after = None
    reset_za = None
    pozostalo = None
    budzet = _sekundy(timeout, domyslny=0.0)
    start = time.monotonic()
    koniec = start + budzet
    _watek_deadline.proba = _ProbaPobrania(nazwa, budzet, start, koniec)
    poprzedni_deadline = _ustaw_deadline(koniec)
    if otwieracz is pobierz_z_naglowkami and nazwa == "Binance":
        otwieracz = _pobierz_binance_utrzymane
    elif otwieracz is pobierz_z_naglowkami and nazwa == "Kraken":
        otwieracz = _pobierz_kraken_utrzymane
    elif otwieracz is pobierz_z_naglowkami and nazwa == "Jupiter":
        otwieracz = _pobierz_jupiter_utrzymane
    wynik = None
    try:
        wynik = _pobierz_zrodlo_do_deadline(
            nazwa, parser, urls, otwieracz, koniec, blad, retry_after, reset_za, pozostalo
        )
        return wynik
    finally:
        _czysc_deadline(poprzedni_deadline)
        _zapisz_probe(wynik)
        _watek_deadline.proba = None


def _pobierz_zrodlo_do_deadline(
    nazwa, parser, urls, otwieracz, koniec, blad, retry_after, reset_za, pozostalo
):
    poprzedni_blad = ""
    for url in urls:
        _resetuj_etap_url(poprzedni_blad)
        zostalo = koniec - time.monotonic()
        if zostalo <= 0.05:
            blad = "deadline: koniec czasu pobrania"
            _przerwij_etap("deadline")
            break
        try:
            surowe = otwieracz(url, timeout=zostalo)
            naglowki = None
            if isinstance(surowe, OdpowiedzHTTP):
                naglowki = surowe.naglowki
                surowe = surowe.dane
            cena = parser(surowe)
            if not _cena_ok(cena):
                raise ValueError("cena nie jest skończoną liczbą dodatnią")
            teraz = time.monotonic()
            if teraz > koniec:
                blad = "deadline: koniec czasu pobrania"
                _przerwij_etap("deadline")
                break
            _udane_url[nazwa] = url
            return {
                "zrodlo": nazwa,
                "cena": cena,
                "blad": "",
                "nieudane": False,
                "host": urlparse(url).netloc,
                "pobrano": teraz,
                "czas_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "retry_after": None,
                "reset_za": reset_za_z_naglowka(naglowki),
                "pozostalo": pozostalo_z_naglowka(naglowki),
            }
        except HTTPError as error:
            naglowki = getattr(error, "headers", None)
            blad = f"HTTP {error.code}"
            retry_after = retry_after_z_naglowka(naglowki) if error.code == 429 else None
            reset_za = reset_za_z_naglowka(naglowki)
            pozostalo = pozostalo_z_naglowka(naglowki)
            poprzedni_blad = blad
            continue
        except Exception as error:
            blad = _blad_pobrania(error)
            retry_after = None
            reset_za = None
            pozostalo = None
            poprzedni_blad = blad
            continue
    return {
        "zrodlo": nazwa,
        "cena": None,
        "blad": blad,
        "nieudane": True,
        "host": urlparse(urls[0]).netloc,
        "pobrano": None,
        "czas_utc": None,
        "retry_after": retry_after,
        "reset_za": reset_za,
        "pozostalo": pozostalo,
    }


def pobierz_ceny_raz(otwieracz=None, timeout: float = 0.8) -> dict[str, dict]:
    otwieracz = otwieracz or pobierz_json
    with ThreadPoolExecutor(max_workers=len(SPECYFIKACJE)) as pool:
        future = [
            pool.submit(_pobierz_zrodlo, nazwa, url, parser, otwieracz, timeout)
            for nazwa, url, parser in SPECYFIKACJE
        ]
        wyniki = [item.result() for item in future]
    return {item["zrodlo"]: item for item in wyniki}


def _do_sygnalu(zrodlo: dict, teraz: float, prog_s: float | None = None) -> tuple[bool, float | None]:
    """Świeża cena: dodatnia, bez błędu, nie starsza niż próg.

    Domyślny próg to SWIEZOSC_S (2,5 s). CoinGecko w /health podaje własny interwał.
    """
    prog = SWIEZOSC_S if prog_s is None else prog_s
    cena = zrodlo.get("cena")
    if not _cena_ok(cena):
        cena = None
    pobrano = zrodlo.get("pobrano")
    wiek = None if pobrano is None or cena is None else teraz - pobrano
    prog_ok = (
        isinstance(prog, (int, float))
        and not isinstance(prog, bool)
        and math.isfinite(prog)
    )
    nadaje = (
        cena is not None
        and wiek is not None
        and prog_ok
        and wiek <= prog
        and not zrodlo.get("nieudane")
        and not zrodlo.get("blad")
    )
    return nadaje, wiek


def _opis_wstrzymania(nazwa: str, zrodlo: dict, wiek: float | None, nadaje: bool) -> str | None:
    if nadaje:
        return None
    blad = zrodlo.get("blad") or ""
    if blad:
        if wiek is None:
            return f"{nazwa}: {blad}, brak poprawnej ceny"
        return f"{nazwa}: {blad}, wiek od ostatniej poprawnej ceny {round(wiek * 1000)} ms"
    if wiek is None:
        return f"{nazwa}: brak poprawnej ceny"
    return f"{nazwa}: nieświeża, wiek {round(wiek * 1000)} ms"


def _prog_widoku_coingecko() -> float | None:
    """Próg etykiety na ekranie. Osobno od progu 2,5 s używanego do sygnału."""
    try:
        prog = float(interwal_coingecko())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(prog) or prog <= 0:
        return None
    return prog


def _dopisz_widok_zrodla(
    cel: dict,
    zrodlo: dict,
    *,
    cena,
    wiek: float | None,
    aktualne: bool,
    referencyjna: bool,
    coingecko: bool,
) -> None:
    pola = pola_widoku(
        cena_ok=_cena_ok(cena),
        blad=zrodlo.get("blad") or "",
        aktualne=aktualne,
        referencyjna=referencyjna,
        coingecko=coingecko,
        wiek_s=wiek,
        pobrano_utc=zrodlo.get("czas_pobrania_utc") or zrodlo.get("czas_utc"),
    )
    cel.update(pola)


def ocen_radar(ceny: dict, teraz: float | None = None) -> dict:
    teraz = time.monotonic() if teraz is None else teraz
    wiersze = []
    do_mediany = []
    powody = []
    swieze_cex = 0
    coingecko_zrodlo: dict = {}
    for nazwa in ("Binance", "OKX", "Kraken", "CoinGecko"):
        zrodlo = ceny.get(nazwa) or {}
        if nazwa == "CoinGecko" and not zrodlo:
            zrodlo = _puste_coingecko()
        if nazwa == "CoinGecko":
            coingecko_zrodlo = zrodlo
        cena = zrodlo.get("cena")
        swieza, wiek = _do_sygnalu(zrodlo, teraz)
        referencyjna = nazwa == "CoinGecko" and _demo_coingecko(zrodlo)
        if swieza and nazwa != "CoinGecko":
            swieze_cex += 1
        if swieza and not referencyjna:
            do_mediany.append(cena)
        if nazwa != "CoinGecko":
            powod = _opis_wstrzymania(nazwa, zrodlo, wiek, swieza)
            if powod:
                powody.append(powod)
        if nazwa == "CoinGecko":
            prog = _prog_widoku_coingecko()
            aktualne = _do_sygnalu(zrodlo, teraz, prog)[0] if prog is not None else False
        else:
            aktualne = swieza
        wiersz = {
            "zrodlo": nazwa,
            "cena": cena,
            "swieza": swieza,
            "wiek_ms": None if wiek is None else round(wiek * 1000),
            "blad": zrodlo.get("blad") or "",
            "host": zrodlo.get("host") or "",
        }
        if nazwa == "CoinGecko":
            wiersz["atrybucja"] = ATRYBUCJA_COINGECKO
            wiersz["referencyjna"] = referencyjna
            wiersz["czas_pobrania_utc"] = zrodlo.get("czas_pobrania_utc")
            wiersz["czas_aktualizacji_utc"] = zrodlo.get("czas_aktualizacji_utc")
            wiersz["czas_ostatniego_handlu_utc"] = zrodlo.get("czas_ostatniego_handlu_utc")
        _dopisz_widok_zrodla(
            wiersz,
            zrodlo,
            cena=cena,
            wiek=wiek,
            aktualne=aktualne,
            referencyjna=referencyjna,
            coingecko=nazwa == "CoinGecko",
        )
        wiersze.append(wiersz)

    jupiter = ceny.get("Jupiter") or {}
    jup_cena = jupiter.get("cena")
    jup_swieza, jup_wiek = _do_sygnalu(jupiter, teraz)
    widok_jup: dict = {}
    _dopisz_widok_zrodla(
        widok_jup,
        jupiter,
        cena=jup_cena,
        wiek=jup_wiek,
        aktualne=jup_swieza,
        referencyjna=False,
        coingecko=False,
    )
    powod_jup = _opis_wstrzymania("Jupiter", jupiter, jup_wiek, jup_swieza)
    if powod_jup:
        powody.insert(0, powod_jup)
    swieze = jup_swieza and swieze_cex == 3
    mediana = median(do_mediany) if swieze else None
    luka = None
    if swieze and _cena_ok(jup_cena) and _cena_ok(mediana):
        luka = (jup_cena - mediana) / mediana
        if not math.isfinite(luka):
            luka = None
    for wiersz in wiersze:
        if jup_swieza and wiersz["swieza"] and _cena_ok(jup_cena) and _cena_ok(wiersz["cena"]):
            roznica = (jup_cena - wiersz["cena"]) / wiersz["cena"]
            wiersz["luka"] = roznica if math.isfinite(roznica) else None
        else:
            wiersz["luka"] = None
    return {
        "jupiter": jup_cena,
        "jupiter_swieza": jup_swieza,
        "jupiter_wiek_ms": None if jup_wiek is None else round(jup_wiek * 1000),
        "jupiter_wiek_tekst": widok_jup["wiek_tekst"],
        "jupiter_stan_kod": widok_jup["stan_kod"],
        "jupiter_stan_opis": widok_jup["stan_opis"],
        "jupiter_stan_szczegol": widok_jup["stan_szczegol"],
        "jupiter_pobrano_utc": widok_jup["pobrano_utc"],
        "jupiter_blad": jupiter.get("blad") or "",
        "jupiter_host": jupiter.get("host") or "",
        "mediana_cex": mediana,
        "luka": luka,
        "wynik_luki": wynik_luki(luka),
        "swieze": swieze,
        "powod_wstrzymania": "; ".join(powody),
        "zrodla": wiersze,
        "coingecko": _widok_coingecko(coingecko_zrodlo),
    }


def _cena_z_radaru(radar: dict, nazwa: str):
    if nazwa == "Jupiter":
        return radar.get("jupiter")
    for wiersz in radar.get("zrodla") or []:
        if wiersz.get("zrodlo") == nazwa:
            return wiersz.get("cena")
    return None


def validator(ceny: dict, teraz: float | None = None) -> dict:
    """Poprawność, błąd i świeżość danych do decyzji SOL.

    Woła ocen_radar i nie wysyła HTTP. Próg świeżości zostaje w SWIEZOSC_S.
    CoinGecko referencyjne nie blokuje porównania.
    """
    radar = ocen_radar(ceny, teraz=teraz)
    braki = [nazwa for nazwa in ZRODLA_DECYZJI if not _cena_ok(_cena_z_radaru(radar, nazwa))]
    powod = radar.get("powod_wstrzymania") or ""
    if braki:
        dopisek = "brak dodatniej, skończonej ceny: " + ", ".join(braki)
        if dopisek not in powod:
            powod = dopisek if not powod else powod + "; " + dopisek
    przechodzi = (
        not braki
        and bool(radar.get("swieze"))
        and _liczba(radar.get("luka")) is not None
    )
    if not przechodzi and not powod:
        powod = "ceny błędne albo nieświeże"
    radar["validator"] = {
        "kontrola": "PRZECHODZI" if przechodzi else "BLOKADA",
        "powod": "" if przechodzi else powod,
        "prog_s": SWIEZOSC_S,
        "zrodla": list(ZRODLA_DECYZJI),
    }
    return radar


def _tekst_validatora(radar: dict) -> tuple[str, str]:
    widok = radar.get("validator") or {}
    if widok.get("kontrola") == "PRZECHODZI":
        prog = f"{SWIEZOSC_S:.1f}".replace(".", ",")
        return (
            "AKTYWNY",
            "Kontrola PRZECHODZI. Cztery ceny dodatnie, skończone i świeże. Próg "
            + prog
            + " s. CoinGecko referencyjne nie blokuje porównania.",
        )
    powod = widok.get("powod") or "ceny błędne albo nieświeże"
    return "BLOKADA", "Kontrola BLOKADA. Powód: " + powod


def _komplet_cen_sol(radar: dict) -> bool:
    return (
        bool(radar.get("swieze"))
        and _liczba(radar.get("luka")) is not None
        and all(_cena_ok(_cena_z_radaru(radar, nazwa)) for nazwa in ZRODLA_DECYZJI)
    )


def _blokada_danych_sol(radar: dict) -> str:
    """Powód odmowy, gdy dane SOL nie nadają się do decyzji. Pusty, gdy nadają się."""
    widok = radar.get("validator") or {}
    if widok.get("kontrola") == "BLOKADA":
        return widok.get("powod") or "Validator blokuje dane SOL."
    if widok.get("kontrola") == "PRZECHODZI":
        return ""
    if radar.get("swieze") is False:
        return radar.get("powod_wstrzymania") or "ceny błędne albo nieświeże"
    if _komplet_cen_sol(radar):
        return ""
    if not radar:
        return "brak danych SOL"
    return "brak zakończonej kontroli danych SOL"


def _widok_coingecko(zrodlo: dict | None) -> dict:
    zrodlo = zrodlo or {}
    plan = prognoza_coingecko()
    tryb = zrodlo.get("tryb") or tryb_coingecko()
    return {
        "dostepne": bool(zrodlo.get("dostepne")),
        "tryb": tryb,
        "referencyjna": _demo_coingecko(zrodlo),
        "odniesienie_usd": zrodlo.get("odniesienie_usd"),
        "zmiana_24h": zrodlo.get("zmiana_24h"),
        "czas_pobrania_utc": zrodlo.get("czas_pobrania_utc"),
        "czas_aktualizacji_utc": _utc_z_unix(zrodlo.get("odniesienie_at"))
        if isinstance(zrodlo.get("odniesienie_at"), int)
        else None,
        "czas_ostatniego_handlu_utc": _utc_z_unix(zrodlo.get("ostatni_handel"))
        if isinstance(zrodlo.get("ostatni_handel"), int)
        else zrodlo.get("czas_ostatniego_handlu_utc"),
        "interwal_s": plan["interwal_s"],
        "zadania_na_cykl": plan["zadania_http"],
        "ponowienia_na_cykl": plan["ponowienia"],
        "zadania_ostatni_cykl": zrodlo.get("zadania_http"),
        "ponowienia_ostatni_cykl": zrodlo.get("ponowienia"),
        "prognoza_31d": plan["zuzycie"],
        "atrybucja": ATRYBUCJA_COINGECKO,
    }


def nowy_pomiar_swiezosci() -> dict:
    return {
        "start_mono": None,
        "start_utc": None,
        "koniec_startu": None,
        "byl_komplet": False,
        "oceny": 0,
        "oceny_swieze": 0,
        "oceny_start": 0,
        "oceny_jakosc": 0,
        "oceny_bez_sygnalu": 0,
        "oceny_sygnal": 0,
        "przerwy": 0,
        "zamkniete_czas_s": 0.0,
        "najdluzsza_s": 0.0,
        "najdluzsza_przyczyna": "",
        "otwarta_od": None,
        "otwarta_przyczyna": "",
        "zrodla": {},
        "przyczyny": {},
        "rownoczesne": {
            "bledy": {"zamkniete_czas_s": 0.0, "otwarta_od": None, "otwarcia": 0},
            "nieswieze": {"zamkniete_czas_s": 0.0, "otwarta_od": None, "otwarcia": 0},
            "zestawienia": {},
            "aktywne_zestawienie": "",
        },
        "jupiter_diag": {
            "nieswiezosc_reset": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "blad_pobrania": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "nakladanie": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "harmonogram": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "oczekiwanie_uruchomienia": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "oczekiwanie_polaczenia": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "trwajace_pobranie": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "nieznany": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
            "nakladanie_przyczyn": {"zamkniete_czas_s": 0.0, "otwarta_od": None},
        },
    }


def klucz_przyczyny(nazwa: str, blad: str, wiek_ms, swieza: bool) -> str:
    if swieza:
        return ""
    tekst = str(blad or "").strip()
    if tekst.startswith("HTTP"):
        czesci = tekst.split()
        kod = czesci[1] if len(czesci) > 1 else tekst
        return f"{nazwa}: HTTP {kod}"
    if tekst.startswith("URLError"):
        return f"{nazwa}: URLError"
    if tekst.startswith("deadline"):
        return f"{nazwa}: deadline"
    if tekst.startswith("rozłączenie"):
        return f"{nazwa}: rozłączenie"
    if tekst.startswith("TimeoutError"):
        return f"{nazwa}: TimeoutError"
    if tekst:
        return f"{nazwa}: {tekst.split(',')[0][:80]}"
    if wiek_ms is None:
        return f"{nazwa}: brak poprawnej ceny"
    return f"{nazwa}: nieświeża"


def _stany_zrodel(radar: dict) -> list[tuple[str, bool, str]]:
    stany = [(
        "Jupiter",
        bool(radar.get("jupiter_swieza")),
        klucz_przyczyny("Jupiter", radar.get("jupiter_blad") or "", radar.get("jupiter_wiek_ms"), bool(radar.get("jupiter_swieza"))),
    )]
    for wiersz in radar.get("zrodla") or []:
        nazwa = str(wiersz.get("zrodlo") or "")
        if not nazwa or nazwa == "CoinGecko":
            continue
        swieza = bool(wiersz.get("swieza"))
        stany.append((
            nazwa,
            swieza,
            klucz_przyczyny(nazwa, wiersz.get("blad") or "", wiersz.get("wiek_ms"), swieza),
        ))
    return stany


def _domknij_odcinek(rekord: dict, teraz: float) -> float:
    start = rekord.get("otwarta_od")
    if start is None:
        return 0.0
    czas = max(0.0, teraz - start)
    rekord["zamkniete_czas_s"] = float(rekord.get("zamkniete_czas_s") or 0.0) + czas
    rekord["otwarta_od"] = None
    return czas


def _otworz_przyczyne(pomiar: dict, klucz: str, teraz: float) -> None:
    if not klucz:
        return
    przyczyny = pomiar.setdefault("przyczyny", {})
    rekord = przyczyny.setdefault(klucz, {"przerwy": 0, "zamkniete_czas_s": 0.0, "otwarta_od": None})
    if rekord["otwarta_od"] is None:
        rekord["otwarta_od"] = teraz
        rekord["przerwy"] += 1


def _dopisz_zrodla(pomiar: dict, radar: dict, teraz: float) -> None:
    """Czas źródła i przyczyny. Nie dodaje się do łącznego czasu niedostępności."""
    zrodla = pomiar.setdefault("zrodla", {})
    for nazwa, swieza, klucz in _stany_zrodel(radar):
        rekord = zrodla.setdefault(nazwa, {
            "przerwy": 0,
            "zamkniete_czas_s": 0.0,
            "otwarta_od": None,
            "przyczyna": "",
        })
        if swieza:
            if rekord["otwarta_od"] is not None:
                _domknij_odcinek(pomiar["przyczyny"].get(rekord["przyczyna"], {}), teraz)
                _domknij_odcinek(rekord, teraz)
                rekord["przyczyna"] = ""
            continue
        if rekord["otwarta_od"] is None:
            rekord["otwarta_od"] = teraz
            rekord["przerwy"] += 1
            rekord["przyczyna"] = klucz
            _otworz_przyczyne(pomiar, klucz, teraz)
            continue
        if rekord["przyczyna"] != klucz:
            _domknij_odcinek(pomiar["przyczyny"].get(rekord["przyczyna"], {}), teraz)
            rekord["przyczyna"] = klucz
            _otworz_przyczyne(pomiar, klucz, teraz)


def _klucz_to_blad(klucz: str) -> bool:
    if ": " not in str(klucz or ""):
        return False
    reszta = str(klucz).split(": ", 1)[1]
    return reszta not in ("nieświeża", "brak poprawnej ceny")


def _aktualizuj_otwarcie(rekord: dict, aktywny: bool, teraz: float) -> None:
    if aktywny:
        if rekord.get("otwarta_od") is None:
            rekord["otwarta_od"] = teraz
            rekord["otwarcia"] = int(rekord.get("otwarcia") or 0) + 1
        return
    if rekord.get("otwarta_od") is not None:
        _domknij_odcinek(rekord, teraz)


def _dopisz_rownoczesnosc(pomiar: dict, stany: list[tuple[str, bool, str]], teraz: float) -> None:
    """Czas, gdy błąd albo nieświeżość dotyczy więcej niż jednego źródła."""
    blok = pomiar.setdefault("rownoczesne", {
        "bledy": {"zamkniete_czas_s": 0.0, "otwarta_od": None, "otwarcia": 0},
        "nieswieze": {"zamkniete_czas_s": 0.0, "otwarta_od": None, "otwarcia": 0},
        "zestawienia": {},
        "aktywne_zestawienie": "",
    })
    z_bledem = [nazwa for nazwa, _swieza, klucz in stany if _klucz_to_blad(klucz)]
    nieswieze = [nazwa for nazwa, swieza, _klucz in stany if not swieza]
    _aktualizuj_otwarcie(blok["bledy"], len(z_bledem) >= 2, teraz)
    _aktualizuj_otwarcie(blok["nieswieze"], len(nieswieze) >= 2, teraz)
    klucz = "+".join(z_bledem) if len(z_bledem) >= 2 else ""
    zestawienia = blok.setdefault("zestawienia", {})
    poprzedni = str(blok.get("aktywne_zestawienie") or "")
    if poprzedni != klucz and poprzedni:
        _domknij_odcinek(zestawienia.get(poprzedni, {}), teraz)
    if klucz and klucz not in zestawienia and len(zestawienia) < 16:
        zestawienia[klucz] = {"zamkniete_czas_s": 0.0, "otwarta_od": None, "otwarcia": 0}
    if klucz in zestawienia:
        _aktualizuj_otwarcie(zestawienia[klucz], True, teraz)
    elif poprzedni and poprzedni in zestawienia and poprzedni != klucz:
        _aktualizuj_otwarcie(zestawienia[poprzedni], False, teraz)
    blok["aktywne_zestawienie"] = klucz if klucz in zestawienia else ""


def _aktualizuj_odcinek(rekord: dict, aktywny: bool, teraz: float) -> None:
    if aktywny:
        if rekord.get("otwarta_od") is None:
            rekord["otwarta_od"] = teraz
        return
    if rekord.get("otwarta_od") is not None:
        _domknij_odcinek(rekord, teraz)


def flagi_przerwy_jupiter(
    swieza: bool,
    blad: str,
    reset_do,
    teraz: float,
    w_locie: bool,
    faza: str,
) -> dict:
    """Przyczyny nieświeżości Jupitera. Świeża cena nie włącza żadnej.

    Zadanie w `_inflight` z pustą fazą czeka na uruchomienie wątku.
    Faza ``polaczenie`` to blokada gniazda, ``pobranie`` to pobranie
    już rozpoczęte. Inna kombinacja jest nieznana i nie wchodzi
    do harmonogramu. Reset i błąd mogą nachodzić na te stany.
    """
    puste = {
        "harmonogram": False,
        "reset_limitu": False,
        "oczekiwanie_uruchomienia": False,
        "oczekiwanie_polaczenia": False,
        "trwajace_pobranie": False,
        "blad_pobrania": False,
        "nieznany": False,
    }
    if swieza:
        return puste
    faza_txt = str(faza or "")
    reset = reset_do is not None and teraz < float(reset_do)
    blad_aktywny = bool(str(blad or "").strip())
    uruchomienie = bool(w_locie) and faza_txt == ""
    polaczenie = bool(w_locie) and faza_txt == "polaczenie"
    pobranie = bool(w_locie) and faza_txt == "pobranie"
    znana_faza = (not w_locie and faza_txt == "") or uruchomienie or polaczenie or pobranie
    nieznany = not znana_faza
    harmonogram = (
        not reset
        and not blad_aktywny
        and not w_locie
        and faza_txt == ""
        and not nieznany
    )
    return {
        "harmonogram": harmonogram,
        "reset_limitu": reset,
        "oczekiwanie_uruchomienia": uruchomienie,
        "oczekiwanie_polaczenia": polaczenie,
        "trwajace_pobranie": pobranie,
        "blad_pobrania": blad_aktywny,
        "nieznany": nieznany,
    }


def _dopisz_jupiter_diag(pomiar: dict, radar: dict, teraz: float) -> None:
    """Czas Jupitera z pętli 400 ms. Nie wysyła zapytań."""
    puste = {"zamkniete_czas_s": 0.0, "otwarta_od": None}
    diag = pomiar.setdefault("jupiter_diag", {})
    for klucz in (
        "nieswiezosc_reset",
        "blad_pobrania",
        "nakladanie",
        "harmonogram",
        "oczekiwanie_uruchomienia",
        "oczekiwanie_polaczenia",
        "trwajace_pobranie",
        "nieznany",
        "nakladanie_przyczyn",
    ):
        diag.setdefault(klucz, dict(puste))
    swieza = bool(radar.get("jupiter_swieza"))
    blad = str(radar.get("jupiter_blad") or "").strip()
    reset_do = _jupiter_reset_do
    czeka_reset = reset_do is not None and teraz < float(reset_do)
    nieswiezy_reset = (not swieza) and czeka_reset
    blad_aktywny = bool(blad)
    _aktualizuj_odcinek(diag["nieswiezosc_reset"], nieswiezy_reset, teraz)
    _aktualizuj_odcinek(diag["blad_pobrania"], blad_aktywny, teraz)
    _aktualizuj_odcinek(diag["nakladanie"], nieswiezy_reset and blad_aktywny, teraz)
    flagi = flagi_przerwy_jupiter(
        swieza,
        blad,
        reset_do,
        teraz,
        "Jupiter" in _inflight,
        _jupiter_faza,
    )
    _aktualizuj_odcinek(diag["harmonogram"], flagi["harmonogram"], teraz)
    _aktualizuj_odcinek(diag["oczekiwanie_uruchomienia"], flagi["oczekiwanie_uruchomienia"], teraz)
    _aktualizuj_odcinek(diag["oczekiwanie_polaczenia"], flagi["oczekiwanie_polaczenia"], teraz)
    _aktualizuj_odcinek(diag["trwajace_pobranie"], flagi["trwajace_pobranie"], teraz)
    _aktualizuj_odcinek(diag["nieznany"], flagi["nieznany"], teraz)
    _aktualizuj_odcinek(
        diag["nakladanie_przyczyn"],
        sum(1 for aktywny in flagi.values() if aktywny) >= 2,
        teraz,
    )


def _najdluzsza_przerwa(pomiar: dict, czas: float, przyczyna: str) -> None:
    if czas > pomiar["najdluzsza_s"] or not pomiar["najdluzsza_przyczyna"]:
        pomiar["najdluzsza_s"] = czas
        pomiar["najdluzsza_przyczyna"] = przyczyna


def dopisz_pomiar_swiezosci(pomiar: dict, radar: dict, teraz: float, czas_utc: str) -> None:
    """Jedna ocena pętli 400 ms. Nie wysyła zapytań HTTP."""
    if pomiar["start_mono"] is None:
        pomiar["start_mono"] = teraz
        pomiar["start_utc"] = czas_utc
    pomiar["oceny"] += 1
    swieze = bool(radar.get("swieze")) and radar.get("luka") is not None
    if not pomiar["byl_komplet"]:
        if not swieze:
            pomiar["oceny_start"] += 1
            return
        pomiar["byl_komplet"] = True
        pomiar["koniec_startu"] = teraz
    _dopisz_zrodla(pomiar, radar, teraz)
    _dopisz_rownoczesnosc(pomiar, _stany_zrodel(radar), teraz)
    _dopisz_jupiter_diag(pomiar, radar, teraz)
    if swieze:
        pomiar["oceny_swieze"] += 1
        luka = radar.get("luka")
        if luka is not None and abs(luka) >= PROG_LUKI:
            pomiar["oceny_sygnal"] += 1
        else:
            pomiar["oceny_bez_sygnalu"] += 1
        if pomiar["otwarta_od"] is not None:
            czas = teraz - pomiar["otwarta_od"]
            pomiar["zamkniete_czas_s"] += czas
            _najdluzsza_przerwa(pomiar, czas, pomiar["otwarta_przyczyna"])
            pomiar["otwarta_od"] = None
            pomiar["otwarta_przyczyna"] = ""
        return
    pomiar["oceny_jakosc"] += 1
    powod = radar.get("powod_wstrzymania") or "ceny błędne albo nieświeże"
    if pomiar["otwarta_od"] is None:
        pomiar["otwarta_od"] = teraz
        pomiar["przerwy"] += 1
    pomiar["otwarta_przyczyna"] = powod
    _najdluzsza_przerwa(pomiar, teraz - pomiar["otwarta_od"], powod)


def _czas_rekordu(rekord: dict, teraz: float | None) -> float:
    czas = float(rekord.get("zamkniete_czas_s") or 0.0)
    start = rekord.get("otwarta_od")
    if start is not None and teraz is not None:
        czas += max(0.0, teraz - start)
    return czas


def widok_pomiaru_swiezosci(pomiar: dict, teraz: float | None = None) -> dict:
    otwarta = 0.0
    if pomiar.get("otwarta_od") is not None and teraz is not None:
        otwarta = max(0.0, teraz - pomiar["otwarta_od"])
    lacznie = float(pomiar.get("zamkniete_czas_s") or 0.0) + otwarta
    najdluzsza = float(pomiar.get("najdluzsza_s") or 0.0)
    przyczyna = pomiar.get("najdluzsza_przyczyna") or ""
    if otwarta > najdluzsza:
        najdluzsza = otwarta
        przyczyna = pomiar.get("otwarta_przyczyna") or ""
    start_mono = pomiar.get("start_mono")
    koniec = pomiar.get("koniec_startu")
    if start_mono is None:
        czas_startu = 0.0
    elif koniec is not None:
        czas_startu = koniec - start_mono
    elif teraz is not None and not pomiar.get("byl_komplet"):
        czas_startu = max(0.0, teraz - start_mono)
    else:
        czas_startu = 0.0
    oceny = int(pomiar.get("oceny") or 0)
    swieze = int(pomiar.get("oceny_swieze") or 0)
    procent = None if oceny == 0 else round(100.0 * swieze / oceny, 1)
    wedlug_zrodla = []
    for nazwa in ("Jupiter", "Binance", "OKX", "Kraken"):
        rekord = (pomiar.get("zrodla") or {}).get(nazwa) or {}
        wedlug_zrodla.append({
            "zrodlo": nazwa,
            "przerwy": int(rekord.get("przerwy") or 0),
            "czas_s": round(_czas_rekordu(rekord, teraz), 3),
        })
    wedlug_zrodla.sort(key=lambda item: (-item["czas_s"], item["zrodlo"]))
    wedlug_przyczyny = []
    for przyczyna, rekord in (pomiar.get("przyczyny") or {}).items():
        utrzymanie = round(_czas_rekordu(rekord, teraz), 3)
        wedlug_przyczyny.append({
            "przyczyna": przyczyna,
            "przerwy": int(rekord.get("przerwy") or 0),
            "czas_s": utrzymanie,
            "utrzymanie_s": utrzymanie,
        })
    wedlug_przyczyny.sort(key=lambda item: (-item["czas_s"], item["przyczyna"]))
    return {
        "start_utc": pomiar.get("start_utc"),
        "prog_s": SWIEZOSC_S,
        "oceny": oceny,
        "oceny_swieze": swieze,
        "procent_swieze": procent,
        "przerwy": int(pomiar.get("przerwy") or 0),
        "przerwy_czas_s": round(lacznie, 3),
        "najdluzsza_s": round(najdluzsza, 3),
        "najdluzsza_przyczyna": przyczyna,
        "oceny_start": int(pomiar.get("oceny_start") or 0),
        "czas_startu_s": round(czas_startu, 3),
        "oceny_jakosc": int(pomiar.get("oceny_jakosc") or 0),
        "oceny_bez_sygnalu": int(pomiar.get("oceny_bez_sygnalu") or 0),
        "oceny_sygnal": int(pomiar.get("oceny_sygnal") or 0),
        "wedlug_zrodla": wedlug_zrodla,
        "wedlug_przyczyny": wedlug_przyczyny,
        "rownoczesne": _widok_rownoczesne(pomiar, teraz),
        "jupiter": _widok_jupiter_diag(pomiar, teraz),
    }


def _widok_rownoczesne(pomiar: dict, teraz: float | None) -> dict:
    blok = pomiar.get("rownoczesne") or {}

    def czas(rekord: dict | None) -> float:
        return round(_czas_rekordu(rekord or {}, teraz), 3)

    zestawienia = []
    for klucz, rekord in (blok.get("zestawienia") or {}).items():
        zestawienia.append({
            "zrodla": klucz,
            "otwarcia": int(rekord.get("otwarcia") or 0),
            "utrzymanie_s": czas(rekord),
        })
    zestawienia.sort(key=lambda item: (-item["utrzymanie_s"], item["zrodla"]))
    bledy = blok.get("bledy") or {}
    nieswieze = blok.get("nieswieze") or {}
    return {
        "bledy_s": czas(bledy),
        "bledy_otwarcia": int(bledy.get("otwarcia") or 0),
        "nieswieze_s": czas(nieswieze),
        "nieswieze_otwarcia": int(nieswieze.get("otwarcia") or 0),
        "zestawienia": zestawienia,
    }


def _widok_jupiter_diag(pomiar: dict, teraz: float | None) -> dict:
    diag = pomiar.get("jupiter_diag") or {}

    def czas(klucz: str) -> float:
        return round(_czas_rekordu(diag.get(klucz) or {}, teraz), 3)

    return {
        "nieswiezosc_reset_s": czas("nieswiezosc_reset"),
        "blad_pobrania_s": czas("blad_pobrania"),
        "nakladanie_s": czas("nakladanie"),
        "harmonogram_s": czas("harmonogram"),
        "oczekiwanie_uruchomienia_s": czas("oczekiwanie_uruchomienia"),
        "oczekiwanie_polaczenia_s": czas("oczekiwanie_polaczenia"),
        "trwajace_pobranie_s": czas("trwajace_pobranie"),
        "nieznany_s": czas("nieznany"),
        "nakladanie_przyczyn_s": czas("nakladanie_przyczyn"),
    }


_pomiar = nowy_pomiar_swiezosci()
_diagnostyka: deque = deque(maxlen=LIMIT_DIAGNOSTYKI)
_bledy_od_startu = nowe_bledy_od_startu()


def _sekundy_pola(rekord: dict, klucz: str) -> float:
    try:
        return max(0.0, float(rekord.get(klucz) or 0.0))
    except (TypeError, ValueError):
        return 0.0


def rozklad_budzetu(rekord: dict) -> dict:
    """Podział jednego deadline. Nie wykonuje HTTP i nie czyta sieci."""
    dns = _sekundy_pola(rekord, "dns_s")
    tcp = _sekundy_pola(rekord, "tcp_s")
    tls = _sekundy_pola(rekord, "tls_s")
    przed = _sekundy_pola(rekord, "przed_wyslaniem_s")
    budzet = _sekundy_pola(rekord, "budzet_s")
    return {
        "dns_s": dns,
        "tcp_s": tcp,
        "tls_s": tls,
        "przed_wyslaniem_s": przed,
        "naglowki_s": _sekundy_pola(rekord, "naglowki_s"),
        "body_s": _sekundy_pola(rekord, "body_s"),
        "budzet_s": budzet,
        "przed_odpowiedzia_s": dns + tcp + tls + przed,
        "zostalo_na_odpowiedz_s": budzet - dns - tcp - tls - przed,
    }


def _dopisz_skladniki_budzetu(licznik: dict, rekord: dict) -> None:
    sklad = licznik.setdefault("skladniki", {nazwa: 0.0 for nazwa in _SKLADNIKI_BUDZETU})
    for nazwa in _SKLADNIKI_BUDZETU:
        klucz = "budzet_s" if nazwa == "budzet" else nazwa + "_s"
        sklad[nazwa] = float(sklad.get(nazwa) or 0.0) + _sekundy_pola(rekord, klucz)


def _widok_skladnikow(licznik: dict) -> dict:
    sklad = licznik.get("skladniki") or {}
    dns = _sekundy_pola(sklad, "dns")
    tcp = _sekundy_pola(sklad, "tcp")
    tls = _sekundy_pola(sklad, "tls")
    przed = _sekundy_pola(sklad, "przed_wyslaniem")
    budzet = _sekundy_pola(sklad, "budzet")
    return {
        "dns_s": round(dns, 3),
        "tcp_s": round(tcp, 3),
        "tls_s": round(tls, 3),
        "przed_wyslaniem_s": round(przed, 3),
        "naglowki_s": round(_sekundy_pola(sklad, "naglowki"), 3),
        "body_s": round(_sekundy_pola(sklad, "body"), 3),
        "budzet_s": round(budzet, 3),
        "zostalo_na_odpowiedz_s": round(budzet - dns - tcp - tls - przed, 3),
    }


def _dopisz_probe_od_startu(rekord: dict) -> None:
    """Licznik całego pomiaru. Wołane pod _lock, już po HTTP."""
    nazwa = str(rekord.get("zrodlo") or "")
    if nazwa not in _bledy_od_startu:
        return
    licznik = _bledy_od_startu[nazwa]
    licznik["proby"] += 1
    _dopisz_skladniki_budzetu(licznik, rekord)
    if rekord.get("udane"):
        licznik["udane"] += 1
        return
    try:
        wykonanie = max(0.0, float(rekord.get("uzyto_s") or 0.0))
    except (TypeError, ValueError):
        wykonanie = 0.0
    licznik["bledy"] += 1
    licznik["wykonanie_bledow_s"] += wykonanie
    etap = etap_skumulowany(str(rekord.get("etap") or ""))
    wiersz_etapu = licznik["etapy"][etap]
    wiersz_etapu["liczba"] += 1
    wiersz_etapu["wykonanie_s"] += wykonanie
    rodzaj = rodzaj_bledu_pobrania(str(rekord.get("blad") or ""))
    wiersz_rodzaju = licznik["rodzaje"][rodzaj]
    wiersz_rodzaju["liczba"] += 1
    wiersz_rodzaju["wykonanie_s"] += wykonanie


def _widok_bledow_od_startu() -> dict:
    zrodla = []
    for nazwa in _ZRODLA_LICZNIKA:
        licznik = _bledy_od_startu.get(nazwa) or {}
        zrodla.append({
            "zrodlo": nazwa,
            "proby": int(licznik.get("proby") or 0),
            "udane": int(licznik.get("udane") or 0),
            "bledy": int(licznik.get("bledy") or 0),
            "wykonanie_bledow_s": round(float(licznik.get("wykonanie_bledow_s") or 0.0), 3),
            "etapy": [
                {
                    "etap": etap,
                    "liczba": int(wiersz.get("liczba") or 0),
                    "wykonanie_s": round(float(wiersz.get("wykonanie_s") or 0.0), 3),
                }
                for etap, wiersz in (licznik.get("etapy") or {}).items()
            ],
            "rodzaje": [
                {
                    "rodzaj": rodzaj,
                    "liczba": int(wiersz.get("liczba") or 0),
                    "wykonanie_s": round(float(wiersz.get("wykonanie_s") or 0.0), 3),
                }
                for rodzaj, wiersz in (licznik.get("rodzaje") or {}).items()
            ],
            "skladniki": _widok_skladnikow(licznik),
        })
    return {"zrodla": zrodla}


def _zapisz_probe(wynik: dict | None) -> None:
    global _jupiter_slad
    proba = _proba_biezaca()
    if proba is None:
        return
    teraz = time.monotonic()
    blad = "" if wynik is None else str(wynik.get("blad") or "")
    udane = bool(wynik) and wynik.get("cena") is not None and not blad and not wynik.get("nieudane")
    rekord = {
        "czas_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "zrodlo": proba.nazwa,
        "udane": udane,
        "blad": blad,
        "etap": "koniec" if udane else etap_przerwania(blad, proba.przerwany),
        "rodzina": proba.rodzina,
        "dns_s": round(proba.dns, 6),
        "tcp_s": round(proba.tcp, 6),
        "tls_s": round(proba.tls, 6),
        "naglowki_s": round(proba.naglowki, 6),
        "body_s": round(proba.body, 6),
        "przed_wyslaniem_s": round(proba.przed_wyslaniem, 6),
        "uzyto_s": round(max(0.0, teraz - proba.start), 6),
        "zostalo_s": round(max(0.0, proba.koniec - teraz), 6),
        "budzet_s": round(proba.budzet, 6),
        "wczesniejsze": [dict(item) for item in proba.wczesniejsze],
        "polaczenie": proba.polaczenie,
        "wyslano_utc": proba.wyslano_utc,
        "odstep_s": proba.odstep_s,
        "status": proba.status,
        "naglowki_limitu": dict(proba.naglowki_limitu),
    }
    if proba.nazwa == "Jupiter" and wynik is not None:
        if "odłożone żądanie" in blad:
            rekord["powod_czekania"] = blad
        else:
            numer = 0
            if blad.startswith("HTTP 429"):
                numer = int(_serie_429.get("Jupiter") or 0) + 1
            _czekanie, powod = plan_czekania("Jupiter", wynik, numer)
            rekord["powod_czekania"] = powod
            rekord["czekanie_s"] = _czekanie
    with _lock:
        _diagnostyka.append(rekord)
        _dopisz_probe_od_startu(rekord)
        if proba.nazwa == "Jupiter":
            pola = {
                "powod_czekania": rekord.get("powod_czekania")
                or _jupiter_slad.get("powod_czekania")
                or "",
            }
            if proba.wyslano_utc:
                pola.update(
                    {
                        "wyslano_utc": proba.wyslano_utc,
                        "odstep_s": proba.odstep_s,
                        "polaczenie": proba.polaczenie,
                        "status": proba.status,
                        "naglowki_limitu": dict(proba.naglowki_limitu),
                    }
                )
            _jupiter_slad = {**_jupiter_slad, **pola}


def _srednia_etapu(wiersze: list[dict], pole: str) -> float:
    if not wiersze:
        return 0.0
    return round(sum(float(item.get(pole) or 0.0) for item in wiersze) / len(wiersze), 4)


def widok_diagnostyki() -> dict:
    """Podgląd bufora. Nie odpytuje giełd."""
    with _lock:
        proby = list(_diagnostyka)
    grupy: dict[str, list[dict]] = {}
    for proba in proby:
        grupy.setdefault(str(proba.get("zrodlo") or ""), []).append(proba)
    wedlug = []
    for nazwa in ("Jupiter", "Binance", "OKX", "Kraken"):
        wiersze = grupy.get(nazwa) or []
        wedlug.append({
            "zrodlo": nazwa,
            "proby": len(wiersze),
            "dns_s": _srednia_etapu(wiersze, "dns_s"),
            "tcp_s": _srednia_etapu(wiersze, "tcp_s"),
            "tls_s": _srednia_etapu(wiersze, "tls_s"),
            "naglowki_s": _srednia_etapu(wiersze, "naglowki_s"),
            "body_s": _srednia_etapu(wiersze, "body_s"),
            "nowe": sum(1 for item in wiersze if item.get("polaczenie") == "nowe"),
            "ponowione": sum(1 for item in wiersze if item.get("polaczenie") == "ponowione"),
        })
    return {
        "limit": LIMIT_DIAGNOSTYKI,
        "proby": len(proby),
        "wedlug_zrodla": wedlug,
        "ostatnie_bledy": [item for item in proby if not item.get("udane")][-5:],
        "ostatnie": proby[-8:],
        "od_startu": _widok_bledow_od_startu(),
    }


def luka_pul(pary: list[dict]) -> float | None:
    ceny = []
    for p in pary:
        price = _liczba(p.get("price_usd"))
        plynnosc = _liczba(p.get("plynnosc_usd"))
        if price is None or plynnosc is None or plynnosc < 5000 or price <= 0:
            continue
        ceny.append(price)
    if len(ceny) < 2:
        return None
    dol = min(ceny)
    if dol <= 0:
        return None
    return (max(ceny) - dol) / dol


def wymiary_z_rynku(rynek: dict, luka: float | None) -> dict:
    return {
        "luki": round(wynik_luki(luka), 1),
        "plynnosc": round(wynik_plynnosci(rynek.get("plynnosc_usd")), 1),
        "dynamika": round(wynik_dynamiki(rynek.get("zmiana_h1_pct")), 1),
        "przeplywy": round(wynik_przeplywu(rynek.get("buys"), rynek.get("sells")), 1),
        "hype": round(
            wynik_hype(
                rynek.get("volume_h1"),
                rynek.get("plynnosc_usd"),
                rynek.get("txns_h1"),
            ),
            1,
        ),
    }


def ocen_shield(info: dict) -> dict:
    bazowy = bool(info.get("bazowy"))
    mint_auth = info.get("mint_authority")
    freeze = info.get("freeze_authority")
    fee_bps = int(info.get("fee_bps") or 0)
    holders = list(info.get("holders") or [])
    lp = None if bazowy else info.get("lp_locked_pct")
    risks = list(info.get("risks") or [])
    buys = info.get("buys")
    sells = info.get("sells")
    sprawdzono_emisje = bool(info.get("sprawdzono_emisje"))

    honeypot_powody = []
    if not bazowy and freeze:
        honeypot_powody.append("aktywne uprawnienie do zamrożenia kont")
    if not bazowy and fee_bps >= 500:
        honeypot_powody.append(f"opłata transferu {fee_bps / 100:.1f}%")
    for risk in risks:
        nazwa = str(risk.get("name") or "")
        poziom = str(risk.get("level") or "").lower()
        if "honeypot" in nazwa.lower() or (
            poziom == "danger" and "freeze" in nazwa.lower()
        ):
            honeypot_powody.append(nazwa)
    if (
        not bazowy
        and buys is not None
        and sells is not None
        and int(buys) >= 20
        and int(sells) == 0
    ):
        honeypot_powody.append("godzina bez sprzedaży przy wielu kupnach")

    top1 = None
    udzial_zly = False
    if holders and holders[0].get("udzial") is not None:
        top1 = _liczba(holders[0]["udzial"])
        if top1 is None:
            udzial_zly = True

    powody = []
    if bazowy and sprawdzono_emisje and not mint_auth and not freeze:
        werdykt = "BAZOWY"
    elif not sprawdzono_emisje:
        werdykt = "NIEZNANY"
        powody.append("brak potwierdzenia uprawnień emisji")
    else:
        werdykt = "CZYSTO"
        if honeypot_powody:
            werdykt = "BLOKADA"
            powody.extend(honeypot_powody)
        if mint_auth:
            werdykt = "BLOKADA"
            powody.append("uprawnienie do emisji jest aktywne")
        if top1 is not None and top1 >= 0.30:
            werdykt = "BLOKADA"
            powody.append(f"największe konto ma {top1 * 100:.1f}% podaży")
        if werdykt != "BLOKADA":
            if lp is not None and float(lp) < 50:
                werdykt = "OSTRZEZENIE"
                powody.append(f"zablokowana płynność {float(lp):.1f}%")
            elif lp is None:
                werdykt = "OSTRZEZENIE"
                powody.append("brak danych o blokadzie płynności")
            if top1 is not None and top1 >= 0.15:
                werdykt = "OSTRZEZENIE"
                powody.append(f"największe konto ma {top1 * 100:.1f}% podaży")

    if udzial_zly and not bazowy:
        werdykt = "BLOKADA"
        powody.append("udział największego konta nie jest skończoną liczbą")

    return {
        "werdykt": werdykt,
        "honeypot": bool(honeypot_powody) and not bazowy,
        "emisja": (
            "nie sprawdzono"
            if not sprawdzono_emisje
            else "otwarta"
            if mint_auth
            else "zablokowana"
        ),
        "freeze": (
            "nie sprawdzono"
            if not sprawdzono_emisje
            else "aktywny"
            if freeze
            else "brak"
        ),
        "lp_zablokowana_pct": None if lp is None else round(float(lp), 2),
        "lp_opis": "nie dotyczy" if bazowy else (None if lp is None else f"{float(lp):.1f}%"),
        "top": [
            {
                "konto": h.get("konto"),
                "wlasciciel": h.get("wlasciciel"),
                "udzial": h.get("udzial"),
            }
            for h in holders[:5]
        ],
        "powody": powody,
        "fee_bps": fee_bps,
    }


def tripwire(zlecenie: dict) -> dict:
    akcja = str(zlecenie.get("akcja") or "").strip().upper()
    if akcja in ZAKAZANE_AKCJE:
        return {
            "ok": False,
            "powod": "Nigdy nie wypłacamy środków. Tej operacji nie ma w stanowisku.",
        }
    if akcja not in AKCJE_HANDLOWE:
        return {"ok": False, "powod": "Dozwolone są tylko KUP i SPRZEDAJ."}
    try:
        udzial = float(zlecenie["udzial"])
        poslizg = float(zlecenie["poslizg"])
        stop = float(zlecenie["stop"])
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "powod": "Brak udziału, poślizgu albo stop-lossu."}
    if not math.isfinite(udzial) or not math.isfinite(poslizg) or not math.isfinite(stop):
        return {"ok": False, "powod": "Udział, poślizg albo stop-loss nie jest skończoną liczbą."}
    if udzial <= 0:
        return {"ok": False, "powod": "Rozmiar transakcji musi być dodatni."}
    if udzial - MAX_UDZIAL > 1e-12:
        return {"ok": False, "powod": "Transakcja przekracza 35% kapitału."}
    if poslizg < 0:
        return {"ok": False, "powod": "Poślizg nie może być ujemny."}
    if poslizg - MAX_POSLIZG > 1e-12:
        return {"ok": False, "powod": "Poślizg przekracza 1,5%."}
    if stop >= 0:
        return {"ok": False, "powod": "Stop-loss musi być poniżej zera."}
    if stop < STOP_LOSS - 1e-12:
        return {"ok": False, "powod": "Stop-loss nie może być głębszy niż −5%."}
    return {
        "ok": True,
        "powod": "Limity spełnione: udział do 35% kapitału, poślizg do 1,5%, stop-loss −5%.",
    }


_BEZ_MINTU = object()


def _udzial_do_zapisu(zlecenie: dict, udzial: float) -> tuple[float, str]:
    """Jedna liczba udziału. Rozbieżne źródła nie powiększają rozmiaru."""
    z_zapisu = _liczba(udzial)
    if "udzial" not in zlecenie:
        if z_zapisu is None:
            return float("nan"), "Udział nie jest skończoną liczbą."
        return z_zapisu, ""
    ze_zlecenia = _liczba(zlecenie.get("udzial"))
    if ze_zlecenia is None or z_zapisu is None:
        return float("nan"), "Udział nie jest skończoną liczbą."
    if abs(ze_zlecenia - z_zapisu) > 1e-12:
        return float("nan"), "Udział w zleceniu i udział do zapisu się nie zgadzają."
    return z_zapisu, ""


def risk_engine(
    zlecenie: dict,
    shield: dict | None,
    udzial: float,
    kwota: float,
    *,
    mint: object = _BEZ_MINTU,
    nazwa: str = "tej monety",
) -> tuple[bool, float, float, dict]:
    """Jedna bramka decyzji: Tripwire, Shield i rozmiar zapisu.

    Nie zmienia limitów i nie wysyła transakcji. Wypłata odpada w Tripwire.
    Udział sprawdzany przez Tripwire jest tym, który wraca do zapisu.
    """
    rozmiar, powod_rozmiaru = _udzial_do_zapisu(zlecenie, udzial)
    if powod_rozmiaru:
        return _rozmiar_do_zapisu(
            0.0,
            0.0,
            False,
            {"ok": False, "powod": powod_rozmiaru},
        )
    bramka = tripwire({**zlecenie, "udzial": rozmiar})
    dozwolony = bramka["ok"]
    if mint is not _BEZ_MINTU and not mint:
        bramka = {
            "ok": False,
            "powod": (
                "Brak adresu mint. Bez kontroli emisji, LP, posiadaczy "
                "i honeypotu transakcja stoi."
            ),
        }
        dozwolony = False
    elif not bramka["ok"]:
        dozwolony = False
    elif shield is None:
        bramka = {
            "ok": False,
            "powod": "Shield jeszcze nie ocenił SOL. Zlecenie próbne nie dostaje zgody.",
        }
        dozwolony = False
    elif shield.get("werdykt") not in WERDYKTY_DO_HANDLU:
        if nazwa == "SOL":
            tekst = "Shield nie przepuszcza SOL (" + str(shield.get("werdykt")) + ")."
        else:
            tekst = "Shield nie przepuszcza tej monety (" + str(shield.get("werdykt")) + ")."
        bramka = {"ok": False, "powod": tekst}
        dozwolony = False
    return _rozmiar_do_zapisu(rozmiar, kwota, dozwolony, bramka)


def _fmt_pct(fraction: float | None, digits: int = 2) -> str:
    if fraction is None:
        return "brak"
    text = f"{fraction * 100:.{digits}f}"
    return text.replace(".", ",") + "%"


def _fmt_usd(value: float | None) -> str:
    if value is None:
        return "brak"
    text = f"{value:,.2f}"
    return text.replace(",", " ").replace(".", ",") + " USD"


def _fmt_pkt(value: float | None) -> str:
    if value is None:
        return "brak"
    return f"{value:.1f}".replace(".", ",")


def zbuduj_uzasadnienie(czesci: dict) -> str:
    luka = czesci.get("luka")
    wymiary = czesci.get("wymiary") or {}
    shield = czesci.get("shield") or {}
    bramka = czesci.get("bramka") or {}
    udzial = czesci.get("udzial")
    kwota = czesci.get("kwota")
    kapital = czesci.get("kapital")
    akcja = czesci.get("akcja") or ""
    extra = czesci.get("extra") or ""
    przeplyw = czesci.get("przeplyw_opis") or ""
    zdania = [
        (
            "Radar: Jupiter "
            + _fmt_usd(czesci.get("jupiter"))
            + " wobec mediany giełd "
            + _fmt_usd(czesci.get("mediana"))
            + ", luka "
            + _fmt_pct(luka)
            + f" (wynik {_fmt_pkt(wymiary.get('luki'))})."
        ),
        (
            "Orca: płynność "
            + _fmt_usd(czesci.get("plynnosc_usd"))
            + f" (wynik {_fmt_pkt(wymiary.get('plynnosc'))})."
        ),
        (
            "Pulse: dynamika 1h "
            + (
                "brak"
                if czesci.get("zmiana_h1_pct") is None
                else f"{czesci.get('zmiana_h1_pct'):.2f}".replace(".", ",") + "%"
            )
            + f" (wynik {_fmt_pkt(wymiary.get('dynamika'))}), przepływ "
            f"{_fmt_pkt(wymiary.get('przeplywy'))}, hype {_fmt_pkt(wymiary.get('hype'))}."
        ),
    ]
    if przeplyw:
        zdania.append("Przepływy: " + przeplyw)
    zdania.append(
        "Shield: emisja "
        + str(shield.get("emisja") or "brak")
        + ", freeze "
        + str(shield.get("freeze") or "brak")
        + ", LP "
        + (
            str(shield.get("lp_opis"))
            if shield.get("lp_opis")
            else "brak danych"
            if shield.get("lp_zablokowana_pct") is None
            else f"{shield.get('lp_zablokowana_pct'):.1f}%".replace(".", ",")
        )
        + ", honeypot "
        + ("tak" if shield.get("honeypot") else "nie")
        + ", werdykt "
        + str(shield.get("werdykt") or "brak")
        + "."
    )
    if shield.get("powody"):
        zdania.append("Shield: " + "; ".join(shield["powody"]) + ".")
    zdania.append(
        f"Tripwire: {akcja or 'brak'} przy udziale {_fmt_pct(udzial)} "
        f"({_fmt_usd(kwota)} z {_fmt_usd(kapital)}), poślizg maksymalny 1,5%, stop-loss −5%. "
        + str(bramka.get("powod") or "")
    )
    if extra:
        zdania.append(extra)
    zdania.append(
        "Harvest zapisuje to uzasadnienie. Conductor zostawia decyzję w dzienniku. "
        "Wypłata środków jest zablokowana."
    )
    return " ".join(zdania)


def czytaj_dziennik(sciezka: Path, limit: int | None = 40) -> list[dict]:
    if not sciezka.is_file():
        return []
    with sciezka.open("r", encoding="utf-8", newline="") as handle:
        wiersze = list(csv.DictReader(handle))
    if limit is None or limit <= 0:
        return wiersze
    return wiersze[-limit:]


_zapis_lock = threading.Lock()


def _linia_csv(wiersz: dict | None, pola: list[str] | None = None) -> str:
    pola = list(pola or POLA_DZIENNIKA)
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(
        buf,
        fieldnames=pola,
        extrasaction="ignore",
        lineterminator="\n",
    )
    if wiersz is None:
        writer.writeheader()
    else:
        writer.writerow({pole: wiersz.get(pole, "") or "" for pole in pola})
    return buf.getvalue()


def _pola_csv_z_linii(linia: str) -> list[str]:
    try:
        return next(csv.reader([linia]))
    except StopIteration:
        return []


def _uzupelnij_pola_dziennika(pola: list[str]) -> list[str]:
    wynik = list(pola)
    for pole in POLA_DZIENNIKA:
        if pole not in wynik:
            wynik.append(pole)
    return wynik


def _tresc_migracji_dziennika(pola: list[str], reszta: str, wiersz: dict) -> str:
    if reszta and not reszta.endswith(("\n", "\r")):
        reszta += "\n"
    return _linia_csv(None, pola) + reszta + _linia_csv(wiersz, pola)


def _zapisz_migracje_dziennika(handle, tresc: str) -> None:
    handle.write(tresc)
    handle.flush()
    os.fsync(handle.fileno())


def _zastap_dziennik_atomowo(sciezka: Path, tresc: str) -> None:
    """Pełna zmigrowana treść idzie do pliku tymczasowego. Oryginał zastępuje dopiero po fsync."""
    katalog = sciezka.parent
    fd, tmp_name = tempfile.mkstemp(
        prefix="." + sciezka.name + ".",
        suffix=".tmp",
        dir=str(katalog),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as tmp:
            fd = -1
            _zapisz_migracje_dziennika(tmp, tresc)
        os.replace(tmp_name, sciezka)
        tmp_name = None
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def dopisz_dziennik(wiersz: dict, sciezka: Path) -> None:
    """Jeden nagłówek i całe wiersze, także gdy zapis idzie z kilku wątków.

    Stary plik bez id_decyzji nie jest resetowany: nagłówek dostaje brakującą
    kolumnę w atomowej migracji. Zwykłe dopisanie nie przepisuje historii.
    """
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    with _zapis_lock:
        with sciezka.open("a+", encoding="utf-8", newline="") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    pola = list(POLA_DZIENNIKA)
                    handle.write(_linia_csv(None, pola))
                    handle.write(_linia_csv(wiersz, pola))
                    handle.flush()
                    os.fsync(handle.fileno())
                    return
                handle.seek(0)
                pierwsza = handle.readline()
                pola = _pola_csv_z_linii(pierwsza) if pierwsza.strip() else []
                if not pola:
                    reszta = handle.read()
                    pola = list(POLA_DZIENNIKA)
                    _zastap_dziennik_atomowo(
                        sciezka,
                        _tresc_migracji_dziennika(pola, reszta, wiersz),
                    )
                    return
                uzupelnione = _uzupelnij_pola_dziennika(pola)
                if uzupelnione != pola:
                    reszta = handle.read()
                    _zastap_dziennik_atomowo(
                        sciezka,
                        _tresc_migracji_dziennika(uzupelnione, reszta, wiersz),
                    )
                    return
                handle.seek(0, os.SEEK_END)
                handle.write(_linia_csv(wiersz, pola))
                handle.flush()
                os.fsync(handle.fileno())
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _wiersz_decyzji(moneta, akcja, udzial, kwota, status, uzasadnienie, stop=STOP_LOSS) -> dict:
    if akcja in ZAKAZANE_AKCJE:
        status = "ZAKAZANA"
        udzial = 0.0
        kwota = 0.0
    udzial_f = _liczba(udzial)
    kwota_f = _liczba(kwota)
    if udzial_f is None or kwota_f is None:
        udzial_f = 0.0
        kwota_f = 0.0
        if status != "ZAKAZANA":
            status = "ODRZUCONA"
    if status == "ZATWIERDZONA":
        status = "ZATWIERDZONA_NIEWYSLANA"
    return {
        "czas_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "moneta": moneta,
        "akcja": akcja,
        "udzial_kapitalu": f"{udzial_f:.4f}",
        "kwota_usd": f"{kwota_f:.2f}",
        "poslizg_max": f"{MAX_POSLIZG:.4f}" if akcja in AKCJE_HANDLOWE else "",
        "stop_loss": f"{stop:.4f}" if akcja in AKCJE_HANDLOWE else "",
        "status": status,
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
        "uzasadnienie": uzasadnienie,
        "id_decyzji": uuid.uuid4().hex,
    }


def _zapamietaj(wiersz: dict) -> None:
    with _lock:
        _dziennik.append(wiersz)
        del _dziennik[:-40]


def zapisz_decyzje(wiersz: dict, sciezka: Path | None = None) -> dict:
    """Zapis dziennika. Status nigdy nie oznacza wysłania środków.

    Ten sam identyfikator decyzji nie powoduje drugiego zapisu, także po
    restarcie. Sprzeczna treść pod istniejącym ID wraca z oryginalnym
    wierszem i flagą _zapis_sprzeczny, bez nowego wpisu.
    """
    if wiersz.get("wyslano_on_chain") != WYSLANO_ON_CHAIN:
        wiersz = {**wiersz, "wyslano_on_chain": WYSLANO_ON_CHAIN}
    if wiersz.get("akcja") in ZAKAZANE_AKCJE:
        wiersz = {**wiersz, "status": "ZAKAZANA", "udzial_kapitalu": "0", "kwota_usd": "0"}
    cel = sciezka or sciezka_dziennika()
    identyfikator = id_decyzji(wiersz)
    with _id_lock:
        _laduj_indeks_decyzji(cel)
        poprzednia = _zapisane.get(identyfikator) if identyfikator else None
        if poprzednia is not None:
            kopia = dict(poprzednia)
            kopia["_zapis_pominiety"] = True
            if not _decyzje_tozsami(poprzednia, wiersz):
                kopia["_zapis_sprzeczny"] = True
                kopia["_powod_sprzecznosci"] = _powod_sprzecznej_tresci(poprzednia, wiersz)
            return kopia
        dopisz_dziennik(wiersz, cel)
        if identyfikator:
            _zapisane[identyfikator] = _kopia_kanoniczna(wiersz)
    if sciezka is None:
        _zapamietaj(wiersz)
        with _lock:
            _ustaw_agenta(
                "Harvest",
                "AKTYWNY",
                f"Dziennik ma {len(_dziennik)} ostatnich wpisów. Ostatni status: {wiersz.get('status')}.",
            )
    return wiersz


def _moneta_sol() -> dict:
    with _lock:
        for moneta in _state.get("monety") or []:
            if moneta.get("bazowy"):
                shield = moneta.get("shield")
                rynek = moneta.get("rynek")
                wymiary = moneta.get("wymiary")
                return {
                    "shield": dict(shield) if isinstance(shield, dict) else None,
                    "rynek": dict(rynek) if isinstance(rynek, dict) else {},
                    "wymiary": dict(wymiary) if isinstance(wymiary, dict) else {},
                }
    return {"shield": None, "rynek": {}, "wymiary": {}}


def _radar_sol() -> dict:
    with _lock:
        return dict(_state.get("radar") or {})


def id_decyzji(wiersz: dict | None) -> str:
    wiersz = wiersz or {}
    gotowe = str(wiersz.get("id_decyzji") or "").strip()
    if gotowe:
        return gotowe
    return "|".join(
        str(wiersz.get(pole) or "")
        for pole in (
            "czas_utc",
            "moneta",
            "akcja",
            "udzial_kapitalu",
            "kwota_usd",
            "status",
        )
    )


def _kopia_kanoniczna(wiersz: dict) -> dict:
    kopia = {}
    for pole in POLA_DZIENNIKA:
        wartosc = wiersz.get(pole, "")
        kopia[pole] = "" if wartosc is None else wartosc
    identyfikator = id_decyzji(wiersz)
    if identyfikator:
        kopia["id_decyzji"] = identyfikator
    return kopia


def _norma_pola_decyzji(wiersz: dict, pole: str) -> str:
    wartosc = wiersz.get(pole)
    if pole == "akcja":
        return str(wartosc or "").strip().upper()
    if pole in POLA_LICZBOWE_DECYZJI:
        liczba = _liczba(wartosc)
        if liczba is None:
            return "" if wartosc in (None, "") else str(wartosc).strip()
        if pole == "kwota_usd":
            return f"{liczba:.2f}"
        return f"{liczba:.4f}"
    return str(wartosc or "").strip()


def _odcisk_decyzji(wiersz: dict) -> tuple:
    return tuple(_norma_pola_decyzji(wiersz, pole) for pole in POLA_TOZSAMOSCI_DECYZJI)


def _decyzje_tozsami(zapisany: dict, podany: dict) -> bool:
    return _odcisk_decyzji(zapisany) == _odcisk_decyzji(podany)


def _powod_sprzecznej_tresci(zapisany: dict, podany: dict) -> str:
    etykiety = {
        "moneta": "moneta",
        "akcja": "akcja",
        "udzial_kapitalu": "udział",
        "kwota_usd": "kwota",
        "poslizg_max": "poślizg",
        "stop_loss": "stop-loss",
        "status": "status",
        "wyslano_on_chain": "wysłano on-chain",
    }
    roznice = []
    for pole in POLA_TOZSAMOSCI_DECYZJI:
        a = _norma_pola_decyzji(zapisany, pole)
        b = _norma_pola_decyzji(podany, pole)
        if a != b:
            nazwa = etykiety.get(pole, pole)
            if pole == "kwota_usd":
                a = (a + " USD") if a else "brak"
                b = (b + " USD") if b else "brak"
            roznice.append(nazwa + " zapisane " + (a or "brak") + ", podane " + (b or "brak"))
    if not roznice:
        return (
            "Sprzeczna treść pod identyfikatorem decyzji. "
            "Odrzucono przed wykonaniem."
        )
    return (
        "Sprzeczna treść pod identyfikatorem decyzji. "
        + "; ".join(roznice)
        + ". Odrzucono przed wykonaniem."
    )


def _klucz_indeksu_dziennika(sciezka: Path) -> str:
    try:
        return str(sciezka.resolve())
    except OSError:
        return str(sciezka)


def _laduj_indeks_decyzji(sciezka: Path) -> None:
    """Odtwarza identyfikatory z dziennika. Przeżywa restart, nie resetuje historii."""
    klucz = _klucz_indeksu_dziennika(sciezka)
    with _id_lock:
        if klucz in _indeks_wczytane:
            return
        try:
            wiersze = czytaj_dziennik(sciezka, None)
        except OSError:
            wiersze = []
        for wiersz in wiersze:
            if not isinstance(wiersz, dict):
                continue
            identyfikator = id_decyzji(wiersz)
            if identyfikator and identyfikator not in _zapisane:
                _zapisane[identyfikator] = _kopia_kanoniczna(wiersz)
        _indeks_wczytane.add(klucz)


def _pieniadze(value: float) -> float:
    return round(float(value), 10)


def _stan_portfela_pusty(kapital: float | None = None) -> dict:
    kapital_f = _liczba(kapital) if kapital is not None else kapital_usd()
    if kapital_f is None or kapital_f <= 0:
        kapital_f = KAPITAL_DOMYSLNY
    return {
        "wersja": WERSJA_PORTFELA,
        "gotowka_usd": _pieniadze(kapital_f),
        "ilosc_sol": 0.0,
        "cena_wejscia": None,
        "koszt_wejscia_usd": 0.0,
        "zrealizowany_usd": 0.0,
        "koszty_usd": 0.0,
        "kapital_poczatkowy": _pieniadze(kapital_f),
        "wykonane_id": [],
    }


def _poprawny_stan_portfela(dane) -> dict | None:
    if not isinstance(dane, dict):
        return None
    if any(pole not in dane for pole in POLA_PORTFELA):
        return None
    if dane.get("wersja") != WERSJA_PORTFELA:
        return None
    gotowka = _liczba(dane.get("gotowka_usd"))
    ilosc = _liczba(dane.get("ilosc_sol"))
    zrealizowany = _liczba(dane.get("zrealizowany_usd"))
    koszty = _liczba(dane.get("koszty_usd"))
    kapital = _liczba(dane.get("kapital_poczatkowy"))
    koszt_wejscia = _liczba(dane.get("koszt_wejscia_usd"))
    if None in (gotowka, ilosc, zrealizowany, koszty, kapital, koszt_wejscia):
        return None
    if (
        gotowka < -1e-12
        or ilosc < -1e-12
        or koszty < -1e-12
        or koszt_wejscia < -1e-12
        or kapital <= 0
    ):
        return None
    cena = dane.get("cena_wejscia")
    if cena is None or cena == "":
        cena_f = None
    else:
        cena_f = _liczba(cena)
        if cena_f is None or cena_f <= 0:
            return None
    if ilosc > 1e-12 and cena_f is None:
        return None
    ids = dane.get("wykonane_id")
    if not isinstance(ids, list) or any(
        not isinstance(item, str) or not item.strip() for item in ids
    ):
        return None
    return {
        "wersja": WERSJA_PORTFELA,
        "gotowka_usd": _pieniadze(max(0.0, gotowka)),
        "ilosc_sol": _pieniadze(max(0.0, ilosc)),
        "cena_wejscia": None if cena_f is None else _pieniadze(cena_f),
        "koszt_wejscia_usd": _pieniadze(max(0.0, koszt_wejscia)),
        "zrealizowany_usd": _pieniadze(zrealizowany),
        "koszty_usd": _pieniadze(max(0.0, koszty)),
        "kapital_poczatkowy": _pieniadze(kapital),
        "wykonane_id": list(ids),
    }


def zapisz_portfel(stan: dict, sciezka: Path | None = None) -> None:
    sciezka = sciezka or sciezka_portfela()
    sciezka.parent.mkdir(parents=True, exist_ok=True)
    tmp = sciezka.with_name(sciezka.name + ".tmp")
    tekst = json.dumps(stan, ensure_ascii=False, indent=2)
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(tekst)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(sciezka)


def _laduj_portfel(sciezka: Path | None = None, *, wymus: bool = False) -> None:
    """Odczyt stanu. Uszkodzony albo niepełny plik blokuje wykonanie i nie resetuje salda.

    Bierze blokadę portfela. Nie bierze blokady cen i nie woła HTTP.
    """
    global _portfel, _portfel_gotowy, _portfel_blad
    with _portfel_lock:
        if _portfel_gotowy and not wymus:
            return
        sciezka = sciezka or sciezka_portfela()
        if not sciezka.is_file():
            if not _portfel_gotowy or wymus:
                _portfel = _stan_portfela_pusty()
                _portfel_blad = ""
                _portfel_gotowy = True
            return
        try:
            tekst = sciezka.read_text(encoding="utf-8")
            dane = json.loads(tekst)
            stan = _poprawny_stan_portfela(dane)
            if stan is None:
                raise ValueError("niepełny albo niepoprawny stan portfela")
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as error:
            _portfel = None
            _portfel_blad = (
                "Błąd odczytu stanu portfela: "
                + str(error)
                + ". Wykonanie zablokowane. Saldo nie zostało zresetowane."
            )
            _portfel_gotowy = True
            return
        _portfel = stan
        _portfel_blad = ""
        _portfel_gotowy = True


def _ustaw_execution(kontrola: str, powod: str, stan: str, wykonano: bool = False) -> None:
    _state["execution"] = {
        "kontrola": kontrola,
        "powod": powod,
        "wykonano": wykonano,
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
        "wyplaty": "ZAKAZANE",
    }
    _ustaw_agenta("ExecutionTrader", stan, "Kontrola " + kontrola + ". " + powod)


def _ustaw_scout(ranking: list[dict]) -> None:
    """Widok Scout. Ranking z danych panelu, bez zleceń i bez HTTP."""
    pozycje = list(ranking or [])
    dopuszczeni = sum(1 for wiersz in pozycje if wiersz.get("dopuszczony"))
    blokady = sum(1 for wiersz in pozycje if str(wiersz.get("shield") or "") == "BLOKADA")
    if not pozycje:
        _ustaw_agenta(
            "Scout",
            "CZEKA",
            "Brak ocenionych monet w panelu. Scout nie woła HTTP i nie składa zleceń.",
        )
        return
    _ustaw_agenta(
        "Scout",
        "AKTYWNY",
        "Ranking "
        + str(len(pozycje))
        + " pozycji z danych panelu. Dopuszczonych do handlu: "
        + str(dopuszczeni)
        + ". Blokada Shield: "
        + str(blokady)
        + ". Bez zleceń, bez nowej strategii.",
    )


def _ustaw_portfel_agenta(widok: dict) -> None:
    if widok.get("blokada"):
        _ustaw_agenta(
            "Portfolio Manager",
            "BLAD",
            widok.get("blad") or "Błąd odczytu stanu portfela. Wykonanie zablokowane.",
        )
        return
    gotowka = _fmt_usd(widok.get("gotowka_usd"))
    ilosc = widok.get("ilosc_sol")
    ilosc_txt = "brak" if ilosc is None else f"{ilosc:.6f}".replace(".", ",") + " SOL"
    _ustaw_agenta(
        "Portfolio Manager",
        "AKTYWNY",
        "Gotówka "
        + gotowka
        + ", ilość "
        + ilosc_txt
        + ", wynik zrealizowany "
        + _fmt_usd(widok.get("wynik_zrealizowany_usd"))
        + ". Wypłata zablokowana.",
    )


def widok_portfela(radar: dict | None = None) -> dict:
    """Widok portfela symulacyjnego. Nie woła HTTP i nie trzyma blokady cen."""
    _laduj_portfel()
    prowizja, poslizg = koszty_symulacji()
    with _portfel_lock:
        blad = _portfel_blad
        stan = None if _portfel is None else dict(_portfel)
    if radar is None:
        with _lock:
            radar = dict(_state.get("radar") or {})
    mark = _liczba((radar or {}).get("jupiter"))
    baza = {
        "prowizja": prowizja,
        "poslizg": poslizg,
        "koszty_skonfigurowane": prowizja is not None and poslizg is not None,
        "wyplaty": "ZAKAZANE",
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
        "symulacja": True,
    }
    if blad or stan is None:
        return {
            **baza,
            "blokada": True,
            "blad": blad or "Błąd odczytu stanu portfela. Wykonanie zablokowane.",
            "gotowka_usd": None,
            "ilosc_sol": None,
            "cena_wejscia": None,
            "wartosc_pozycji_usd": None,
            "wynik_niezrealizowany_usd": None,
            "wynik_zrealizowany_usd": None,
            "koszty_usd": None,
            "kapital_poczatkowy": None,
            "wykonane": 0,
        }
    ilosc = float(stan["ilosc_sol"])
    wartosc = None if mark is None else _pieniadze(ilosc * mark)
    koszt_wejscia = float(stan.get("koszt_wejscia_usd") or 0.0)
    if ilosc <= 1e-12:
        niezrealizowany = 0.0
    elif mark is not None:
        niezrealizowany = _pieniadze(wartosc - koszt_wejscia)
    else:
        niezrealizowany = None
    return {
        **baza,
        "blokada": False,
        "blad": "",
        "gotowka_usd": stan["gotowka_usd"],
        "ilosc_sol": stan["ilosc_sol"],
        "cena_wejscia": stan["cena_wejscia"],
        "wartosc_pozycji_usd": wartosc,
        "wynik_niezrealizowany_usd": niezrealizowany,
        "wynik_zrealizowany_usd": stan["zrealizowany_usd"],
        "koszty_usd": stan["koszty_usd"],
        "kapital_poczatkowy": stan["kapital_poczatkowy"],
        "wykonane": len(stan.get("wykonane_id") or []),
    }


def _decyzja_probna(wiersz: dict) -> bool:
    if wiersz.get("_probne"):
        return True
    tekst = str(wiersz.get("uzasadnienie") or "")
    return "Zlecenie próbne" in tekst


def _kopia_cen_i_shield(
    radar: dict | None,
    shield: dict | None,
    *,
    czytaj_stan: bool,
) -> tuple[dict | None, dict | None, dict]:
    """Aktualne ceny i Shield. Blokada cen tylko na czas kopii, bez dysku."""
    with _lock:
        cache = {
            nazwa: dict(rekord) if isinstance(rekord, dict) else rekord
            for nazwa, rekord in _cache.items()
        }
        if czytaj_stan:
            if radar is None:
                radar = dict(_state.get("radar") or {})
            for item in _state.get("monety") or []:
                if item.get("bazowy"):
                    shield = dict(item.get("shield") or {}) or None
                    break
    return radar, shield, cache


def _ceny_z_widoku_radaru(radar: dict, teraz: float) -> dict:
    """Odtwórz rekordy cen z widoku, bez HTTP, do ponownej kontroli Validatora."""
    ceny: dict = {}
    wiek_j = radar.get("jupiter_wiek_ms")
    ceny["Jupiter"] = {
        "cena": radar.get("jupiter"),
        "pobrano": None if wiek_j is None else teraz - (float(wiek_j) / 1000.0),
        "blad": radar.get("jupiter_blad") or "",
        "nieudane": bool(radar.get("jupiter_blad")),
        "host": radar.get("jupiter_host") or "",
    }
    for wiersz in radar.get("zrodla") or []:
        nazwa = wiersz.get("zrodlo")
        if not nazwa:
            continue
        wiek = wiersz.get("wiek_ms")
        ceny[nazwa] = {
            "cena": wiersz.get("cena"),
            "pobrano": None if wiek is None else teraz - (float(wiek) / 1000.0),
            "blad": wiersz.get("blad") or "",
            "nieudane": bool(wiersz.get("blad")),
            "host": wiersz.get("host") or "",
        }
    return ceny


def _radar_przed_wykonaniem(
    radar: dict | None,
    *,
    czytaj_stan: bool,
    teraz: float,
    cache: dict | None = None,
) -> dict:
    """Ponowna kontrola świeżości i ceny tuż przed fillu. Bez HTTP."""
    if czytaj_stan:
        return validator(cache if cache is not None else {}, teraz=teraz)
    return validator(_ceny_z_widoku_radaru(radar or {}, teraz), teraz=teraz)


def _kwota_z_udzialu(udzial: float, kapital: float, kwota: float) -> str:
    oczekiwana = udzial * kapital
    if abs(kwota - oczekiwana) > 0.005 + 1e-12:
        return "Kwota nie zgadza się z udziałem i kapitałem portfela."
    return ""


def _wynik_execution(
    *,
    wykonano: bool,
    powod: str,
    wiersz: dict,
    kontrola: str,
    stan_agenta: str,
    ilosc: float | None = None,
    cena_fill: float | None = None,
) -> dict:
    _ustaw_execution(kontrola, powod, stan_agenta, wykonano=wykonano)
    return {
        "wykonano": wykonano,
        "akcja": str(wiersz.get("akcja") or ""),
        "powod": powod,
        "id_decyzji": id_decyzji(wiersz),
        "ilosc_sol": ilosc,
        "cena_fill": cena_fill,
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
        "kontrola": kontrola,
    }


def execution_trader(
    wiersz: dict,
    *,
    radar: dict | None = None,
    shield: dict | None = None,
    kapital: float | None = None,
    sciezka: Path | None = None,
    czytaj_stan: bool = True,
) -> dict:
    """Wykonuje zatwierdzone KUP/SPRZEDAJ SOL na portfelu symulacyjnym.

    Korzysta z bieżącego radaru, Shield i Risk Engine. Nie wysyła HTTP
    i nie rusza dziennika. Zlecenie próbne nie zmienia salda.
    Po uzyskaniu blokady portfela i wczytaniu stanu ponawia Validatora
    i wymagane kontrole na aktualnych cenach. Rozliczenie, identyfikator
    i zapis są pod osobną blokadą portfela.
    """
    global _portfel, _portfel_gotowy, _portfel_blad
    wiersz = wiersz or {}

    def wynik(wykonano, powod, kontrola, stan_agenta, ilosc=None, cena_fill=None):
        with _lock:
            return _wynik_execution(
                wykonano=wykonano,
                powod=powod,
                wiersz=wiersz,
                kontrola=kontrola,
                stan_agenta=stan_agenta,
                ilosc=ilosc,
                cena_fill=cena_fill,
            )

    if str(wiersz.get("moneta") or "") != "SOL":
        return wynik(False, "ExecutionTrader obsługuje wyłącznie SOL.", "POMINIETO", "CZEKA")
    if str(wiersz.get("akcja") or "").strip().upper() in ZAKAZANE_AKCJE:
        return wynik(
            False,
            "Nigdy nie wypłacamy środków. Tej operacji nie ma w stanowisku.",
            "BLOKADA",
            "BLOKADA",
        )
    akcja = str(wiersz.get("akcja") or "").strip().upper()
    if akcja not in AKCJE_HANDLOWE:
        return wynik(False, "Dozwolone są tylko KUP i SPRZEDAJ.", "BLOKADA", "BLOKADA")
    if str(wiersz.get("status") or "") != "ZATWIERDZONA_NIEWYSLANA":
        return wynik(
            False,
            "ExecutionTrader wykonuje wyłącznie zatwierdzone, niewysłane decyzje.",
            "POMINIETO",
            "CZEKA",
        )
    if str(wiersz.get("wyslano_on_chain") or WYSLANO_ON_CHAIN) != WYSLANO_ON_CHAIN:
        return wynik(
            False,
            "WYSLANO_ON_CHAIN zostaje nie. ExecutionTrader nie wysyła na sieć.",
            "BLOKADA",
            "BLOKADA",
        )
    if _decyzja_probna(wiersz):
        return wynik(
            False,
            "Zlecenie próbne testuje dziennik i nie zmienia portfela.",
            "POMINIETO",
            "CZEKA",
        )

    udzial = _liczba(wiersz.get("udzial_kapitalu"))
    kwota = _liczba(wiersz.get("kwota_usd"))
    poslizg_zlecenia = _liczba(wiersz.get("poslizg_max"))
    stop = _liczba(wiersz.get("stop_loss"))
    if poslizg_zlecenia is None:
        poslizg_zlecenia = MAX_POSLIZG
    if stop is None:
        stop = STOP_LOSS
    if udzial is None or kwota is None:
        return wynik(False, "Kwota albo udział nie jest skończoną liczbą dodatnią.", "BLOKADA", "BLOKADA")

    prowizja, poslizg = koszty_symulacji()
    if akcja == "KUP" and (prowizja is None or poslizg is None):
        return wynik(
            False,
            "Brak konfiguracji prowizji i poślizgu symulacji. Nowe otwarcie zablokowane.",
            "BLOKADA",
            "BLOKADA",
        )
    if prowizja is None:
        prowizja = 0.0
    poslizg_fill = 0.0 if poslizg is None else poslizg
    if (
        poslizg_fill - MAX_POSLIZG > 1e-12
        or poslizg_fill - poslizg_zlecenia > 1e-12
    ):
        return wynik(False, "Poślizg przekracza 1,5%.", "BLOKADA", "BLOKADA")
    poslizg_do_bramki = max(poslizg_zlecenia, poslizg_fill)

    identyfikator = id_decyzji(wiersz)
    with _id_lock:
        kanoniczna = _zapisane.get(identyfikator) if identyfikator else None
    if kanoniczna is not None and not _decyzje_tozsami(kanoniczna, wiersz):
        return wynik(
            False,
            _powod_sprzecznej_tresci(kanoniczna, wiersz),
            "BLOKADA",
            "BLOKADA",
        )
    fill = None
    qty = None
    powod = ""
    with _portfel_lock:
        _laduj_portfel(sciezka)
        blad = _portfel_blad
        stan = None if _portfel is None else dict(_portfel)
        if blad or stan is None:
            return wynik(
                False,
                blad or "Błąd odczytu stanu portfela. Wykonanie zablokowane.",
                "BLOKADA",
                "BLOKADA",
            )
        if identyfikator and identyfikator in (stan.get("wykonane_id") or []):
            return wynik(
                False,
                "Ta decyzja była już wykonana. Ponowne wypełnienie pominięte.",
                "POMINIETO",
                "AKTYWNY",
            )
        radar, shield, cache = _kopia_cen_i_shield(
            radar, shield, czytaj_stan=czytaj_stan
        )
        teraz = time.monotonic()
        radar_teraz = _radar_przed_wykonaniem(
            radar,
            czytaj_stan=czytaj_stan,
            teraz=teraz,
            cache=cache,
        )
        powod_danych = _blokada_danych_sol(radar_teraz)
        if powod_danych:
            return wynik(False, powod_danych, "BLOKADA", "BLOKADA")
        dozwolony, udzial_zapis, kwota_zapis, bramka = risk_engine(
            {
                "akcja": akcja,
                "udzial": udzial,
                "poslizg": poslizg_do_bramki,
                "stop": stop,
            },
            shield,
            udzial,
            kwota,
            nazwa="SOL",
        )
        if not dozwolony:
            return wynik(
                False,
                bramka.get("powod") or "Risk Engine zatrzymuje wykonanie.",
                "BLOKADA",
                "BLOKADA",
            )
        cena = _liczba(radar_teraz.get("jupiter"))
        if cena is None or cena <= 0:
            return wynik(False, "Brak dodatniej ceny Jupitera do wykonania.", "BLOKADA", "BLOKADA")
        kapital_portfela = _liczba(stan.get("kapital_poczatkowy"))
        if kapital_portfela is None:
            kapital_portfela = _liczba(kapital) if kapital is not None else kapital_usd()
        powod_kwoty = _kwota_z_udzialu(udzial_zapis, float(kapital_portfela or 0.0), kwota_zapis)
        if powod_kwoty:
            return wynik(False, powod_kwoty, "BLOKADA", "BLOKADA")

        otwarta = float(stan["ilosc_sol"]) > 1e-12
        if akcja == "KUP":
            if otwarta:
                return wynik(
                    False,
                    "Pozycja SOL jest już otwarta. Kolejne KUP pominięte.",
                    "POMINIETO",
                    "AKTYWNY",
                )
            qty = _pieniadze(kwota_zapis / cena)
            fill = _pieniadze(cena * (1.0 + poslizg_fill))
            notional = _pieniadze(qty * fill)
            prowizja_usd = _pieniadze(notional * prowizja)
            koszt_poslizgu = _pieniadze(qty * cena * poslizg_fill)
            wydatek = _pieniadze(notional + prowizja_usd)
            if qty <= 0 or wydatek <= 0:
                return wynik(False, "Rozmiar transakcji musi być dodatni.", "BLOKADA", "BLOKADA")
            if float(stan["gotowka_usd"]) + 1e-12 < wydatek:
                return wynik(
                    False,
                    "Brak gotówki na otwarcie pozycji. Gotówka nie spada poniżej zera.",
                    "BLOKADA",
                    "BLOKADA",
                )
            nowa_gotowka = _pieniadze(float(stan["gotowka_usd"]) - wydatek)
            if nowa_gotowka < -1e-12:
                return wynik(
                    False,
                    "Brak gotówki na otwarcie pozycji. Gotówka nie spada poniżej zera.",
                    "BLOKADA",
                    "BLOKADA",
                )
            if nowa_gotowka < 0:
                nowa_gotowka = 0.0
            stan["gotowka_usd"] = nowa_gotowka
            stan["ilosc_sol"] = qty
            stan["cena_wejscia"] = fill
            stan["koszt_wejscia_usd"] = wydatek
            stan["koszty_usd"] = _pieniadze(float(stan["koszty_usd"]) + prowizja_usd + koszt_poslizgu)
            stan["wykonane_id"] = list(stan.get("wykonane_id") or []) + [identyfikator]
            powod = (
                "Otwarto jedną pozycję SOL. Fill "
                + _fmt_usd(fill)
                + ", ilość "
                + f"{qty:.6f}".replace(".", ",")
                + " SOL. WYSLANO_ON_CHAIN=nie."
            )
        else:
            if not otwarta:
                return wynik(
                    False,
                    "Brak pozycji SOL. SPRZEDAJ nie otwiera shorta.",
                    "POMINIETO",
                    "AKTYWNY",
                )
            qty_zlecenie = _pieniadze(kwota_zapis / cena)
            qty = min(float(stan["ilosc_sol"]), qty_zlecenie)
            if qty <= 1e-12:
                return wynik(
                    False,
                    "Brak posiadanego SOL do sprzedaży.",
                    "POMINIETO",
                    "AKTYWNY",
                )
            fill = _pieniadze(cena * (1.0 - poslizg_fill))
            if fill <= 0:
                return wynik(False, "Cena fill po poślizgu nie jest dodatnia.", "BLOKADA", "BLOKADA")
            notional = _pieniadze(qty * fill)
            prowizja_usd = _pieniadze(notional * prowizja)
            wplyw = _pieniadze(notional - prowizja_usd)
            nowa_gotowka = _pieniadze(float(stan["gotowka_usd"]) + wplyw)
            if nowa_gotowka < -1e-12:
                return wynik(
                    False,
                    "Gotówka nie może spaść poniżej zera.",
                    "BLOKADA",
                    "BLOKADA",
                )
            if nowa_gotowka < 0:
                nowa_gotowka = 0.0
            koszt_poslizgu = _pieniadze(qty * cena * poslizg_fill)
            posiadane = float(stan["ilosc_sol"])
            koszt_wejscia = float(stan.get("koszt_wejscia_usd") or 0.0)
            przydzielony = _pieniadze(koszt_wejscia * (qty / posiadane))
            stan["zrealizowany_usd"] = _pieniadze(
                float(stan["zrealizowany_usd"]) + wplyw - przydzielony
            )
            stan["gotowka_usd"] = nowa_gotowka
            pozostalo = _pieniadze(posiadane - qty)
            if pozostalo <= 1e-12:
                stan["ilosc_sol"] = 0.0
                stan["cena_wejscia"] = None
                stan["koszt_wejscia_usd"] = 0.0
            else:
                stan["ilosc_sol"] = pozostalo
                stan["koszt_wejscia_usd"] = _pieniadze(koszt_wejscia - przydzielony)
            stan["koszty_usd"] = _pieniadze(float(stan["koszty_usd"]) + prowizja_usd + koszt_poslizgu)
            stan["wykonane_id"] = list(stan.get("wykonane_id") or []) + [identyfikator]
            powod = (
                "Sprzedano posiadane SOL. Fill "
                + _fmt_usd(fill)
                + ", ilość "
                + f"{qty:.6f}".replace(".", ",")
                + " SOL. WYSLANO_ON_CHAIN=nie."
            )

        try:
            zapisz_portfel(stan, sciezka)
        except OSError as error:
            return wynik(
                False,
                "Zapis stanu portfela nie powiódł się: " + str(error) + ". Saldo nie zostało zmienione.",
                "BLOKADA",
                "BLAD",
            )
        _portfel = dict(stan)
        _portfel_blad = ""
        _portfel_gotowy = True
        ilosc_wynik = stan["ilosc_sol"] if akcja == "KUP" else qty

    widok = widok_portfela(radar_teraz)
    with _lock:
        _ustaw_portfel_agenta(widok)
        return _wynik_execution(
            wykonano=True,
            powod=powod,
            wiersz=wiersz,
            kontrola="WYKONANO",
            stan_agenta="AKTYWNY",
            ilosc=ilosc_wynik,
            cena_fill=fill,
        )


def zlecenie_probne(
    akcja: str = "KUP",
    udzial: float = 0.05,
    sciezka: Path | None = None,
    shield: dict | None = None,
    radar: dict | None = None,
    kapital: float | None = None,
    czytaj_stan: bool = True,
) -> dict:
    """Jedno zlecenie próbne. Zapis trafia do dziennika i nie wychodzi on-chain."""
    akcja_n = str(akcja or "KUP").strip().upper()
    if akcja_n in ZAKAZANE_AKCJE:
        return zablokuj_wyplate("zlecenie próbne", sciezka)
    try:
        udzial_f = float(udzial)
    except (TypeError, ValueError):
        udzial_f = 0.05
    if not math.isfinite(udzial_f):
        udzial_f = float("nan")
    if kapital is None:
        kapital = kapital_usd()
    rynek = {}
    wymiary = {}
    if czytaj_stan:
        moneta = _moneta_sol()
        if shield is None:
            shield = moneta["shield"]
        if radar is None:
            radar = _radar_sol()
        rynek = moneta["rynek"]
        wymiary = moneta["wymiary"]
    radar = radar or {}
    if radar.get("wynik_luki") is not None:
        wymiary = {**wymiary, "luki": radar.get("wynik_luki")}
    kapital_f = _liczba(kapital)
    kwota = udzial_f * kapital_f if kapital_f is not None else float("nan")
    powod_danych = _blokada_danych_sol(radar)
    if powod_danych:
        dozwolony = False
        udzial_f = 0.0
        kwota = 0.0
        bramka = {"ok": False, "powod": powod_danych}
    else:
        dozwolony, udzial_f, kwota, bramka = risk_engine(
            {
                "akcja": akcja_n,
                "udzial": udzial_f,
                "poslizg": MAX_POSLIZG,
                "stop": STOP_LOSS,
            },
            shield,
            udzial_f,
            kwota,
            nazwa="SOL",
        )
    uzasadnienie = zbuduj_uzasadnienie({
        "luka": radar.get("luka"),
        "jupiter": radar.get("jupiter"),
        "mediana": radar.get("mediana_cex"),
        "wymiary": wymiary,
        "plynnosc_usd": rynek.get("plynnosc_usd"),
        "zmiana_h1_pct": rynek.get("zmiana_h1_pct"),
        "shield": shield or {},
        "bramka": bramka,
        "udzial": udzial_f if dozwolony else 0.0,
        "kwota": kwota,
        "kapital": kapital,
        "akcja": akcja_n,
        "extra": (
            "Zlecenie próbne DRY_RUN. Harvest zapisuje ten jeden wpis. "
            "Panel nie wysyła go na sieć i nie używa klucza."
        ),
    })
    wiersz = _wiersz_decyzji(
        "SOL",
        akcja_n,
        udzial_f if dozwolony else 0.0,
        kwota,
        "ZATWIERDZONA" if dozwolony else "ODRZUCONA",
        uzasadnienie,
    )
    wiersz["_probne"] = True
    return zapisz_decyzje(wiersz, sciezka)


def zablokuj_wyplate(zrodlo: str, sciezka: Path | None = None) -> dict:
    wiersz = _wiersz_decyzji(
        moneta="",
        akcja="WYPLATA",
        udzial=0.0,
        kwota=0.0,
        status="ZAKAZANA",
        uzasadnienie=(
            f"Żądanie wypłaty ({zrodlo}) odrzucone. "
            "Stanowisko nie wypłaca środków i nie ma takiej ścieżki. "
            "Wypłata środków jest zablokowana."
        ),
    )
    return zapisz_decyzje(wiersz, sciezka)


def _laduj_dziennik() -> None:
    global _dziennik_gotowy
    if _dziennik_gotowy:
        return
    sciezka = sciezka_dziennika()
    try:
        wiersze = czytaj_dziennik(sciezka, 40)
    except OSError:
        wiersze = []
    _laduj_indeks_decyzji(sciezka)
    with _lock:
        if not _dziennik_gotowy:
            _dziennik[:] = wiersze
            _dziennik_gotowy = True


def _ustaw_agenta(nazwa: str, stan: str, tekst: str) -> None:
    _state["agenci"][nazwa] = {"nazwa": nazwa, "stan": stan, "tekst": tekst}


def _kontekst_swiec_sniper(widok: dict | None = None) -> dict:
    """Quant Candle jako kontekst. Formacja nie daje zgody na handel."""
    if widok is None:
        widok = widok_quant_candle()
    return {
        "zrodlo": widok.get("zrodlo") or "",
        "czas_zamkniecia_utc": widok.get("czas_zamkniecia_utc"),
        "status": widok.get("status") or "",
        "formacja": widok.get("formacja"),
        "oznaczenia": list(widok.get("oznaczenia") or []),
        "nie_jest_sygnalem": True,
    }


def _widok_decyzji_sniper(wiersz: dict | None) -> dict | None:
    if not wiersz:
        return None
    return {
        "moneta": wiersz.get("moneta") or "SOL",
        "akcja": wiersz.get("akcja") or "",
        "status": wiersz.get("status") or "",
        "id_decyzji": id_decyzji(wiersz),
        "udzial_kapitalu": wiersz.get("udzial_kapitalu"),
        "kwota_usd": wiersz.get("kwota_usd"),
    }


def _zapis_brak() -> dict:
    return {
        "stan": "BRAK",
        "powod": "Brak zapisu. Strategia nie wygenerowała nowej decyzji.",
    }


def _wykonanie_brak() -> dict:
    return {
        "stan": "BRAK",
        "powod": "Brak wykonania. SYGNAŁ nie oznacza zlecenia.",
        "wykonano": False,
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
    }


def _ustaw_sniper(
    stan: str,
    powod: str,
    *,
    decyzja: dict | None = None,
    zapis: dict | None = None,
    wykonanie: dict | None = None,
) -> None:
    """Karta Sniper. Wołana także gdy strategia zwraca None, bez starej zgody."""
    _state["sniper"] = {
        "stan": stan,
        "powod": powod,
        "decyzja": decyzja,
        "zapis": zapis or _zapis_brak(),
        "wykonanie": wykonanie or _wykonanie_brak(),
        "swiece": _kontekst_swiec_sniper(),
        "moneta": "SOL",
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
        "wyplaty": "ZAKAZANE",
        "dry_run": True,
    }
    _ustaw_agenta("Sniper", stan, "Sniper: " + stan + ". " + powod)


def _uzupelnij_sniper_zapis(wiersz: dict) -> None:
    sniper = _state.get("sniper")
    if not sniper:
        return
    if wiersz.get("_zapis_sprzeczny"):
        sniper["zapis"] = {
            "stan": "BLOKADA",
            "powod": str(
                wiersz.get("_powod_sprzecznosci")
                or "Sprzeczna treść pod identyfikatorem decyzji. Odrzucono przed wykonaniem."
            ),
        }
        sniper["stan"] = "BLOKADA"
        sniper["powod"] = sniper["zapis"]["powod"]
        sniper["decyzja"] = _widok_decyzji_sniper(wiersz)
        _ustaw_agenta("Sniper", "BLOKADA", "Sniper: BLOKADA. " + sniper["powod"])
        return
    if wiersz.get("_zapis_pominiety"):
        sniper["zapis"] = {
            "stan": "POMINIETO",
            "powod": "Ten sam identyfikator decyzji nie powoduje drugiego zapisu.",
        }
        sniper["decyzja"] = _widok_decyzji_sniper(wiersz)
    else:
        sniper["zapis"] = {
            "stan": "ZAPISANO",
            "powod": "Zapisano decyzję SOL w dzienniku. Status "
            + str(wiersz.get("status") or "")
            + ".",
        }
        if sniper.get("decyzja") is None:
            sniper["decyzja"] = _widok_decyzji_sniper(wiersz)


def _uzupelnij_sniper_zapis_blad(powod: str) -> None:
    sniper = _state.get("sniper")
    if not sniper:
        return
    sniper["zapis"] = {
        "stan": "BLAD",
        "powod": "Zapis dziennika nie powiódł się: " + powod,
    }


def _ograniczenie_portfela(powod: str) -> bool:
    tekst = powod or ""
    return any(
        fragment in tekst
        for fragment in (
            "Pozycja SOL jest już otwarta",
            "Brak pozycji SOL",
            "Brak posiadanego SOL",
            "Brak gotówki",
        )
    )


def _uzupelnij_sniper_wykonanie(wiersz: dict, wynik: dict | None) -> None:
    sniper = _state.get("sniper")
    if not sniper:
        return
    wynik = wynik or {}
    wykonano = bool(wynik.get("wykonano"))
    kontrola = str(wynik.get("kontrola") or "")
    powod = str(wynik.get("powod") or "")
    if wykonano:
        stan_w = "WYKONANO"
    elif kontrola == "BLOKADA":
        stan_w = "BLOKADA"
    elif kontrola == "POMINIETO":
        stan_w = "POMINIETO"
    elif kontrola == "ODCZYT":
        stan_w = "ODCZYT"
    else:
        stan_w = "BRAK"
    sniper["wykonanie"] = {
        "stan": stan_w,
        "powod": powod,
        "wykonano": wykonano,
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
    }
    if sniper.get("decyzja") is None:
        sniper["decyzja"] = _widok_decyzji_sniper(wiersz)
    if sniper.get("stan") == "SYGNAŁ":
        if kontrola == "BLOKADA":
            sniper["stan"] = "BLOKADA"
            sniper["powod"] = powod or "Kontrola danych albo ryzyka nie przeszła przed wykonaniem."
        elif kontrola == "POMINIETO" and (
            _ograniczenie_portfela(powod) or "już wykonana" in powod
        ):
            sniper["stan"] = "CZEKA"
            sniper["powod"] = powod
    _ustaw_agenta(
        "Sniper",
        sniper["stan"],
        "Sniper: " + sniper["stan"] + ". " + sniper["powod"],
    )


def reset_sniper() -> None:
    """Czyści kartę Sniper i indeks zapisanych decyzji. Testy."""
    with _id_lock:
        _zapisane.clear()
        _indeks_wczytane.clear()
    with _lock:
        _state.pop("sniper", None)
        if "Sniper" in (_state.get("agenci") or {}):
            _ustaw_agenta("Sniper", "CZEKA", "Start stanowiska.")


def _ustaw_risk(kontrola: str, powod: str, stan: str) -> None:
    """Widok Risk Engine. Limity i blokada wypłaty zostają stałe."""
    _state["risk"] = {
        "kontrola": kontrola,
        "powod": powod,
        "udzial_max": MAX_UDZIAL,
        "poslizg_max": MAX_POSLIZG,
        "stop_loss": STOP_LOSS,
        "wyplaty": "ZAKAZANE",
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
    }
    _ustaw_agenta("Risk Engine", stan, "Kontrola " + kontrola + ". " + powod)


def _odswiez_risk_bez_nowej_decyzji(shield: dict | None) -> None:
    """Stan karty, gdy decyzja_luki nie zwraca nowego wiersza.

    Cooldown nie zostawia poprzedniej zgody, gdy Shield już blokuje.
    """
    _, _, _, bramka = risk_engine(
        {
            "akcja": "KUP",
            "udzial": MAX_UDZIAL,
            "poslizg": MAX_POSLIZG,
            "stop": STOP_LOSS,
        },
        shield,
        MAX_UDZIAL,
        1.0,
    )
    if bramka["ok"]:
        _ustaw_risk(
            "CZUWA",
            "Obowiązuje przerwa 2 minuty od poprzedniej decyzji SOL. "
            "Udział do 35% kapitału, poślizg do 1,5%, stop-loss −5%. Wypłata zablokowana.",
            "AKTYWNY",
        )
        _ustaw_agenta(
            "Tripwire",
            "AKTYWNY",
            "Czuwa. Maksimum 35% kapitału, poślizg 1,5%, stop-loss −5%. Wypłata zablokowana.",
        )
        return
    powod = bramka.get("powod") or "Shield albo Tripwire zatrzymuje transakcję."
    _ustaw_agenta("Tripwire", "BLOKADA", powod)
    _ustaw_risk("BLOKADA", powod, "BLOKADA")


def _rezerwuj(klucz: tuple[str, str], teraz: float, przerwa: float = 120.0) -> bool:
    """Brak poprzedniej decyzji nie jest decyzją z chwili 0 i nie blokuje pierwszej."""
    with _lock:
        poprzednia = _cooldown.get(klucz)
        if poprzednia is not None and teraz - poprzednia < przerwa:
            return False
        _cooldown[klucz] = teraz
        return True


def _rozmiar_do_zapisu(udzial: float, kwota: float, dozwolony: bool, bramka: dict) -> tuple[bool, float, float, dict]:
    if dozwolony and (
        not math.isfinite(udzial)
        or not math.isfinite(kwota)
        or udzial <= 0
        or kwota <= 0
    ):
        dozwolony = False
        bramka = {
            "ok": False,
            "powod": "Kwota albo udział nie jest skończoną liczbą dodatnią.",
        }
    if not dozwolony:
        return False, 0.0, 0.0, bramka
    return True, udzial, kwota, bramka


def decyzja_luki(
    radar: dict,
    shield: dict | None,
    kapital: float,
    teraz: float | None = None,
    moneta: dict | None = None,
) -> dict | None:
    """Zwraca wiersz dziennika albo None, gdy nie ma nowej transakcji."""
    teraz = time.monotonic() if teraz is None else teraz
    luka = _liczba(radar.get("luka"))
    kontrola = (radar.get("validator") or {}).get("kontrola")
    if kontrola == "BLOKADA" or not radar.get("swieze") or luka is None or shield is None:
        return None
    if abs(luka) < PROG_LUKI:
        return None
    akcja = "KUP" if luka < 0 else "SPRZEDAJ"
    if not _rezerwuj(("SOL", akcja), teraz):
        return None
    sila = min(1.0, (abs(luka) - PROG_LUKI) / 0.006)
    udzial = dobierz_udzial(sila)
    if shield.get("werdykt") == "OSTRZEZENIE":
        udzial = min(MAX_UDZIAL, udzial * 0.5)
    kapital_f = _liczba(kapital)
    kwota = udzial * kapital_f if kapital_f is not None else float("nan")
    dozwolony, udzial_zapis, kwota_zapis, bramka = risk_engine(
        {
            "akcja": akcja,
            "udzial": udzial,
            "poslizg": MAX_POSLIZG,
            "stop": STOP_LOSS,
        },
        shield,
        udzial,
        kwota,
    )
    status = "ZATWIERDZONA" if dozwolony else "ODRZUCONA"
    rynek = (moneta or {}).get("rynek") or {}
    wymiary = dict((moneta or {}).get("wymiary") or {})
    wymiary["luki"] = radar.get("wynik_luki")
    extra = (
        "Trigger: luka SOL przekracza próg 0,40% i wszystkie cztery kwotowania są świeże."
        if dozwolony
        else "Trigger widzi lukę, ale bramka ją zatrzymuje."
    )
    if not dozwolony:
        extra += " Rozważany udział " + _fmt_pct(udzial) + " nie został przyznany."
    uzasadnienie = zbuduj_uzasadnienie({
        "luka": luka,
        "jupiter": radar.get("jupiter"),
        "mediana": radar.get("mediana_cex"),
        "wymiary": wymiary,
        "plynnosc_usd": rynek.get("plynnosc_usd"),
        "zmiana_h1_pct": rynek.get("zmiana_h1_pct"),
        "shield": shield,
        "bramka": bramka,
        "udzial": udzial_zapis,
        "kwota": kwota_zapis,
        "kapital": kapital_f if kapital_f is not None else kapital,
        "akcja": akcja,
        "przeplyw_opis": (moneta or {}).get("przeplyw_opis"),
        "extra": extra,
    })
    wiersz = _wiersz_decyzji(
        "SOL",
        akcja,
        udzial_zapis,
        kwota_zapis,
        status,
        uzasadnienie,
    )
    wiersz["_risk"] = {
        "kontrola": "PRZEPUSZCZA" if dozwolony else "BLOKADA",
        "powod": bramka.get("powod") or "",
    }
    return wiersz


def decyzja_monety(moneta: dict, kapital: float, teraz: float | None = None) -> dict | None:
    teraz = time.monotonic() if teraz is None else teraz
    if moneta.get("bazowy"):
        return None
    shield = moneta.get("shield") or {}
    wymiary = moneta.get("wymiary") or {}
    rynek = moneta.get("rynek") or {}
    luka = _liczba(moneta.get("luka"))
    dynamika = _liczba(rynek.get("zmiana_h1_pct"))
    przeplyw = _liczba(wymiary.get("przeplywy"))
    hype = _liczba(wymiary.get("hype")) or 0.0
    plynnosc = _liczba(rynek.get("plynnosc_usd")) or 0.0
    sygnal = None
    if luka is not None and abs(luka) >= 0.01 and plynnosc >= 25000:
        sygnal = "KUP" if luka < 0 else "SPRZEDAJ"
        sila = min(1.0, abs(luka) / 0.02)
        opis = "Trigger: luka między pulami DEX wynosi " + _fmt_pct(luka) + "."
    elif (
        plynnosc >= 25000
        and dynamika is not None
        and przeplyw is not None
        and (hype >= 60 or abs(dynamika) >= 3)
    ):
        if przeplyw >= 62 and dynamika > 0:
            sygnal = "KUP"
            sila = min(1.0, (przeplyw - 50) / 50)
            opis = "Trigger: przewaga kupna i dodatnia dynamika."
        elif przeplyw <= 38 and dynamika < 0:
            sygnal = "SPRZEDAJ"
            sila = min(1.0, (50 - przeplyw) / 50)
            opis = "Trigger: przewaga sprzedaży i ujemna dynamika."
        else:
            return None
    else:
        return None

    klucz = (moneta.get("nazwa") or moneta.get("mint") or "?", sygnal)
    if not _rezerwuj(klucz, teraz):
        return None
    udzial = dobierz_udzial(sila)
    if shield.get("werdykt") == "OSTRZEZENIE":
        udzial *= 0.5
    udzial = min(MAX_UDZIAL, udzial)
    kapital_f = _liczba(kapital)
    kwota = udzial * kapital_f if kapital_f is not None else float("nan")
    dozwolony, udzial_zapis, kwota_zapis, bramka = risk_engine(
        {
            "akcja": sygnal,
            "udzial": udzial,
            "poslizg": MAX_POSLIZG,
            "stop": STOP_LOSS,
        },
        shield,
        udzial,
        kwota,
        mint=moneta.get("mint"),
    )
    uzasadnienie = zbuduj_uzasadnienie({
        "luka": luka,
        "jupiter": None,
        "mediana": None,
        "wymiary": wymiary,
        "plynnosc_usd": plynnosc,
        "zmiana_h1_pct": dynamika,
        "shield": shield,
        "bramka": bramka,
        "udzial": udzial_zapis,
        "kwota": kwota_zapis,
        "kapital": kapital_f if kapital_f is not None else kapital,
        "akcja": sygnal,
        "przeplyw_opis": moneta.get("przeplyw_opis"),
        "extra": opis if dozwolony else opis + " Rozważany udział " + _fmt_pct(udzial) + " nie został przyznany.",
    })
    return _wiersz_decyzji(
        moneta.get("nazwa") or "?",
        sygnal,
        udzial_zapis,
        kwota_zapis,
        "ZATWIERDZONA" if dozwolony else "ODRZUCONA",
        uzasadnienie,
    )


def _wyglada_jak_mint(value: str) -> bool:
    if not value or not (32 <= len(value) <= 44):
        return False
    alfabet = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
    return all(znak in alfabet for znak in value)


def monety_ze_skanera(base: Path | None = None) -> list[dict]:
    base = base or katalog_skanera()
    znalezione = []
    widziane = set()
    for nazwa_pliku, limit in (("wyniki.csv", 30), ("monitor_v4_history.csv", 80)):
        path = base / nazwa_pliku
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                wiersze = list(csv.DictReader(handle))[-limit:]
        except (OSError, csv.Error, UnicodeError):
            continue
        for wiersz in wiersze:
            mint = ""
            for klucz in ("mint", "adres", "address", "token_address", "token"):
                kandydat = (wiersz.get(klucz) or "").strip()
                if _wyglada_jak_mint(kandydat):
                    mint = kandydat
                    break
            etykieta = (
                wiersz.get("para")
                or wiersz.get("token")
                or wiersz.get("symbol")
                or mint
                or ""
            ).strip()
            if not etykieta or etykieta in widziane or mint == SOL_MINT:
                continue
            widziane.add(etykieta)
            znalezione.append({
                "nazwa": etykieta,
                "mint": mint,
                "plynnosc_usd": _liczba(wiersz.get("plynnosc_usd")),
                "wolumen_24h_usd": _liczba(wiersz.get("wolumen_24h_usd")),
                "cena_usd": _liczba(wiersz.get("cena_usd")),
            })
    return znalezione[:8]


def parsuj_rynek_dex(payload: dict, mint: str) -> list[dict]:
    pary = []
    for pair in payload.get("pairs") or []:
        if pair.get("chainId") not in (None, "solana"):
            continue
        base = (pair.get("baseToken") or {}).get("address")
        if base != mint:
            continue
        tx = (pair.get("txns") or {}).get("h1") or {}
        try:
            buys = int(tx.get("buys") or 0)
            sells = int(tx.get("sells") or 0)
        except (TypeError, ValueError):
            buys, sells = 0, 0
        price = _liczba(pair.get("priceUsd")) or 0.0
        liq = _liczba((pair.get("liquidity") or {}).get("usd")) or 0.0
        volume = _liczba((pair.get("volume") or {}).get("h1")) or 0.0
        change = _liczba((pair.get("priceChange") or {}).get("h1"))
        symbol = (pair.get("baseToken") or {}).get("symbol") or ""
        quote = (pair.get("quoteToken") or {}).get("symbol") or ""
        pary.append({
            "dex": pair.get("dexId") or "",
            "para": f"{symbol}/{quote}".strip("/"),
            "plynnosc_usd": liq,
            "price_usd": price,
            "buys": buys,
            "sells": sells,
            "volume_h1": volume,
            "zmiana_h1_pct": change,
            "txns_h1": buys + sells,
        })
    pary.sort(key=lambda item: item["plynnosc_usd"], reverse=True)
    return pary


def parsuj_mint_rpc(payload: dict) -> dict:
    info = payload["result"]["value"]["data"]["parsed"]["info"]
    fee = 0
    for ext in info.get("extensions") or []:
        if ext.get("extension") == "transferFeeConfig":
            newer = (ext.get("state") or {}).get("newerTransferFee") or {}
            fee = int(newer.get("transferFeeBasisPoints") or 0)
    return {
        "mint_authority": info.get("mintAuthority"),
        "freeze_authority": info.get("freezeAuthority"),
        "supply": int(info.get("supply") or 0),
        "decimals": int(info.get("decimals") or 0),
        "fee_bps": fee,
    }


def parsuj_najwieksze(payload: dict, supply: int) -> list[dict]:
    out = []
    for row in (payload.get("result") or {}).get("value") or []:
        amount = int(row.get("amount") or 0)
        udzial = (amount / supply) if supply else None
        ui = row.get("uiAmount")
        out.append({
            "konto": row.get("address"),
            "wlasciciel": None,
            "udzial": udzial,
            "ilosc": float(ui) if ui is not None else None,
        })
        if len(out) >= 5:
            break
    return out


def uzupelnij_wlascicieli(konta: list[dict], payload: dict) -> None:
    values = (payload.get("result") or {}).get("value") or []
    for konto, value in zip(konta, values):
        try:
            konto["wlasciciel"] = value["data"]["parsed"]["info"]["owner"]
        except (TypeError, KeyError):
            continue


def parsuj_rugcheck(payload: dict) -> dict:
    lp = payload.get("lpLockedPct")
    return {
        "risks": list(payload.get("risks") or []),
        "lp_locked_pct": None if lp is None else float(lp),
    }


def _rpc(method: str, params: list, otwieracz) -> dict:
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": params,
    }).encode("utf-8")
    return otwieracz(_RPC, data=body, timeout=5)


def _opisz_przeplyw(mint: str, rynek: dict, holders: list[dict]) -> str:
    kupna = rynek.get("buys")
    sprzedaz = rynek.get("sells")
    tekst = (
        f"na największej parze DEX w ostatniej godzinie kupna {kupna if kupna is not None else 'brak'}, "
        f"sprzedaż {sprzedaz if sprzedaz is not None else 'brak'}."
    )
    poprzednie = _stany_kont.get(mint, {})
    zmiany = []
    for holder in holders:
        adres = holder.get("wlasciciel") or holder.get("konto")
        ilosc = holder.get("ilosc")
        if not adres or ilosc is None or adres not in poprzednie:
            continue
        delta = ilosc - poprzednie[adres]
        if abs(delta) > 0:
            zmiany.append((delta, adres))
    _stany_kont[mint] = {
        (h.get("wlasciciel") or h.get("konto")): h["ilosc"]
        for h in holders
        if (h.get("wlasciciel") or h.get("konto")) and h.get("ilosc") is not None
    }
    if not holders:
        return tekst + " Najwięksi posiadacze: brak odczytu kont."
    if not zmiany:
        return (
            tekst
            + " Zmiana sald największych kont od poprzedniego odczytu: brak albo pierwszy odczyt. "
            "To nie jest pełny graf przelewów, tylko te konta i nierównowaga kupna/sprzedaży."
        )
    zmiany.sort(key=lambda item: abs(item[0]), reverse=True)
    delta, adres = zmiany[0]
    kierunek = "zwiększyło stan" if delta > 0 else "zmniejszyło stan"
    return (
        tekst
        + f" Największa zmiana wśród czołowych kont: {adres[:4]}…{adres[-4:]} {kierunek} "
        f"o {abs(delta):.4g}. To różnica sald między odczytami, nie pełny graf portfeli."
    )


def zbuduj_monete(nazwa: str, mint: str, rynek: dict, shield: dict, luka: float | None, bazowy: bool, przeplyw_opis: str) -> dict:
    return {
        "nazwa": nazwa,
        "mint": mint,
        "bazowy": bazowy,
        "luka": luka,
        "wymiary": wymiary_z_rynku(rynek, luka),
        "rynek": {
            "plynnosc_usd": rynek.get("plynnosc_usd"),
            "zmiana_h1_pct": rynek.get("zmiana_h1_pct"),
            "buys": rynek.get("buys"),
            "sells": rynek.get("sells"),
            "volume_h1": rynek.get("volume_h1"),
            "para": rynek.get("para") or "",
            "dex": rynek.get("dex") or "",
            "price_usd": rynek.get("price_usd"),
        },
        "shield": shield,
        "przeplyw_opis": przeplyw_opis,
    }


def _stan_wartosci(value) -> tuple[str, float | None]:
    """Oddziela brak, zero, liczbę i błąd. Nic nie dopisuje."""
    if value is None or value == "":
        return "brak", None
    liczba = _liczba(value)
    if liczba is None:
        return "blad", None
    if liczba == 0:
        return "zero", 0.0
    return "liczba", liczba


def _stan_nieujemny(value) -> tuple[str, float | None]:
    """Jak _stan_wartosci, ale ujemna wartość to błąd danych."""
    stan, liczba = _stan_wartosci(value)
    if stan in ("brak", "blad"):
        return stan, None
    if liczba is None or liczba < 0:
        return "blad", None
    return stan, liczba


def _mapa(value) -> dict:
    return value if isinstance(value, dict) else {}


def _ocena_w_skali(ocena: float) -> tuple[str, float | None]:
    """Oceny Scouta są w 0–100. Poza skalą to błąd, bez obcinania."""
    if not math.isfinite(ocena) or ocena < 0 or ocena > 100:
        return "blad", None
    ocena = round(ocena, 1)
    if ocena == 0:
        return "zero", 0.0
    return "liczba", ocena


def _ocena_z_zrodla(stan: str, wymiary_ocena, wyliczona: float) -> tuple[str, float | None]:
    """Zero ze źródła zostaje zerem. Stara ocena nie nadpisuje zera ani braku."""
    if stan in ("brak", "blad"):
        return stan, None
    if stan == "zero":
        return _ocena_w_skali(wyliczona)
    ocena = _liczba(wymiary_ocena)
    if ocena is None:
        ocena = wyliczona
    return _ocena_w_skali(ocena)


def _wymiar_plynnosc(rynek: dict, wymiary: dict) -> tuple[str, float | None]:
    stan, usd = _stan_nieujemny(rynek.get("plynnosc_usd"))
    if stan in ("brak", "blad"):
        return stan, None
    return _ocena_z_zrodla(stan, wymiary.get("plynnosc"), wynik_plynnosci(usd))


def _wymiar_dynamika(rynek: dict, wymiary: dict) -> tuple[str, float | None]:
    stan, zmiana = _stan_wartosci(rynek.get("zmiana_h1_pct"))
    if stan in ("brak", "blad"):
        return stan, None
    return _ocena_z_zrodla(stan, wymiary.get("dynamika"), wynik_dynamiki(zmiana))


def _wymiar_przeplywy(rynek: dict, wymiary: dict) -> tuple[str, float | None]:
    stan_kupna, kupna = _stan_nieujemny(rynek.get("buys"))
    stan_sprzedazy, sprzedaz = _stan_nieujemny(rynek.get("sells"))
    if stan_kupna == "blad" or stan_sprzedazy == "blad":
        return "blad", None
    if stan_kupna == "brak" or stan_sprzedazy == "brak":
        return "brak", None
    stan = "zero" if stan_kupna == "zero" and stan_sprzedazy == "zero" else "liczba"
    return _ocena_z_zrodla(stan, wymiary.get("przeplywy"), wynik_przeplywu(kupna, sprzedaz))


def _wymiar_hype(rynek: dict, wymiary: dict) -> tuple[str, float | None]:
    stan_wolumenu, wolumen = _stan_nieujemny(rynek.get("volume_h1"))
    stan_tx, txns = _stan_nieujemny(rynek.get("txns_h1"))
    if stan_wolumenu == "blad" or stan_tx == "blad":
        return "blad", None
    if stan_wolumenu == "brak" and stan_tx == "brak":
        return "brak", None
    stan = "zero" if stan_wolumenu in ("brak", "zero") and stan_tx in ("brak", "zero") else "liczba"
    return _ocena_z_zrodla(
        stan,
        wymiary.get("hype"),
        wynik_hype(
            wolumen if stan_wolumenu != "brak" else None,
            rynek.get("plynnosc_usd"),
            txns if stan_tx != "brak" else None,
        ),
    )


def _wynik_scout(
    plynnosc: tuple[str, float | None],
    dynamika: tuple[str, float | None],
    przeplywy: tuple[str, float | None],
    hype: tuple[str, float | None],
) -> tuple[str, float | None]:
    """Wynik tylko z kompletnych czterech ocen. Braków nie wstawia jako zera."""
    stany = (plynnosc, dynamika, przeplywy, hype)
    if any(stan == "blad" for stan, _wartosc in stany):
        return "blad", None
    if any(stan == "brak" or wartosc is None for stan, wartosc in stany):
        return "brak", None
    wynik = round(sum(wartosc for _stan, wartosc in stany) / 4.0, 1)
    if wynik == 0:
        return "zero", 0.0
    return "liczba", wynik


def _filtry_kandydata(moneta: dict) -> tuple[bool, str]:
    """Progi z decyzja_monety, bez zapisu i bez cooldownu."""
    if not isinstance(moneta, dict):
        return False, "błędny rekord monety"
    if moneta.get("bazowy"):
        return False, "aktywo bazowe SOL zostaje przy ExecutionTrader"
    rynek = _mapa(moneta.get("rynek"))
    wymiary = _mapa(moneta.get("wymiary"))
    stan_plynnosci, plynnosc = _stan_nieujemny(rynek.get("plynnosc_usd"))
    if stan_plynnosci == "blad":
        return False, "błąd danych"
    if stan_plynnosci == "brak" or plynnosc is None or plynnosc < 25000:
        return False, "brak filtra płynności 25 000 USD"
    luka = _liczba(moneta.get("luka"))
    if luka is not None and abs(luka) >= 0.01:
        return True, "filtr luki między pulami DEX"
    dynamika = _liczba(rynek.get("zmiana_h1_pct"))
    przeplyw_stan, przeplyw = _wymiar_przeplywy(rynek, wymiary)
    hype_stan, hype = _wymiar_hype(rynek, wymiary)
    if przeplyw_stan == "blad" or hype_stan == "blad":
        return False, "błąd danych"
    if dynamika is None or przeplyw_stan == "brak" or przeplyw is None:
        return False, "nie spełnia filtrów dynamiki, przepływów i hype"
    hype_ok = (hype is not None and hype_stan not in ("brak", "blad") and hype >= 60) or abs(dynamika) >= 3
    if not hype_ok:
        return False, "nie spełnia filtrów dynamiki, przepływów i hype"
    if przeplyw >= 62 and dynamika > 0:
        return True, "filtr przewagi kupna i dodatniej dynamiki"
    if przeplyw <= 38 and dynamika < 0:
        return True, "filtr przewagi sprzedaży i ujemnej dynamiki"
    return False, "nie spełnia filtrów dynamiki, przepływów i hype"


def _opis_wymiaru(etykieta: str, stan: str, wartosc: float | None) -> str:
    if stan == "blad":
        return etykieta + " błąd danych"
    if stan == "brak" or wartosc is None:
        return etykieta + " brak"
    return etykieta + " " + _fmt_pkt(wartosc)


def _uzasadnienie_scout(
    *,
    nazwa: str,
    mint: str,
    wynik_stan: str,
    wynik: float | None,
    plynnosc: tuple[str, float | None],
    dynamika: tuple[str, float | None],
    przeplywy: tuple[str, float | None],
    hype: tuple[str, float | None],
    werdykt: str,
    powody: list,
    dopuszczony: bool,
    filtr: str,
    zrodlo: str | None,
    czas_utc: str | None,
) -> str:
    zdania = [
        "Scout: "
        + (nazwa or "brak nazwy")
        + (", mint " + mint if mint else ", mint brak")
        + ".",
        "Oceny: "
        + ", ".join((
            _opis_wymiaru("płynność", plynnosc[0], plynnosc[1]),
            _opis_wymiaru("dynamika", dynamika[0], dynamika[1]),
            _opis_wymiaru("przepływy", przeplywy[0], przeplywy[1]),
            _opis_wymiaru("hype", hype[0], hype[1]),
        ))
        + ".",
    ]
    if wynik_stan == "blad":
        zdania.append("Wyniku nie wyliczono z błędnych danych.")
    elif wynik_stan == "brak" or wynik is None:
        zdania.append("Wyniku nie uzupełniono z brakujących wymiarów.")
    else:
        zdania.append("Wynik " + _fmt_pkt(wynik) + ".")
    zdania.append("Shield " + (werdykt or "brak") + ".")
    if powody:
        zdania.append("Shield: " + "; ".join(str(powod) for powod in powody) + ".")
    zdania.append(filtr + ".")
    if werdykt == "BLOKADA" or not dopuszczony:
        zdania.append("Nie dopuszczony do handlu.")
    else:
        zdania.append("Dopuszczony do handlu według Shield i filtrów panelu.")
    if zrodlo:
        zdania.append("Źródło " + zrodlo + ".")
    if czas_utc:
        zdania.append("Czas danych " + czas_utc + ".")
    zdania.append("Scout tylko porządkuje dane panelu, bez zlecenia i bez nowej strategii.")
    return " ".join(zdania)


def _wiersz_scout(moneta: dict, kolejnosc: int) -> dict:
    rynek = _mapa(moneta.get("rynek"))
    wymiary = _mapa(moneta.get("wymiary"))
    shield = _mapa(moneta.get("shield"))
    mint = str(moneta.get("mint") or "").strip()
    nazwa = str(moneta.get("nazwa") or "").strip()
    plynnosc = _wymiar_plynnosc(rynek, wymiary)
    dynamika = _wymiar_dynamika(rynek, wymiary)
    przeplywy = _wymiar_przeplywy(rynek, wymiary)
    hype = _wymiar_hype(rynek, wymiary)
    wynik_stan, wynik = _wynik_scout(plynnosc, dynamika, przeplywy, hype)
    werdykt = str(shield.get("werdykt") or "")
    kandydat, filtr = _filtry_kandydata(moneta)
    blad_danych = (
        wynik_stan == "blad"
        or any(stan == "blad" for stan, _wartosc in (plynnosc, dynamika, przeplywy, hype))
    )
    if blad_danych:
        dopuszczony = False
        kandydat = False
        filtr = "błąd danych"
    elif werdykt == "BLOKADA":
        dopuszczony = False
        kandydat = False
        filtr = "blokada Shield"
    elif not mint:
        dopuszczony = False
    elif werdykt not in WERDYKTY_DO_HANDLU:
        dopuszczony = False
    elif moneta.get("bazowy"):
        dopuszczony = False
    else:
        dopuszczony = kandydat
    zrodlo_surowe = rynek.get("dex")
    zrodlo = zrodlo_surowe.strip() if isinstance(zrodlo_surowe, str) and zrodlo_surowe.strip() else None
    czas_surowy = moneta.get("czas_utc")
    czas_utc = czas_surowy.strip() if isinstance(czas_surowy, str) and czas_surowy.strip() else None
    powody = list(shield.get("powody") or []) if isinstance(shield.get("powody"), list) else []
    return {
        "pozycja": 0,
        "nazwa": nazwa,
        "mint": mint,
        "wynik": wynik,
        "wynik_stan": wynik_stan,
        "uzasadnienie": _uzasadnienie_scout(
            nazwa=nazwa,
            mint=mint,
            wynik_stan=wynik_stan,
            wynik=wynik,
            plynnosc=plynnosc,
            dynamika=dynamika,
            przeplywy=przeplywy,
            hype=hype,
            werdykt=werdykt,
            powody=powody,
            dopuszczony=dopuszczony,
            filtr=filtr,
            zrodlo=zrodlo,
            czas_utc=czas_utc,
        ),
        "plynnosc": plynnosc[1],
        "plynnosc_stan": plynnosc[0],
        "dynamika": dynamika[1],
        "dynamika_stan": dynamika[0],
        "przeplywy": przeplywy[1],
        "przeplywy_stan": przeplywy[0],
        "hype": hype[1],
        "hype_stan": hype[0],
        "shield": werdykt,
        "dopuszczony": dopuszczony,
        "kandydat": kandydat,
        "zrodlo": zrodlo,
        "czas_utc": czas_utc,
        "_kolejnosc": kolejnosc,
    }


def _werdykt_shield(moneta: dict) -> str:
    return str(_mapa(moneta.get("shield")).get("werdykt") or "")


def _priorytet_werdyktu_scout(werdykt: str) -> int:
    """BLOKADA pierwsza, potem werdykty bez dopuszczenia, na końcu handlowe."""
    if werdykt == "BLOKADA":
        return 0
    if werdykt not in WERDYKTY_DO_HANDLU:
        return 1
    return 2


_STAN_POROWNANIA = {"blad": 0, "brak": 1, "zero": 2, "liczba": 3}


def _pole_porownania(mapa: dict, klucz: str) -> tuple:
    """Rozróżnia brak, błąd, zero i liczbę. Błąd nie jest tym samym co brak."""
    stan, wartosc = _stan_wartosci(mapa.get(klucz))
    return (
        _STAN_POROWNANIA.get(stan, 9),
        stan,
        wartosc if wartosc is not None else 0.0,
    )


def _tekst_porownania(value) -> tuple:
    tekst = value.strip() if isinstance(value, str) and value.strip() else ""
    return (tekst == "", tekst)


def _klucz_rekordu_scout(item: tuple[int, dict]) -> tuple:
    """Wybór rekordu z zawartości. Indeks wejścia nie rozstrzyga remisu."""
    _indeks, moneta = item
    rynek = _mapa(moneta.get("rynek"))
    wymiary = _mapa(moneta.get("wymiary"))
    shield = _mapa(moneta.get("shield"))
    werdykt = _werdykt_shield(moneta)
    powody = shield.get("powody") if isinstance(shield.get("powody"), list) else []
    return (
        _priorytet_werdyktu_scout(werdykt),
        werdykt,
        str(moneta.get("nazwa") or ""),
        str(moneta.get("mint") or ""),
        _pole_porownania(wymiary, "plynnosc"),
        _pole_porownania(wymiary, "dynamika"),
        _pole_porownania(wymiary, "przeplywy"),
        _pole_porownania(wymiary, "hype"),
        _pole_porownania(rynek, "plynnosc_usd"),
        _pole_porownania(rynek, "zmiana_h1_pct"),
        _pole_porownania(rynek, "buys"),
        _pole_porownania(rynek, "sells"),
        _pole_porownania(rynek, "volume_h1"),
        _pole_porownania(rynek, "txns_h1"),
        _pole_porownania(moneta, "luka"),
        bool(moneta.get("bazowy")),
        _tekst_porownania(rynek.get("dex")),
        _tekst_porownania(moneta.get("czas_utc")),
        tuple(str(powod) for powod in powody),
    )


def _scal_duplikat_mintu(kopie: list[tuple[int, dict]]) -> dict:
    """Jedna pozycja na mint. BLOKADA pierwsza, potem werdykt i pola rankingu."""
    _indeks, wybrana = min(kopie, key=_klucz_rekordu_scout)
    return _wiersz_scout(wybrana, 0)


def scout_ranking(monety) -> list[dict]:
    """Ranking z ocen panelu. Bez HTTP, bez zleceń, bez dopisywania braków."""
    if not isinstance(monety, list):
        return []
    grupy: dict[str, list[tuple[int, dict]]] = {}
    wiersze = []
    for indeks, surowa in enumerate(monety):
        if not isinstance(surowa, dict):
            continue
        mint = str(surowa.get("mint") or "").strip()
        if not mint:
            wiersze.append(_wiersz_scout(surowa, indeks))
            continue
        grupy.setdefault(mint, []).append((indeks, surowa))
    for kopie in grupy.values():
        wiersze.append(_scal_duplikat_mintu(kopie))
    wiersze.sort(
        key=lambda wiersz: (
            wiersz.get("wynik") is None,
            -(wiersz["wynik"] if wiersz.get("wynik") is not None else 0.0),
            str(wiersz.get("mint") or ""),
            str(wiersz.get("nazwa") or ""),
            int(wiersz.get("_kolejnosc") or 0),
        )
    )
    ranking = []
    for pozycja, wiersz in enumerate(wiersze, start=1):
        wiersz = dict(wiersz)
        wiersz["pozycja"] = pozycja
        wiersz.pop("_kolejnosc", None)
        ranking.append(wiersz)
    return ranking


def _rynek_sol_z_dex(pary: list[dict], radar: dict) -> tuple[dict, float | None]:
    najlepsza = pary[0] if pary else {}
    rynek = {
        "plynnosc_usd": najlepsza.get("plynnosc_usd"),
        "zmiana_h1_pct": najlepsza.get("zmiana_h1_pct"),
        "buys": najlepsza.get("buys"),
        "sells": najlepsza.get("sells"),
        "volume_h1": najlepsza.get("volume_h1"),
        "txns_h1": najlepsza.get("txns_h1"),
        "para": najlepsza.get("para") or "SOL",
        "dex": najlepsza.get("dex") or "",
        "price_usd": radar.get("jupiter") or najlepsza.get("price_usd"),
    }
    return rynek, radar.get("luka")


def _pobierz_shield(mint: str, bazowy: bool, rynek: dict, otwieracz) -> tuple[dict, list[dict]]:
    mint_info = None
    holders: list[dict] = []
    lp = None
    risks = []
    try:
        mint_info = parsuj_mint_rpc(
            _rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}], otwieracz)
        )
    except Exception:
        mint_info = None
    if mint_info and not bazowy and mint_info["supply"] > 0:
        try:
            holders = parsuj_najwieksze(
                _rpc("getTokenLargestAccounts", [mint], otwieracz),
                mint_info["supply"],
            )
            adresy = [h["konto"] for h in holders if h.get("konto")]
            if adresy:
                uzupelnij_wlascicieli(
                    holders,
                    _rpc(
                        "getMultipleAccounts",
                        [adresy, {"encoding": "jsonParsed"}],
                        otwieracz,
                    ),
                )
        except Exception:
            pass
    try:
        raport = parsuj_rugcheck(otwieracz(_RUG + mint + "/report/summary", timeout=5))
        lp = raport["lp_locked_pct"]
        risks = raport["risks"]
    except Exception:
        pass
    info = {
        "bazowy": bazowy,
        "sprawdzono_emisje": mint_info is not None,
        "mint_authority": None if mint_info is None else mint_info["mint_authority"],
        "freeze_authority": None if mint_info is None else mint_info["freeze_authority"],
        "fee_bps": 0 if mint_info is None else mint_info["fee_bps"],
        "holders": holders,
        "lp_locked_pct": lp,
        "risks": risks,
        "buys": rynek.get("buys"),
        "sells": rynek.get("sells"),
    }
    return ocen_shield(info), holders


def ocen_uniwersum(radar: dict, otwieracz=None, base: Path | None = None) -> list[dict]:
    otwieracz = otwieracz or pobierz_json
    monety = []
    try:
        dex = parsuj_rynek_dex(otwieracz(_DEX + SOL_MINT, timeout=5), SOL_MINT)
    except Exception:
        dex = []
    rynek, luka = _rynek_sol_z_dex(dex, radar)
    shield, holders = _pobierz_shield(SOL_MINT, True, rynek, otwieracz)
    opis_sol = _opisz_przeplyw(SOL_MINT, rynek, holders)
    if not holders:
        opis_sol = opis_sol.replace(
            "Najwięksi posiadacze: brak odczytu kont.",
            "Najwięksi posiadacze SOL nie wchodzą do werdyktu: to aktywo bazowe.",
        )
    monety.append(
        zbuduj_monete(
            "SOL",
            SOL_MINT,
            rynek,
            shield,
            luka,
            True,
            opis_sol,
        )
    )
    for pozycja in monety_ze_skanera(base):
        mint = pozycja["mint"]
        pary = []
        if mint:
            try:
                pary = parsuj_rynek_dex(otwieracz(_DEX + mint, timeout=5), mint)
            except Exception:
                pary = []
        if pary:
            rynek = dict(pary[0])
            luka_pary = luka_pul(pary)
        else:
            rynek = {
                "plynnosc_usd": pozycja.get("plynnosc_usd"),
                "zmiana_h1_pct": None,
                "buys": None,
                "sells": None,
                "volume_h1": None,
                "txns_h1": None,
                "para": pozycja["nazwa"],
                "dex": "",
                "price_usd": pozycja.get("cena_usd"),
            }
            luka_pary = None
        if mint:
            shield, holders = _pobierz_shield(mint, False, rynek, otwieracz)
        else:
            shield = ocen_shield({
                "bazowy": False,
                "sprawdzono_emisje": False,
                "buys": rynek.get("buys"),
                "sells": rynek.get("sells"),
            })
            holders = []
        monety.append(
            zbuduj_monete(
                pozycja["nazwa"],
                mint,
                rynek,
                shield,
                luka_pary,
                False,
                _opisz_przeplyw(mint or pozycja["nazwa"], rynek, holders),
            )
        )
    return monety


def _tekst_radaru(radar: dict) -> str:
    if not radar.get("swieze") or radar.get("luka") is None:
        powod = radar.get("powod_wstrzymania") or "Czekam na komplet cen Jupiter, Binance, OKX i Kraken."
        return f"Sygnał wstrzymany. {powod}"
    return (
        f"Luka Jupiter wobec mediany giełd {_fmt_pct(radar.get('luka'))}. "
        f"Wynik luk { _fmt_pkt(radar.get('wynik_luki')) }. kwotowania świeże."
    )


def _przelicz_werdykt(radar: dict) -> str:
    if not radar:
        return "Conductor czeka na pierwsze porównanie cen."
    if not radar.get("swieze") or radar.get("luka") is None:
        powod = radar.get("powod_wstrzymania") or "brak świeżych cen Jupiter, Binance, OKX i Kraken"
        return f"Conductor wstrzymuje sygnał SOL. Powód: {powod}."
    luka = radar["luka"]
    if abs(luka) < PROG_LUKI:
        return (
            f"Conductor: obserwacja. Luka {_fmt_pct(luka)} jest węższa niż próg 0,40%. "
            "Brak transakcji. Wypłata środków jest zablokowana."
        )
    kierunek = "kupna na Jupiterze" if luka < 0 else "sprzedaży na Jupiterze"
    return (
        f"Conductor: luka {_fmt_pct(luka)} przekracza próg. Kierunek {kierunek} "
        "przechodzi przez Shield, Tripwire i ExecutionTrader. Wypłata środków jest zablokowana."
    )


def _start_due(otwieracz) -> None:
    if _pool is None:
        return
    now = time.monotonic()
    due = []
    with _lock:
        for nazwa in zrodla_do_pobrania(now, _nastepne, _inflight):
            url = next(item[1] for item in SPECYFIKACJE if item[0] == nazwa)
            parser = next(item[2] for item in SPECYFIKACJE if item[0] == nazwa)
            _inflight.add(nazwa)
            _nastepne[nazwa] = now + interwal_pobrania(nazwa)
            _liczniki["pobrania"] += 1
            if nazwa == "Jupiter":
                _liczniki["jupiter_zapytania"] += 1
            due.append((nazwa, url, parser))
    for nazwa, url, parser in due:
        future = _pool.submit(_pobierz_zrodlo, nazwa, url, parser, otwieracz, timeout_pobrania(nazwa))
        future.add_done_callback(lambda item, name=nazwa: _po_pobraniu(name, item))


def _zapamietaj_reset_jupiter(nazwa: str, wynik: dict) -> None:
    global _jupiter_reset_do
    if nazwa != "Jupiter":
        return
    okno = _okno_resetu(nazwa, wynik)
    _jupiter_reset_do = None if okno is None else time.monotonic() + okno


def _uzupelnij_powod_jupiter(wynik: dict, blad: str) -> None:
    """Wołane pod _lock. Nie zmienia terminu, tylko nazywa powód już wyliczonego czekania."""
    global _jupiter_slad
    if "odłożone żądanie" in blad:
        powod = blad
    elif blad.startswith("HTTP 429"):
        powod = plan_czekania("Jupiter", wynik, int(_serie_429.get("Jupiter") or 0))[1]
    else:
        powod = plan_czekania("Jupiter", wynik, 0)[1]
    _jupiter_slad = {**_jupiter_slad, "powod_czekania": powod}


def _po_pobraniu(nazwa: str, future) -> None:
    try:
        wynik = future.result()
    except Exception as error:
        wynik = {
            "zrodlo": nazwa,
            "cena": None,
            "blad": _blad_pobrania(error),
            "nieudane": True,
            "host": "",
            "pobrano": None,
            "retry_after": None,
        }
    with _lock:
        _inflight.discard(nazwa)
        blad = str(wynik.get("blad") or "")
        if wynik.get("cena") is not None and not blad:
            _serie_429[nazwa] = 0
            _ostatnie_udane[nazwa] = wynik.get("czas_utc") or datetime.now(timezone.utc).isoformat(timespec="seconds")
            przesuniecie = czekanie_po_odpowiedzi(nazwa, wynik, 0)
            if przesuniecie > interwal_pobrania(nazwa):
                _nastepne[nazwa] = time.monotonic() + przesuniecie
        elif blad.startswith("HTTP 429"):
            proba = _serie_429.get(nazwa, 0) + 1
            _serie_429[nazwa] = proba
            if nazwa == "Jupiter":
                _liczniki["jupiter_429"] += 1
            _nastepne[nazwa] = time.monotonic() + czekanie_po_odpowiedzi(nazwa, wynik, proba)
        if nazwa == "Jupiter":
            _uzupelnij_powod_jupiter(wynik, blad)
        _zapamietaj_reset_jupiter(nazwa, wynik)
        _cache[nazwa] = scal_kwotowanie(_cache.get(nazwa), wynik)


def _cykl_cen() -> dict | None:
    decyzja = None
    with _lock:
        t0 = time.monotonic()
        _liczniki["porownania"] += 1
        radar = validator(_cache, teraz=t0)
        dopisz_pomiar_swiezosci(
            _pomiar,
            radar,
            t0,
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        _state["radar"] = radar
        _state["cykl"] += 1
        _state["werdykt"] = _przelicz_werdykt(radar)
        _ustaw_agenta("Radar", "AKTYWNY" if radar.get("jupiter") else "CZEKA", _tekst_radaru(radar))
        stan_v, tekst_v = _tekst_validatora(radar)
        _ustaw_agenta("Validator", stan_v, tekst_v)
        shield = None
        for moneta in _state["monety"]:
            if moneta.get("bazowy"):
                shield = moneta.get("shield")
                break
        sol = next((moneta for moneta in _state["monety"] if moneta.get("bazowy")), None)
        luka_radar = _liczba(radar.get("luka"))
        dane_gotowe = (
            (radar.get("validator") or {}).get("kontrola") == "PRZECHODZI"
            and luka_radar is not None
        )
        if dane_gotowe and abs(luka_radar) >= PROG_LUKI:
            if shield is None:
                _ustaw_agenta("Trigger", "CZEKA", "Luka przekracza próg. Czekam na werdykt Shield dla SOL.")
                _ustaw_risk(
                    "CZUWA",
                    "Czekam na werdykt Shield dla SOL. Udział do 35% kapitału, poślizg do 1,5%, stop-loss −5%. Wypłata zablokowana.",
                    "CZEKA",
                )
                _ustaw_sniper(
                    "CZEKA",
                    "Luka przekracza próg 0,40%. Czekam na werdykt Shield dla SOL.",
                )
            else:
                decyzja = decyzja_luki(radar, shield, kapital_usd(), teraz=t0, moneta=sol)
                if decyzja is None:
                    _ustaw_agenta("Trigger", "AKTYWNY", "Luka nadal poza progiem. Obowiązuje przerwa 2 minuty od poprzedniej decyzji SOL.")
                    _odswiez_risk_bez_nowej_decyzji(shield)
                    risk = _state.get("risk") or {}
                    if risk.get("kontrola") == "BLOKADA":
                        _ustaw_sniper(
                            "BLOKADA",
                            risk.get("powod") or "Shield albo Risk Engine zatrzymuje transakcję.",
                        )
                    else:
                        _ustaw_sniper(
                            "CZEKA",
                            "Obowiązuje przerwa 2 minuty od poprzedniej decyzji SOL. "
                            "Stara zgoda nie zostaje na karcie.",
                        )
                else:
                    info = decyzja.pop("_risk", None) or {}
                    if decyzja["status"] == "ZATWIERDZONA_NIEWYSLANA":
                        _ustaw_agenta("Trigger", "AKTYWNY", "Próg luki SOL przekroczony. Tripwire przepuścił decyzję do dziennika.")
                        _ustaw_agenta("Tripwire", "AKTYWNY", "Limity 35% / 1,5% / −5% spełnione. Wypłata zablokowana.")
                        _ustaw_risk(
                            "PRZEPUSZCZA",
                            info.get("powod") or "Limity spełnione: udział do 35% kapitału, poślizg do 1,5%, stop-loss −5%.",
                            "AKTYWNY",
                        )
                        _ustaw_sniper(
                            "SYGNAŁ",
                            "Obecna strategia wygenerowała decyzję "
                            + str(decyzja.get("akcja") or "")
                            + " SOL. SYGNAŁ nie oznacza wykonanego zlecenia.",
                            decyzja=_widok_decyzji_sniper(decyzja),
                            zapis={
                                "stan": "CZEKA",
                                "powod": "Decyzja czeka na zapis w dzienniku.",
                            },
                            wykonanie={
                                "stan": "CZEKA",
                                "powod": "Zapis i ExecutionTrader dopiero po decyzji. SYGNAŁ nie oznacza zlecenia.",
                                "wykonano": False,
                                "wyslano_on_chain": WYSLANO_ON_CHAIN,
                            },
                        )
                    else:
                        _ustaw_agenta("Trigger", "BLOKADA", "Luka jest, ale Shield albo Tripwire zatrzymuje transakcję.")
                        _ustaw_agenta("Tripwire", "BLOKADA", decyzja["uzasadnienie"][-180:])
                        _ustaw_risk(
                            "BLOKADA",
                            info.get("powod") or "Shield albo Tripwire zatrzymuje transakcję.",
                            "BLOKADA",
                        )
                        _ustaw_sniper(
                            "BLOKADA",
                            info.get("powod") or "Shield albo Risk Engine zatrzymuje transakcję.",
                            decyzja=_widok_decyzji_sniper(decyzja),
                            zapis={
                                "stan": "CZEKA",
                                "powod": "Odrzucona decyzja czeka na zapis w dzienniku.",
                            },
                        )
        else:
            if radar.get("swieze"):
                tekst_triggera = "Brak wejścia. Próg luki SOL to 0,40% przy świeżych cenach Jupiter, Binance, OKX i Kraken."
                _ustaw_risk(
                    "CZUWA",
                    "Brak decyzji. Próg luki SOL to 0,40%. Shield i Tripwire: udział do 35% kapitału, poślizg do 1,5%, stop-loss −5%. Wypłata zablokowana.",
                    "AKTYWNY",
                )
                if luka_radar is None:
                    powod_sniper = "Brak okazji. Luka SOL nie jest liczbą."
                else:
                    powod_sniper = (
                        "Brak okazji. Luka "
                        + _fmt_pct(luka_radar)
                        + " jest węższa niż próg 0,40%."
                    )
                _ustaw_sniper("CZEKA", powod_sniper)
            else:
                tekst_triggera = "Sygnał wstrzymany. " + (
                    radar.get("powod_wstrzymania") or "ceny błędne albo nieświeże"
                )
                powod_danych = (
                    (radar.get("validator") or {}).get("powod")
                    or radar.get("powod_wstrzymania")
                    or "ceny błędne albo nieświeże"
                )
                _ustaw_risk(
                    "BLOKADA",
                    "Decyzja SOL stoi, bo Validator blokuje dane. " + powod_danych,
                    "BLOKADA",
                )
                _ustaw_sniper("BLOKADA", powod_danych)
            _ustaw_agenta(
                "Trigger",
                "AKTYWNY",
                tekst_triggera,
            )
            _ustaw_agenta(
                "Tripwire",
                "AKTYWNY",
                "Czuwa. Maksimum 35% kapitału, poślizg 1,5%, stop-loss −5%. Wypłata zablokowana.",
            )
        _ustaw_agenta("Conductor", "AKTYWNY", _state["werdykt"])
        _state["cykl_ms"] = round((time.monotonic() - t0) * 1000, 1)
    return decyzja


def _cykl_oceny() -> None:
    with _lock:
        radar = dict(_state.get("radar") or {})
    monety = ocen_uniwersum(radar)
    decyzje = []
    kapital = kapital_usd()
    for moneta in monety:
        if moneta.get("bazowy"):
            continue
        decyzja = decyzja_monety(moneta, kapital)
        if decyzja is not None:
            decyzje.append(decyzja)
    with _lock:
        _state["monety"] = monety
        _state["ostatnia_ocena"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _state["blad_oceny"] = ""
        sol = monety[0] if monety else None
        if sol:
            shield = sol["shield"]
            _ustaw_agenta(
                "Shield",
                "AKTYWNY" if shield["werdykt"] != "BLOKADA" else "BLOKADA",
                "SOL: emisja "
                + shield["emisja"]
                + ", honeypot "
                + ("tak" if shield["honeypot"] else "nie")
                + ", werdykt "
                + shield["werdykt"]
                + ".",
            )
            _ustaw_agenta(
                "Orca",
                "AKTYWNY",
                "Płynność SOL "
                + _fmt_usd((sol.get("rynek") or {}).get("plynnosc_usd"))
                + f", wynik {_fmt_pkt((sol.get('wymiary') or {}).get('plynnosc'))}.",
            )
            wymiary = sol.get("wymiary") or {}
            _ustaw_agenta(
                "Pulse",
                "AKTYWNY",
                "Dynamika "
                + _fmt_pkt(wymiary.get("dynamika"))
                + ", przepływy "
                + _fmt_pkt(wymiary.get("przeplywy"))
                + ", hype "
                + _fmt_pkt(wymiary.get("hype"))
                + ".",
            )
        _ustaw_agenta(
            "Harvest",
            "AKTYWNY",
            f"Dziennik ma {len(_dziennik)} ostatnich wpisów. Każda decyzja ma uzasadnienie.",
        )
    for decyzja in decyzje:
        try:
            zapisz_decyzje(decyzja)
        except OSError as error:
            with _lock:
                _ustaw_agenta("Harvest", "BLAD", f"Zapis dziennika nie powiódł się: {error}")


def _petla_pobrania(otwieracz) -> None:
    while not _stop.is_set():
        try:
            _start_due(otwieracz)
        except Exception as error:
            with _lock:
                _ustaw_agenta("Radar", "BLAD", _blad_pobrania(error))
        if _stop.wait(0.05):
            return


def _obsluz_decyzje_sol(decyzja: dict | None) -> dict | None:
    """Zapis i ExecutionTrader na istniejącej ścieżce. Bez drugiej pętli."""
    if decyzja is None:
        return None
    try:
        zapisana = zapisz_decyzje(decyzja)
        with _lock:
            if zapisana.get("_zapis_pominiety"):
                _uzupelnij_sniper_zapis(zapisana)
            else:
                _ustaw_agenta("Harvest", "AKTYWNY", "Zapisano uzasadnienie decyzji SOL.")
                _uzupelnij_sniper_zapis(zapisana)
            if zapisana.get("_zapis_sprzeczny"):
                wynik = {
                    "wykonano": False,
                    "akcja": str(zapisana.get("akcja") or ""),
                    "powod": str(
                        zapisana.get("_powod_sprzecznosci")
                        or "Sprzeczna treść pod identyfikatorem decyzji. Odrzucono przed wykonaniem."
                    ),
                    "id_decyzji": id_decyzji(zapisana),
                    "ilosc_sol": None,
                    "cena_fill": None,
                    "wyslano_on_chain": WYSLANO_ON_CHAIN,
                    "kontrola": "BLOKADA",
                }
                _uzupelnij_sniper_wykonanie(zapisana, wynik)
                return wynik
    except OSError as error:
        with _lock:
            _ustaw_agenta("Harvest", "BLAD", f"Zapis dziennika nie powiódł się: {error}")
            _uzupelnij_sniper_zapis_blad(str(error))
        return None
    if not wykonanie_dozwolone():
        wynik = {
            "wykonano": False,
            "akcja": str(zapisana.get("akcja") or ""),
            "powod": (
                "Tryb tylko do odczytu. Symulacja portfela jest wyłączona. "
                "PANEL_TRADING_EXECUTION zostaje puste."
            ),
            "id_decyzji": id_decyzji(zapisana),
            "ilosc_sol": None,
            "cena_fill": None,
            "wyslano_on_chain": WYSLANO_ON_CHAIN,
            "kontrola": "ODCZYT",
        }
        with _lock:
            _ustaw_execution("ODCZYT", wynik["powod"], "CZEKA", wykonano=False)
            _uzupelnij_sniper_wykonanie(zapisana, wynik)
        return wynik
    wynik = execution_trader(zapisana)
    with _lock:
        _uzupelnij_sniper_wykonanie(zapisana, wynik)
    return wynik


def _sprawdz_rozjazd() -> None:
    """Alert rozjazdu po porównaniu. Awaria Telegrama nie wchodzi w te 400 ms."""
    try:
        import rozjazd
        rozjazd.po_porownaniu()
    except Exception:
        return


def _petla_cen() -> None:
    while not _stop.is_set():
        t0 = time.monotonic()
        try:
            decyzja = _cykl_cen()
        except Exception as error:
            decyzja = None
            with _lock:
                _ustaw_agenta("Radar", "BLAD", _blad_pobrania(error))
        # Jedyna ścieżka fillu: zapisz_decyzje, potem execution_trader. Bez równoległego zlecenia.
        _obsluz_decyzje_sol(decyzja)
        _sprawdz_rozjazd()
        zostalo = INTERWAL_S - (time.monotonic() - t0)
        if zostalo > 0 and _stop.wait(zostalo):
            return


def _petla_oceny() -> None:
    while not _stop.is_set():
        t0 = time.monotonic()
        try:
            _cykl_oceny()
        except Exception as error:
            with _lock:
                _state["blad_oceny"] = _blad_pobrania(error)
                _ustaw_agenta("Shield", "BLAD", _state["blad_oceny"])
        oczekiwanie = OCENA_CO_S - (time.monotonic() - t0)
        if oczekiwanie > 0 and _stop.wait(oczekiwanie):
            return


def start(otwieracz=None, oceny: bool = True) -> None:
    global _started, _pool
    with _start_lock:
        if _started:
            return
        _stop.clear()
        _pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ceny")
        _started = True
        _laduj_dziennik()
        _laduj_portfel()
        ceny = threading.Thread(
            target=_petla_cen,
            name="stanowisko-ceny",
            daemon=True,
        )
        http = threading.Thread(
            target=_petla_pobrania,
            args=(otwieracz or pobierz_z_naglowkami,),
            name="stanowisko-http",
            daemon=True,
        )
        ceny.start()
        http.start()
        _threads.append(ceny)
        _threads.append(http)
        coingecko = threading.Thread(
            target=_petla_coingecko,
            name="stanowisko-coingecko",
            daemon=True,
        )
        coingecko.start()
        _threads.append(coingecko)
        swiece = threading.Thread(
            target=_petla_swiec,
            args=(otwieracz,),
            name="stanowisko-swiece",
            daemon=True,
        )
        swiece.start()
        _threads.append(swiece)
        onchain = threading.Thread(
            target=_petla_onchain,
            args=(otwieracz,),
            name="stanowisko-onchain",
            daemon=True,
        )
        onchain.start()
        _threads.append(onchain)
        if oceny and otwieracz is None:
            ocena = threading.Thread(
                target=_petla_oceny,
                name="stanowisko-ocena",
                daemon=True,
            )
            ocena.start()
            _threads.append(ocena)


def stop() -> None:
    global _pool, _started
    _stop.set()
    for watek in list(_threads):
        watek.join(timeout=2)
    _threads.clear()
    pool = _pool
    _pool = None
    with _lock:
        _inflight.clear()
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
    _zamknij_utrzymane()
    with _start_lock:
        _started = False


def budzet_jupiter(teraz_mono: float | None = None) -> dict:
    teraz_mono = time.monotonic() if teraz_mono is None else teraz_mono
    nastepne = _nastepne.get("Jupiter")
    za = None if nastepne is None else round(max(0.0, nastepne - teraz_mono), 1)
    ponowienie_utc = None
    if za is not None:
        ponowienie_utc = (datetime.now(timezone.utc) + timedelta(seconds=za)).isoformat(timespec="seconds")
    reset_zostalo = None
    if _jupiter_reset_do is not None:
        zostalo = _jupiter_reset_do - teraz_mono
        if zostalo > 0:
            reset_zostalo = round(zostalo, 1)
    cache = _cache.get("Jupiter") or {}
    blad = str(cache.get("blad") or "") if cache.get("nieudane") else ""
    slad = _jupiter_slad
    powod = str(slad.get("powod_czekania") or "")
    moment = nastepne
    if _ostatnie_zadanie_jupiter is not None:
        brama = _ostatnie_zadanie_jupiter + INTERWAL_JUPITER_S
        if moment is None or brama > moment + 0.001:
            moment = brama
            if not powod or powod.startswith("harmonogram"):
                powod = "harmonogram 2 s od ostatniego wysłania"
    nastepne_za = None if moment is None else round(max(0.0, moment - teraz_mono), 1)
    nastepne_utc = None
    if nastepne_za is not None:
        nastepne_utc = (
            datetime.now(timezone.utc) + timedelta(seconds=nastepne_za)
        ).isoformat(timespec="seconds")
    if not powod and nastepne_za is not None:
        powod = "harmonogram 2 s"
    return {
        "endpoint": "https://lite-api.jup.ag/price/v3",
        "budzet_na_s": 0.5,
        "okno": "5 zapytań na około 10 s",
        "zapas_s": ZAPAS_OKNA_S,
        "interwal_s": INTERWAL_JUPITER_S,
        "zapytania": _liczniki.get("jupiter_zapytania", 0),
        "odpowiedzi_429": _liczniki.get("jupiter_429", 0),
        "ponowienie_za_s": za,
        "ponowienie_utc": ponowienie_utc,
        "nastepne_zadanie_za_s": nastepne_za,
        "nastepne_zadanie_utc": nastepne_utc,
        "powod_czekania": powod,
        "wyslano_utc": slad.get("wyslano_utc"),
        "odstep_s": slad.get("odstep_s"),
        "polaczenie": slad.get("polaczenie") or "",
        "status": slad.get("status"),
        "naglowki_limitu": dict(slad.get("naglowki_limitu") or {}),
        "oczekiwanie_reset_s": reset_zostalo,
        "blad_pobrania": blad,
        "ostatnie_udane_utc": _ostatnie_udane.get("Jupiter"),
    }


def snapshot() -> dict:
    _laduj_dziennik()
    _laduj_portfel()
    with _lock:
        radar = _state.get("radar") or {}
        monety = [dict(item) for item in (_state.get("monety") or [])]
        dziennik = list(_dziennik[-20:])
        if monety and monety[0].get("bazowy") and radar.get("luka") is not None:
            wymiary = dict(monety[0].get("wymiary") or {})
            wymiary["luki"] = round(radar.get("wynik_luki") or 0, 1)
            monety[0]["wymiary"] = wymiary
            monety[0]["luka"] = radar.get("luka")
        cykl = _state.get("cykl") or 0
        cykl_ms = _state.get("cykl_ms")
        werdykt = _state.get("werdykt") or ""
        porownania = _liczniki["porownania"]
        pobrania = _liczniki["pobrania"]
        radar = dict(radar)
        radar["jupiter_budzet"] = budzet_jupiter()
        ostatnia_ocena = _state.get("ostatnia_ocena")
        blad_oceny = _state.get("blad_oceny") or ""
        pomiar = widok_pomiaru_swiezosci(_pomiar, time.monotonic())
        diagnostyka = widok_diagnostyki()
        risk = dict(_state.get("risk") or {
            "kontrola": "CZUWA",
            "powod": (
                "Shield i Tripwire czekają. Udział do 35% kapitału, poślizg do 1,5%, "
                "stop-loss −5%. Wypłata zablokowana."
            ),
            "udzial_max": MAX_UDZIAL,
            "poslizg_max": MAX_POSLIZG,
            "stop_loss": STOP_LOSS,
            "wyplaty": "ZAKAZANE",
            "wyslano_on_chain": WYSLANO_ON_CHAIN,
        })
        if wykonanie_dozwolone():
            domyslna_kontrola = "CZEKA"
            domyslny_powod = (
                "Czeka na zatwierdzoną decyzję KUP albo SPRZEDAJ SOL. "
                "Bez nowych zapytań HTTP. Wypłata zablokowana."
            )
        else:
            domyslna_kontrola = "ODCZYT"
            domyslny_powod = (
                "Tryb tylko do odczytu. Panel nie składa zleceń, nie łączy portfela "
                "i nie wysyła transakcji."
            )
        execution = dict(_state.get("execution") or {
            "kontrola": domyslna_kontrola,
            "powod": domyslny_powod,
            "wykonano": False,
            "wyslano_on_chain": WYSLANO_ON_CHAIN,
            "wyplaty": "ZAKAZANE",
        })
        radar_portfela = dict(radar)
    portfel = widok_portfela(radar_portfela)
    quant = widok_quant_candle()
    stan_q, tekst_q = stan_agenta(quant)
    badacz = widok_strategy_researcher()
    stan_b, tekst_b = strategy_researcher.stan_agenta(badacz)
    badanie_rsi = widok_rsi_ema()
    stan_r, tekst_r = rsi_ema.stan_agenta(badanie_rsi)
    onchain = widok_onchain_solana()
    stan_o, tekst_o = onchain_solana.stan_agenta(onchain)
    ranking_scout = scout_ranking(monety)
    with _lock:
        _ustaw_portfel_agenta(portfel)
        _ustaw_scout(ranking_scout)
        _ustaw_agenta("Quant Candle", stan_q, tekst_q)
        _ustaw_agenta("Strategy Researcher", stan_b, tekst_b)
        _ustaw_agenta("RSI + EMA200", stan_r, tekst_r)
        _ustaw_agenta("On-chain Solana", stan_o, tekst_o)
        if not _state.get("sniper"):
            _ustaw_sniper(
                "CZEKA",
                "Sniper czeka na okazję SOL według obecnej strategii. "
                "Bez nowej strategii i bez automatycznego wyjścia.",
            )
        else:
            _state["sniper"]["swiece"] = _kontekst_swiec_sniper(quant)
            _ustaw_agenta(
                "Sniper",
                _state["sniper"].get("stan") or "CZEKA",
                "Sniper: "
                + (_state["sniper"].get("stan") or "CZEKA")
                + ". "
                + (_state["sniper"].get("powod") or ""),
            )
        sniper = dict(_state.get("sniper") or {})
        agenci = [_state["agenci"][nazwa] for nazwa in AGENCI]
    kapital = kapital_usd()
    return {
        "interwal_ms": int(INTERWAL_S * 1000),
        "pobranie_co_ms": int(INTERWAL_POBRANIA_S * 1000),
        "kraken_deadline_s": timeout_kraken(),
        "jupiter_co_ms": int(INTERWAL_JUPITER_S * 1000),
        "coingecko_co_ms": int(interwal_coingecko() * 1000),
        "swiece_co_ms": int(INTERWAL_POBRANIA_SWIEC_S * 1000),
        "onchain_co_ms": int(INTERWAL_POBRANIA_ONCHAIN_S * 1000),
        "porownania": porownania,
        "pobrania": pobrania,
        "kapital_usd": kapital,
        "limity": {
            "udzial_max": MAX_UDZIAL,
            "poslizg_max": MAX_POSLIZG,
            "stop_loss": STOP_LOSS,
            "prog_luki": PROG_LUKI,
            "wyplaty": "ZAKAZANE",
            "wyslano_on_chain": WYSLANO_ON_CHAIN,
        },
        "cykl": cykl,
        "cykl_ms": cykl_ms,
        "werdykt": werdykt,
        "radar": radar,
        "agenci": agenci,
        "monety": monety,
        "dziennik": dziennik,
        "ostatnia_ocena": ostatnia_ocena,
        "blad_oceny": blad_oceny,
        "pomiar_swiezosci": pomiar,
        "diagnostyka_pobrania": diagnostyka,
        "risk": risk,
        "execution": execution,
        "portfel": portfel,
        "scout": ranking_scout,
        "quant_candle": quant,
        "strategy_researcher": badacz,
        "rsi_ema": badanie_rsi,
        "onchain_solana": onchain,
        "sniper": sniper,
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


if __name__ == "__main__":
    print(json.dumps(ocen_radar(pobierz_ceny_raz()), ensure_ascii=False, indent=2))
