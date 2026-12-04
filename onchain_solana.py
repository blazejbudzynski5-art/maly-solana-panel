"""Odczyt sieci Solana: potwierdzony slot i czas jego bloku.

Źródła JSON-RPC (dokumentacja Solana):
- getSlot: https://solana.com/docs/rpc/http/getslot
- getBlockTime: https://solana.com/docs/rpc/http/getblocktime

Publiczny odczyt mainnet-beta. Bez portfela, podpisu, transakcji i klucza API.
Najwyżej dwa żądania RPC na cykl: getSlot(commitment=confirmed), potem
getBlockTime(slot). Brak czasu bloku zostaje brakiem — nie zastępuje go
czas pobrania. Wiek danych liczy się od czasu pobrania.

Kontekst pul SOL pochodzi wyłącznie z już dostępnej pamięci podręcznej.
Ten moduł nie pobiera CoinGecko, skanera ani zakładki pul.

Natywne SOL, mint WSOL i adres puli są osobnymi bytami. Właściwości mintu
WSOL nie opisują emisji natywnego SOL. Agent nie ogłasza kontroli holderów,
honeypotu ani uprawnień, których te dane nie potwierdzają.

Dane są kontekstem analitycznym. DRY_RUN. WYSLANO_ON_CHAIN=nie.
Nie składa zleceń i nie blokuje handlu.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

RPC_URL = "https://api.mainnet-beta.solana.com"
RPC_CLUSTER = "mainnet-beta"
RPC_DOCS_GET_SLOT = "https://solana.com/docs/rpc/http/getslot"
RPC_DOCS_GET_BLOCK_TIME = "https://solana.com/docs/rpc/http/getblocktime"
METODA_SLOT = "getSlot"
METODA_CZAS_BLOKU = "getBlockTime"
COMMITMENT = "confirmed"
COMMITMENT_UWAGA = (
    "Oficjalna dokumentacja Solana RPC: commitment confirmed zwraca ten sam "
    "slot co finalized i jest utrzymywane dla zgodności, z planem usunięcia."
)
ZRODLO = "Solana RPC publiczny odczyt"
ZRODLO_OPIS = (
    "JSON-RPC 2.0 POST do publicznego endpointu mainnet-beta. "
    "getSlot z commitment confirmed, potem getBlockTime dla tego slotu. "
    "Bez portfela, podpisu i klucza API. "
    + COMMITMENT_UWAGA
)
WSOL_MINT = "So11111111111111111111111111111111111111112"
# Takt poza porównaniem cen 400 ms. Dwa żądania RPC, bez ponowień.
INTERWAL_S = 60.0
TIMEOUT_CYKLU_S = 2.2
MAX_ZADAN_RPC = 2
# Dwa interwały 60 s. Wiek od czasu pobrania, nie od czasu bloku.
PROG_NIEAKTUALNE_S = 120.0
REGULA_AKTUALNOSCI = (
    "Dane sieci są nieaktualne, gdy od czasu pobrania minęło więcej niż 120 s "
    "(dwa interwały 60 s). Wiek liczy się wyłącznie od czasu pobrania. "
    "Brak czasu bloku nie jest zastępowany czasem pobrania i nie służy "
    "do liczenia wieku."
)
ATRYBUCJA_PUL = "Data by Coingecko API"

STATUS_OK = "ok"
STATUS_BRAK = "brak_danych"
STATUS_BLAD = "blad_rpc"
STATUS_NIEAKTUALNE = "nieaktualne"

RODZAJ_NATYWNY = "natywny_sol"
RODZAJ_WSOL = "mint_wsol"
RODZAJ_PULA = "adres_puli"

OGRANICZENIA = (
    "Tylko odczyt publicznego JSON-RPC. Bez portfela, podpisu i wysyłki.",
    "Najwyżej dwa żądania RPC na cykl: getSlot i getBlockTime.",
    "Cykl ma limit czasu 2,2 s i nie ponawia żądań.",
    "Odczyt sieci idzie osobno od porównania cen i od świec Krakena.",
    REGULA_AKTUALNOSCI,
    COMMITMENT_UWAGA,
    "Mint WSOL So11111111111111111111111111111111111111112 nie jest emisją natywnego SOL.",
    "Adres puli nie jest mintem WSOL ani natywnym SOL.",
    "Kontekst pul pochodzi z pamięci podręcznej. Ten agent nie pobiera pul, CoinGecko ani skanera.",
    "Brak danych o holderach, honeypocie i uprawnieniach nie jest ogłaszany jako werdykt.",
    "To kontekst analityczny. Nie jest zgodą na handel i nie blokuje decyzji.",
    "DRY_RUN. WYSLANO_ON_CHAIN=nie. Wypłaty zablokowane.",
)


def _liczba(value) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        liczba = float(str(value).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(liczba):
        return None
    return liczba


def _utc(znacznik: int | None) -> str | None:
    if znacznik is None:
        return None
    return datetime.fromtimestamp(znacznik, timezone.utc).isoformat(timespec="seconds")


def _teraz_unix(teraz) -> int:
    if teraz is None:
        return int(datetime.now(timezone.utc).timestamp())
    if isinstance(teraz, datetime):
        if teraz.tzinfo is None:
            teraz = teraz.replace(tzinfo=timezone.utc)
        return int(teraz.timestamp())
    znacznik = _liczba(teraz)
    if znacznik is None or znacznik <= 0:
        return int(datetime.now(timezone.utc).timestamp())
    return int(znacznik)


def adres_rpc_diagnostyka(url: str) -> str:
    """Host źródła bez userinfo, zapytania i fragmentu — klucze nie wychodzą."""
    if not url:
        return ""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if not host:
        return "[redacted-host]"
    scheme = parsed.scheme or "https"
    return scheme + "://" + host


def ukryj_sekret(tekst: str, sekret: str = "") -> str:
    """Usuwa klucze i userinfo z komunikatów. Adres źródła zostaje hostem."""
    if not tekst:
        return ""
    czysty = str(tekst)
    if sekret:
        czysty = czysty.replace(sekret, "[redacted]")
    def _tylko_host(match):
        return adres_rpc_diagnostyka(match.group(0)) or "[redacted-host]"
    czysty = re.sub(r"https?://[^\s'\"<>]+", _tylko_host, czysty)
    return czysty


def zadanie_rpc(metoda: str, params: list, identyfikator: int = 1) -> bytes:
    return json.dumps({
        "jsonrpc": "2.0",
        "id": identyfikator,
        "method": metoda,
        "params": params,
    }).encode("utf-8")


def zadanie_get_slot() -> bytes:
    return zadanie_rpc(METODA_SLOT, [{"commitment": COMMITMENT}], 1)


def zadanie_get_block_time(slot: int) -> bytes:
    return zadanie_rpc(METODA_CZAS_BLOKU, [int(slot)], 2)


def blad_jsonrpc(payload) -> str | None:
    """Konkretny powód błędu JSON-RPC albo braku result. None gdy result jest."""
    if payload is None:
        return "brak odpowiedzi RPC"
    if not isinstance(payload, dict):
        return "odpowiedź RPC nie jest obiektem JSON"
    error = payload.get("error")
    if error not in (None, "", {}, []):
        if isinstance(error, dict):
            kod = error.get("code")
            wiadomosc = error.get("message") or "błąd JSON-RPC"
            if kod is None:
                return "błąd JSON-RPC: " + ukryj_sekret(str(wiadomosc))
            return "błąd JSON-RPC (" + str(kod) + "): " + ukryj_sekret(str(wiadomosc))
        return "błąd JSON-RPC: " + ukryj_sekret(str(error))
    if "result" not in payload:
        return "odpowiedź RPC nie ma pola result"
    return None


def parsuj_slot(payload) -> tuple[int | None, str]:
    """Slot u64. Niepoprawna wartość to błąd, bez getBlockTime."""
    powod = blad_jsonrpc(payload)
    if powod:
        return None, powod
    wynik = payload.get("result")
    if isinstance(wynik, bool) or wynik is None:
        return None, "niepoprawny slot: brak nieujemnej liczby całkowitej"
    if isinstance(wynik, int):
        if wynik < 0:
            return None, "niepoprawny slot: wartość ujemna"
        return wynik, ""
    if isinstance(wynik, float):
        if not math.isfinite(wynik) or wynik < 0 or not wynik.is_integer():
            return None, "niepoprawny slot: wartość nie jest nieujemną liczbą całkowitą"
        return int(wynik), ""
    if isinstance(wynik, str) and wynik.strip().isdigit():
        return int(wynik.strip()), ""
    return None, "niepoprawny slot: wartość nie jest nieujemną liczbą całkowitą"


def czy_blad_czasu_bloku(payload) -> bool:
    """Błąd getBlockTime. Poprawne result:null to nie błąd RPC."""
    if payload is None:
        return True
    if blad_jsonrpc(payload):
        return True
    if not isinstance(payload, dict):
        return True
    if payload.get("result") is None:
        return False
    czas, _powod = parsuj_czas_bloku(payload)
    return czas is None


def parsuj_czas_bloku(payload) -> tuple[int | None, str]:
    """Unix timestamp albo jawny brak. Null z RPC to brak, nie błąd zastępowany pobraniem."""
    powod = blad_jsonrpc(payload)
    if powod:
        return None, powod
    wynik = payload.get("result")
    if wynik is None:
        return None, "RPC zwrócił null: blok jest dostępny, ale nie ma zapisanego czasu"
    if isinstance(wynik, bool):
        return None, "niepoprawny czas bloku: wartość nie jest znacznikiem Unix"
    if isinstance(wynik, int):
        if wynik <= 0:
            return None, "niepoprawny czas bloku: znacznik Unix musi być dodatni"
        return wynik, ""
    if isinstance(wynik, float):
        if not math.isfinite(wynik) or wynik <= 0 or not wynik.is_integer():
            return None, "niepoprawny czas bloku: wartość nie jest znacznikiem Unix"
        return int(wynik), ""
    if isinstance(wynik, str) and wynik.strip().isdigit():
        liczba = int(wynik.strip())
        if liczba <= 0:
            return None, "niepoprawny czas bloku: znacznik Unix musi być dodatni"
        return liczba, ""
    return None, "niepoprawny czas bloku: wartość nie jest znacznikiem Unix"


def status_z_wieku(status: str, wiek_s: float | None) -> str:
    """Nieaktualne tylko przy udanym slocie, gdy wiek pobrania przekracza 120 s."""
    if status in (STATUS_BRAK, STATUS_BLAD):
        return status
    if wiek_s is None:
        return STATUS_BRAK
    if wiek_s > PROG_NIEAKTUALNE_S:
        return STATUS_NIEAKTUALNE
    return STATUS_OK


def _tozsamosci() -> dict:
    return {
        "natywny_sol": {
            "rodzaj": RODZAJ_NATYWNY,
            "adres": None,
            "opis": (
                "Natywne SOL klastra Solana. To nie jest mint SPL i nie jest adresem puli. "
                "Ten odczyt nie podaje emisji natywnego SOL z właściwości mintu WSOL."
            ),
            "nie_jest_mintem_wsol": True,
            "nie_jest_adresem_puli": True,
        },
        "mint_wsol": {
            "rodzaj": RODZAJ_WSOL,
            "adres": WSOL_MINT,
            "opis": (
                "Mint wrapped SOL (WSOL). Właściwości tego mintu — supply, mint authority, "
                "freeze — nie opisują emisji natywnego SOL."
            ),
            "nie_jest_natywnym_sol": True,
            "nie_jest_adresem_puli": True,
        },
        "adres_puli": {
            "rodzaj": RODZAJ_PULA,
            "adres": None,
            "opis": "Konto puli AMM. To nie mint WSOL i nie natywne SOL.",
            "nie_jest_natywnym_sol": True,
            "nie_jest_mintem_wsol": True,
        },
    }


def _wiersz_puli(
    *,
    rodzaj: str,
    adres: str | None,
    para: str | None,
    zrodlo: str,
    plynnosc_usd,
    czas_danych_utc: str | None,
    powod: str,
    etykieta: str = "",
) -> dict:
    plynnosc = _liczba(plynnosc_usd)
    if plynnosc is not None and plynnosc < 0:
        plynnosc = None
        if not powod:
            powod = "płynność jest ujemna — odrzucona"
    return {
        "rodzaj": rodzaj,
        "etykieta": etykieta,
        "adres": adres or None,
        "para": para or None,
        "zrodlo": zrodlo,
        "plynnosc_usd": plynnosc,
        "czas_danych_utc": czas_danych_utc or None,
        "powod": powod,
        "honeypot": None,
        "kontrola_holderow": None,
        "uprawnienia": None,
        "nie_deklaruje_honeypotu": True,
        "nie_deklaruje_holderow": True,
        "nie_deklaruje_uprawnien": True,
    }


def kontekst_pul_sol(pule_cache, moneta_sol=None) -> dict:
    """Tylko już dostępne dane. Nic nie pobiera. Brak zostaje brakiem z powodem."""
    wiersze = [
        _wiersz_puli(
            rodzaj=RODZAJ_NATYWNY,
            adres=None,
            para="SOL",
            zrodlo="klaster Solana (natywne SOL)",
            plynnosc_usd=None,
            czas_danych_utc=None,
            powod=(
                "natywne SOL nie ma adresu puli ani mintu; płynność puli nie dotyczy emisji SOL"
            ),
            etykieta="Natywne SOL",
        ),
        _wiersz_puli(
            rodzaj=RODZAJ_WSOL,
            adres=WSOL_MINT,
            para="WSOL",
            zrodlo="mint wrapped SOL",
            plynnosc_usd=None,
            czas_danych_utc=None,
            powod=(
                "to mint WSOL, nie adres puli i nie emisja natywnego SOL; "
                "brak danych o uprawnieniach w tym odczycie sieci"
            ),
            etykieta="Mint WSOL",
        ),
    ]
    braki: list[str] = []
    zapis = pule_cache if isinstance(pule_cache, dict) else None
    pule = list((zapis or {}).get("pule") or []) if zapis else []
    if zapis is None:
        braki.append(
            "pamięć podręczna pul zakładki jest pusta — ten agent nie pobiera pul ani CoinGecko"
        )
    elif not pule:
        braki.append("pamięć podręczna pul nie zawiera wierszy puli")
    for pula in pule:
        if not isinstance(pula, dict):
            continue
        adres = str(pula.get("adres_puli") or "").strip() or None
        if adres in (None, WSOL_MINT):
            powod = "wiersz puli nie ma adresu puli albo powtórzył mint WSOL"
            if not adres:
                braki.append(powod)
            else:
                braki.append("adres puli nie może być mintem WSOL")
            continue
        blad = str(pula.get("blad") or "").strip()
        plynnosc = pula.get("plynnosc_usd")
        czas = pula.get("czas_pobrania_utc") or pula.get("czas_utc")
        powod = blad
        if plynnosc is None and not powod:
            powod = "płynność puli nie jest w pamięci podręcznej"
        if not czas and not powod:
            powod = "brak czasu danych puli w pamięci podręcznej"
        zrodlo = "pamięć podręczna zakładki pul (CoinGecko on-chain)"
        if pula.get("dex"):
            zrodlo = zrodlo + " · " + str(pula.get("dex"))
        wiersze.append(
            _wiersz_puli(
                rodzaj=RODZAJ_PULA,
                adres=adres,
                para=str(pula.get("para") or "SOL/USDC"),
                zrodlo=zrodlo,
                plynnosc_usd=plynnosc,
                czas_danych_utc=str(czas) if czas else None,
                powod=powod,
                etykieta=str(pula.get("etykieta") or "Pula SOL"),
            )
        )
    rynek = {}
    if isinstance(moneta_sol, dict):
        surowy = moneta_sol.get("rynek")
        if isinstance(surowy, dict):
            rynek = surowy
    if rynek:
        para = str(rynek.get("para") or "").strip() or None
        dex = str(rynek.get("dex") or "").strip() or None
        plynnosc = rynek.get("plynnosc_usd")
        czas = moneta_sol.get("czas_utc") if isinstance(moneta_sol, dict) else None
        powod = (
            "ocena skanera ma parę i płynność DEX, ale nie ma adresu puli — nie uzupełniam go"
        )
        wiersze.append(
            _wiersz_puli(
                rodzaj=RODZAJ_PULA,
                adres=None,
                para=para,
                zrodlo="pamięć podręczna oceny SOL (skaner/DEX, bez nowego HTTP)",
                plynnosc_usd=plynnosc,
                czas_danych_utc=str(czas) if czas else None,
                powod=powod,
                etykieta=(dex or "Para DEX SOL") + " — bez adresu puli",
            )
        )
    elif zapis is None:
        pass
    return {
        "tozsamosci": _tozsamosci(),
        "wiersze": wiersze,
        "braki": braki,
        "atrybucja_pul": ATRYBUCJA_PUL if pule else "",
        "nie_pobiera_pul": True,
        "nie_pobiera_coingecko": True,
        "nie_pobiera_skanera": True,
    }


def _baza_widoku(czas_pobrania_unix: int | None = None) -> dict:
    czas_pobrania_utc = _utc(czas_pobrania_unix)
    return {
        "status": STATUS_BRAK,
        "powod": "",
        "zrodlo": ZRODLO,
        "zrodlo_opis": ZRODLO_OPIS,
        "zrodlo_adres": adres_rpc_diagnostyka(RPC_URL),
        "cluster": RPC_CLUSTER,
        "commitment": COMMITMENT,
        "commitment_uwaga": COMMITMENT_UWAGA,
        "dokumentacja_getslot": RPC_DOCS_GET_SLOT,
        "dokumentacja_getblocktime": RPC_DOCS_GET_BLOCK_TIME,
        "slot": None,
        "czas_bloku_unix": None,
        "czas_bloku_utc": None,
        "powod_czasu_bloku": "brak czasu bloku — jeszcze nie pobrano",
        "czas_pobrania_unix": czas_pobrania_unix,
        "czas_pobrania_utc": czas_pobrania_utc,
        "wiek_s": None,
        "regula_aktualnosci": REGULA_AKTUALNOSCI,
        "prog_nieaktualne_s": PROG_NIEAKTUALNE_S,
        "interwal_s": INTERWAL_S,
        "timeout_cyklu_s": TIMEOUT_CYKLU_S,
        "max_zadan_rpc": MAX_ZADAN_RPC,
        "zadania_rpc": 0,
        "metody": [],
        "kontekst_pul": kontekst_pul_sol(None),
        "ograniczenia": list(OGRANICZENIA),
        "nie_jest_sygnalem": True,
        "nie_blokuje_handlu": True,
        "nie_steruje_sniperem": True,
        "wyslano_on_chain": "nie",
        "dry_run": True,
        "wyplaty": "ZAKAZANE",
    }


def pusty_widok() -> dict:
    widok = _baza_widoku()
    widok["powod"] = "jeszcze nie pobrano potwierdzonego slotu"
    return widok


def _wiek(czas_pobrania_unix: int | None, teraz_unix: int) -> float | None:
    if czas_pobrania_unix is None:
        return None
    return max(0.0, float(teraz_unix - czas_pobrania_unix))


def odswiez_wiek(widok: dict, teraz=None) -> dict:
    """Przelicza wiek i status na gotowej pamięci. Bez HTTP."""
    kopia = dict(widok or pusty_widok())
    teraz_unix = _teraz_unix(teraz)
    wiek = _wiek(kopia.get("czas_pobrania_unix"), teraz_unix)
    kopia["wiek_s"] = None if wiek is None else round(wiek, 1)
    status = kopia.get("status") or STATUS_BRAK
    if status == STATUS_OK or status == STATUS_NIEAKTUALNE:
        nowy = status_z_wieku(STATUS_OK if kopia.get("slot") is not None else status, wiek)
        kopia["status"] = nowy
        if nowy == STATUS_NIEAKTUALNE:
            kopia["powod"] = (
                "dane sieci nieaktualne: od pobrania minęło "
                + str(kopia["wiek_s"])
                + " s, próg "
                + str(int(PROG_NIEAKTUALNE_S))
                + " s (wiek od czasu pobrania, nie od czasu bloku)"
            )
        elif nowy == STATUS_OK:
            if not kopia.get("powod") or "nieaktualne" in str(kopia.get("powod") or ""):
                kopia["powod"] = ""
    elif status == STATUS_BRAK and wiek is None:
        kopia["powod"] = kopia.get("powod") or "jeszcze nie pobrano potwierdzonego slotu"
    return kopia


def zbuduj_widok(
    *,
    slot_payload=None,
    czas_bloku_payload=None,
    zadania_rpc: int = 0,
    metody: list | None = None,
    czas_pobrania_unix: int | None = None,
    teraz=None,
    blad_cyklu: str = "",
    pule_cache=None,
    moneta_sol=None,
    zrodlo_adres: str | None = None,
) -> dict:
    """Składa widok z odpowiedzi RPC. Czas bloku i czas pobrania zostają osobno."""
    teraz_unix = _teraz_unix(teraz)
    pobranie = czas_pobrania_unix if czas_pobrania_unix is not None else teraz_unix
    widok = _baza_widoku(pobranie)
    widok["zadania_rpc"] = int(zadania_rpc)
    widok["metody"] = list(metody or [])
    widok["zrodlo_adres"] = adres_rpc_diagnostyka(zrodlo_adres or RPC_URL)
    widok["kontekst_pul"] = kontekst_pul_sol(pule_cache, moneta_sol)
    widok["wiek_s"] = _wiek(pobranie, teraz_unix)
    if widok["wiek_s"] is not None:
        widok["wiek_s"] = round(widok["wiek_s"], 1)

    if blad_cyklu and slot_payload is None:
        widok["status"] = STATUS_BLAD
        widok["powod"] = ukryj_sekret(blad_cyklu)
        widok["powod_czasu_bloku"] = "brak czasu bloku — cykl RPC nie zwrócił slotu"
        return odswiez_wiek(widok, teraz_unix)

    slot, powod_slotu = parsuj_slot(slot_payload) if slot_payload is not None else (None, "brak odpowiedzi getSlot")
    if slot is None:
        widok["status"] = STATUS_BLAD if slot_payload is not None or blad_cyklu else STATUS_BRAK
        widok["powod"] = ukryj_sekret(blad_cyklu or powod_slotu or "brak potwierdzonego slotu")
        widok["powod_czasu_bloku"] = "brak czasu bloku — niepoprawny albo brakujący slot, getBlockTime nie wywołano"
        if widok["status"] == STATUS_BRAK:
            widok["powod"] = powod_slotu or "jeszcze nie pobrano potwierdzonego slotu"
        return odswiez_wiek(widok, teraz_unix)

    widok["slot"] = slot
    blad_czasu = False
    if czas_bloku_payload is None:
        widok["czas_bloku_unix"] = None
        widok["czas_bloku_utc"] = None
        widok["powod_czasu_bloku"] = (
            ukryj_sekret(blad_cyklu)
            if blad_cyklu
            else "brak odpowiedzi getBlockTime — czas bloku pozostaje pusty"
        )
        blad_czasu = True
    else:
        czas_bloku, powod_czasu = parsuj_czas_bloku(czas_bloku_payload)
        widok["czas_bloku_unix"] = czas_bloku
        widok["czas_bloku_utc"] = _utc(czas_bloku)
        widok["powod_czasu_bloku"] = powod_czasu or ""
        blad_czasu = czas_bloku is None and czy_blad_czasu_bloku(czas_bloku_payload)
    if blad_czasu:
        widok["status"] = STATUS_BLAD
        widok["powod"] = ukryj_sekret(
            widok["powod_czasu_bloku"] or blad_cyklu or "błąd getBlockTime"
        )
    else:
        widok["status"] = STATUS_OK
        widok["powod"] = ""
    return odswiez_wiek(widok, teraz_unix)


def stan_agenta(widok: dict) -> tuple[str, str]:
    status = (widok or {}).get("status") or STATUS_BRAK
    powod = (widok or {}).get("powod") or ""
    slot = (widok or {}).get("slot")
    if status == STATUS_BLAD:
        extra = " Slot " + str(slot) + "." if slot is not None else ""
        detal = powod or (widok or {}).get("powod_czasu_bloku") or (
            "Publiczny odczyt getSlot/getBlockTime nie wrócił."
        )
        return "BLAD", "Błąd RPC." + extra + " " + detal
    if status == STATUS_BRAK:
        return "CZEKA", "Brak danych. " + (powod or "Jeszcze nie pobrano potwierdzonego slotu.")
    if status == STATUS_NIEAKTUALNE:
        return (
            "CZEKA",
            "Nieaktualne. "
            + (powod or REGULA_AKTUALNOSCI)
            + " Slot "
            + (str(slot) if slot is not None else "brak")
            + ". To kontekst, nie zgoda na handel.",
        )
    czas_bloku = (widok or {}).get("czas_bloku_utc") or "brak"
    return (
        "AKTYWNY",
        "Solana RPC publiczny odczyt, commitment "
        + str((widok or {}).get("commitment") or COMMITMENT)
        + ", slot "
        + str(slot)
        + ", czas bloku "
        + str(czas_bloku)
        + ". Kontekst analityczny, bez zgody na handel. WYSLANO_ON_CHAIN=nie.",
    )
