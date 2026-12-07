"""Badanie RSI + EMA200 na już pobranych, zamkniętych świecach.

To osobna symulacja badawcza. Nie składa zleceń, nie woła HTTP i nie
zmienia Snipera, strategii luk ani portfela ExecutionTrader.

Są dwa rozdzielone modele. Wskaźnik, według reguł indicator(), oznacza
pozycję na zamknięciu sygnału. SL i TP sprawdza od następnej świecy,
w kolejności SL, potem TP, potem RSI, i nie wchodzi ponownie na świecy
wyjścia. Badanie wykonania zostawia sygnał na zamknięciu, a zlecenie
modeluje na następnym otwarciu. SL i TP tego badania są liczone od ceny
wykonania. Wyników obu modeli nie wolno czytać jako identycznych.
"""

from __future__ import annotations

from datetime import datetime, timezone

TRYB_PRZECIECIE_70 = "przeciecie_70"
TRYB_POWROT_70 = "powrot_ponizej_70"
TRYB_PRZECIECIE_50 = "przeciecie_50_w_dol"
TRYB_PRZECIECIE_30 = "przeciecie_30_w_dol"
TRYB_WYLACZONE = "wylaczone"
TRYB_DOMYSLNY = TRYB_POWROT_70
TRYBY_WYJSCIA = (
    TRYB_POWROT_70,
    TRYB_PRZECIECIE_70,
    TRYB_PRZECIECIE_50,
    TRYB_PRZECIECIE_30,
    TRYB_WYLACZONE,
)
OPIS_WYJSC = {
    TRYB_PRZECIECIE_70: "wyjście, gdy RSI przecina w górę 70",
    TRYB_POWROT_70: "wyjście, gdy RSI wraca poniżej 70",
    TRYB_PRZECIECIE_50: "wyjście, gdy RSI przecina w dół 50",
    TRYB_PRZECIECIE_30: "wyjście, gdy RSI przecina w dół 30",
    TRYB_WYLACZONE: "Wyłączone",
}

TRYB_SL_PROCENT = "procent"
TRYB_SL_ATR = "atr"
TRYBY_SL = (TRYB_SL_PROCENT, TRYB_SL_ATR)

RSI_OKRES = 14
RSI_DOL = 30.0
RSI_GORA = 70.0
RSI_SRODEK = 50.0
EMA_OKRES = 200
EMA_WZROST_SWIEC = 10
ATR_OKRES = 14
ATR_SL = 2.0
ATR_TP = 4.0
SL_PCT = 0.03
TP_PCT = 0.06
INTERWAL_SWIECY_S = 300
KAPITAL_USD = 10_000.0
UDZIAL_POZYCJI = 0.10
PROWIZJA = 0.001
# Jawny krok kwotowania używany do dwóch ticków poślizgu.
# Kraken SOL/USD ma dwa miejsca ceny, więc tick tego badania to 0,01 USD.
TICK_USD = 0.01
POSLIZG_TICKI = 2
WYSLANO_ON_CHAIN = "nie"

ZMIANA_WOBEC_PINE = (
    "Oryginalny Pine ustawia SL i TP od zamknięcia świecy sygnału. "
    "To badanie liczy sygnał na zamknięciu, a wejście modeluje na następnym "
    "otwarciu powiększonym o dwa ticki. SL i TP są odległością od tej ceny "
    "wykonania, a nie od close sygnału."
)
OBSLUGA_LUK = (
    "Gdy otwarcie świecy przeskakuje przez SL albo TP, wyjście jest po cenie "
    "tego otwarcia, a nie po teoretycznym poziomie poza świecą. Od tej ceny "
    "odejmuję jeszcze poślizg sprzedaży. Gdy jedna świeca sięga i SL, i TP, "
    "a otwarcie jest między poziomami, przyjmuję SL jako pierwszy: w świecy "
    "5 min nie widać kolejności ticków. Wyjście RSI jest sygnałem zamknięcia "
    "i wykonuje się na następnym otwarciu. Jeśli to otwarcie jest już za SL "
    "albo za TP, rozliczam lukę."
)
UWAGA_ZAKRESU = (
    "Zakres jest faktycznym zakresem przekazanych zamkniętych świec "
    "Kraken SOL/USD 5 min. Dostępne świece, także 720, nie są testem od 2023 roku."
)
UWAGA_SKUTECZNOSCI = (
    "Brak transakcji albo brak danych nie oznacza potwierdzonej skuteczności."
)
OPIS_WSKAZNIKA = (
    "Umowny stan wskaźnika. Wejście po zamknięciu. SL i TP są sprawdzane "
    "od następnej świecy, w kolejności SL, potem TP, potem RSI. "
    "Na świecy wyjścia nie ma ponownego wejścia."
)
OPIS_ROZDZIELENIA = (
    "Wskaźnik i badanie wykonania nie są identyczne. Wskaźnik oznacza pozycję "
    "na close sygnału i liczy SL/TP od tego close. Badanie z kosztami zostawia "
    "sygnał na zamknięciu, a wykonanie modeluje na następnym otwarciu, z poślizgiem "
    "i prowizją, a SL/TP liczy od ceny wykonania."
)


def _rsi_z_srednich(avg_gain: float, avg_loss: float) -> float:
    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def rsi_wilder(zamkniecia: list[float], okres: int = RSI_OKRES) -> list[float | None]:
    """RSI Wildera. Pierwsza wartość na indeksie `okres`, ze średniej SMA zmian."""
    wynik: list[float | None] = [None] * len(zamkniecia)
    if okres < 1 or len(zamkniecia) <= okres:
        return wynik
    zyski = []
    straty = []
    for i in range(1, okres + 1):
        delta = zamkniecia[i] - zamkniecia[i - 1]
        zyski.append(delta if delta > 0 else 0.0)
        straty.append(-delta if delta < 0 else 0.0)
    avg_gain = sum(zyski) / okres
    avg_loss = sum(straty) / okres
    wynik[okres] = _rsi_z_srednich(avg_gain, avg_loss)
    for i in range(okres + 1, len(zamkniecia)):
        delta = zamkniecia[i] - zamkniecia[i - 1]
        zysk = delta if delta > 0 else 0.0
        strata = -delta if delta < 0 else 0.0
        avg_gain = (avg_gain * (okres - 1) + zysk) / okres
        avg_loss = (avg_loss * (okres - 1) + strata) / okres
        wynik[i] = _rsi_z_srednich(avg_gain, avg_loss)
    return wynik


def ema(wartosci: list[float], okres: int = EMA_OKRES) -> list[float | None]:
    """EMA z ziarnem SMA. Pierwsza wartość na indeksie `okres - 1`."""
    wynik: list[float | None] = [None] * len(wartosci)
    if okres < 1 or len(wartosci) < okres:
        return wynik
    ziarno = sum(wartosci[:okres]) / okres
    wynik[okres - 1] = ziarno
    alpha = 2.0 / (okres + 1)
    poprzednia = ziarno
    for i in range(okres, len(wartosci)):
        poprzednia = alpha * wartosci[i] + (1.0 - alpha) * poprzednia
        wynik[i] = poprzednia
    return wynik


def atr_wilder(swiece: list[dict], okres: int = ATR_OKRES) -> list[float | None]:
    """ATR jako RMA true range. Pierwsza wartość na indeksie `okres`."""
    wynik: list[float | None] = [None] * len(swiece)
    if okres < 1 or len(swiece) <= okres:
        return wynik
    trs = [0.0]
    for i in range(1, len(swiece)):
        high = float(swiece[i]["high"])
        low = float(swiece[i]["low"])
        prev = float(swiece[i - 1]["close"])
        trs.append(max(high - low, abs(high - prev), abs(low - prev)))
    ziarno = sum(trs[1:okres + 1]) / okres
    wynik[okres] = ziarno
    poprzednia = ziarno
    for i in range(okres + 1, len(swiece)):
        poprzednia = (poprzednia * (okres - 1) + trs[i]) / okres
        wynik[i] = poprzednia
    return wynik


def oblicz_wskazniki(swiece: list[dict]) -> dict:
    zamkniecia = [float(swieca["close"]) for swieca in swiece]
    return {
        "rsi": rsi_wilder(zamkniecia),
        "ema": ema(zamkniecia),
        "atr": atr_wilder(swiece),
    }


def pierwszy_indeks_sygnalu(wymagaj_ema_rosnaca: bool = True) -> int:
    """Pierwszy indeks, na którym znane są RSI, EMA200 i ewentualnie EMA sprzed 10 świec."""
    indeks_ema = EMA_OKRES - 1
    if wymagaj_ema_rosnaca:
        return indeks_ema + EMA_WZROST_SWIEC
    return indeks_ema


def _przecina_w_gore(seria, i: int, prog: float) -> bool:
    if i < 1:
        return False
    poprzedni = seria[i - 1]
    biezacy = seria[i]
    if poprzedni is None or biezacy is None:
        return False
    return poprzedni <= prog and biezacy > prog


def _przecina_w_dol(seria, i: int, prog: float) -> bool:
    if i < 1:
        return False
    poprzedni = seria[i - 1]
    biezacy = seria[i]
    if poprzedni is None or biezacy is None:
        return False
    return poprzedni >= prog and biezacy < prog


def sygnal_wejscia(
    swiece: list[dict],
    i: int,
    *,
    wymagaj_ema_rosnaca: bool = True,
    wskazniki: dict | None = None,
) -> bool:
    """Wejście znane na zamknięciu `i`. Nie czyta świec po `i`."""
    if i < pierwszy_indeks_sygnalu(wymagaj_ema_rosnaca) or i >= len(swiece):
        return False
    w = wskazniki if wskazniki is not None else oblicz_wskazniki(swiece)
    if not _przecina_w_gore(w["rsi"], i, RSI_DOL):
        return False
    ema_teraz = w["ema"][i]
    if ema_teraz is None or float(swiece[i]["close"]) <= ema_teraz:
        return False
    if wymagaj_ema_rosnaca:
        ema_wczesniej = w["ema"][i - EMA_WZROST_SWIEC]
        if ema_wczesniej is None or not (ema_teraz > ema_wczesniej):
            return False
    return True


def sygnal_wyjscia_rsi(
    swiece: list[dict],
    i: int,
    tryb: str,
    *,
    wskazniki: dict | None = None,
) -> bool:
    """Wyjście RSI znane na zamknięciu `i`. Nie czyta świec po `i`."""
    if i < 1 or i >= len(swiece):
        return False
    w = wskazniki if wskazniki is not None else oblicz_wskazniki(swiece)
    rsi = w["rsi"]
    if tryb == TRYB_PRZECIECIE_70:
        return _przecina_w_gore(rsi, i, RSI_GORA)
    if tryb == TRYB_POWROT_70:
        return _przecina_w_dol(rsi, i, RSI_GORA)
    if tryb == TRYB_PRZECIECIE_50:
        return _przecina_w_dol(rsi, i, RSI_SRODEK)
    if tryb == TRYB_PRZECIECIE_30:
        return _przecina_w_dol(rsi, i, RSI_DOL)
    if tryb == TRYB_WYLACZONE:
        return False
    return False


def _liczba(wartosc) -> float | None:
    try:
        liczba = float(wartosc)
    except (TypeError, ValueError):
        return None
    if liczba != liczba or liczba in (float("inf"), float("-inf")):
        return None
    return liczba


def _swieca_poprawna(swieca) -> bool:
    if not isinstance(swieca, dict):
        return False
    open_ = _liczba(swieca.get("open"))
    high = _liczba(swieca.get("high"))
    low = _liczba(swieca.get("low"))
    close = _liczba(swieca.get("close"))
    if None in (open_, high, low, close):
        return False
    if min(open_, high, low, close) <= 0:
        return False
    if high < low or high < open_ or high < close or low > open_ or low > close:
        return False
    return True


def _r(wartosc: float, miejsca: int = 8) -> float:
    return round(float(wartosc), miejsca)


def _slip(tick_usd: float | None) -> tuple[float, str]:
    if tick_usd is None:
        return 0.0, "Poślizg nie jest naliczony, bo nie podano jawnej wielkości ticka."
    return POSLIZG_TICKI * float(tick_usd), (
        "Poślizg to "
        + str(POSLIZG_TICKI)
        + " ticki. Tick jest jawny: "
        + format(float(tick_usd), "f")
        + " USD."
    )


def _poziomy(fill: float, tryb_sl: str, atr_sygnalu: float | None) -> tuple[float, float] | None:
    if tryb_sl == TRYB_SL_PROCENT:
        sl = fill * (1.0 - SL_PCT)
        tp = fill * (1.0 + TP_PCT)
    elif tryb_sl == TRYB_SL_ATR:
        if atr_sygnalu is None or atr_sygnalu <= 0:
            return None
        sl = fill - ATR_SL * atr_sygnalu
        tp = fill + ATR_TP * atr_sygnalu
    else:
        return None
    if sl <= 0 or sl >= fill or tp <= fill:
        return None
    return sl, tp


def _wyjscie_cenowe(swieca: dict, sl: float, tp: float, slip: float) -> tuple[str, float] | None:
    open_ = float(swieca["open"])
    high = float(swieca["high"])
    low = float(swieca["low"])
    if open_ <= sl:
        return "sl_luka", open_ - slip
    if open_ >= tp:
        return "tp_luka", open_ - slip
    dotyka_sl = low <= sl
    dotyka_tp = high >= tp
    if dotyka_sl and dotyka_tp:
        return "sl_i_tp_sl_pierwszy", sl - slip
    if dotyka_sl:
        return "sl", sl - slip
    if dotyka_tp:
        return "tp", tp - slip
    return None


def _czas(swieca: dict, pole: str) -> str | None:
    wartosc = swieca.get(pole)
    if wartosc is None or wartosc == "":
        return None
    return str(wartosc)


def _unix_startu(swieca: dict) -> int | None:
    surowy = swieca.get("czas")
    if isinstance(surowy, bool):
        surowy = None
    if isinstance(surowy, (int, float)) and surowy > 0 and float(surowy) == int(surowy):
        return int(surowy)
    tekst = _czas(swieca, "czas_utc")
    if not tekst:
        return None
    try:
        moment = datetime.fromisoformat(tekst)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp())


def _czas_sygnalu(swieca: dict) -> str | None:
    """Sygnał powstaje przy zamknięciu świecy, 5 minut po jej początku."""
    zamkniecie = _czas(swieca, "czas_zamkniecia_utc")
    if zamkniecie:
        return zamkniecie
    start = _unix_startu(swieca)
    if start is None:
        return None
    return datetime.fromtimestamp(start + INTERWAL_SWIECY_S, timezone.utc).isoformat(timespec="seconds")


def _luka_historii(swiece: list[dict]) -> dict | None:
    """Przerwa inna niż 5 minut zatrzymuje badanie. Nie skleja świec przez lukę."""
    if len(swiece) < 2:
        return None
    poprzedni = _unix_startu(swiece[0])
    if poprzedni is None:
        return {
            "indeks": 0,
            "przerwa_s": None,
            "od_utc": None,
            "do_utc": _czas(swiece[0], "czas_utc"),
        }
    for i in range(1, len(swiece)):
        teraz = _unix_startu(swiece[i])
        if teraz is None or teraz - poprzedni != INTERWAL_SWIECY_S:
            return {
                "indeks": i,
                "przerwa_s": None if teraz is None else teraz - poprzedni,
                "od_utc": _czas(swiece[i - 1], "czas_utc"),
                "do_utc": _czas(swiece[i], "czas_utc"),
            }
        poprzedni = teraz
    return None


def _powod_luki(luka: dict) -> str:
    przerwa = luka.get("przerwa_s")
    if przerwa is None:
        return (
            "Luka w historii: brak czasu świecy. Badanie jest zatrzymane "
            "i nie dostaje statusu policzone."
        )
    godziny, reszta = divmod(int(przerwa), 3600)
    minuty, _sekundy = divmod(reszta, 60)
    return (
        "Luka w historii zatrzymuje badanie. Między "
        + str(luka.get("od_utc") or "brak")
        + " a "
        + str(luka.get("do_utc") or "brak")
        + " mija "
        + str(int(przerwa))
        + " s ("
        + str(godziny)
        + " h "
        + str(minuty)
        + " min), a interwał świecy to 5 min. "
        "Wejście po tej przerwie nie jest liczone. Status nie jest policzone."
    )


def _odczyt_ostatni(swiece: list[dict], wskazniki: dict) -> dict:
    if not swiece:
        return {"indeks": None, "czas_utc": None, "close": None, "rsi": None, "ema": None, "atr": None}
    i = len(swiece) - 1

    def wartosc(nazwa: str):
        seria = wskazniki.get(nazwa) or []
        if i >= len(seria) or seria[i] is None:
            return None
        return _r(seria[i])

    return {
        "indeks": i,
        "czas_utc": _czas_sygnalu(swiece[i]),
        "close": _r(float(swiece[i]["close"])),
        "rsi": wartosc("rsi"),
        "ema": wartosc("ema"),
        "atr": wartosc("atr"),
    }


def prowadz_wskaznik(
    swiece: list[dict],
    wejscia: list[int],
    wyjscia_rsi: list[int],
    *,
    tryb_sl: str,
    atr: list[float | None] | None = None,
    tryb_wyjscia: str = TRYB_DOMYSLNY,
) -> dict:
    """Umowna pozycja wskaźnika. Bez prowizji, bez poślizgu i bez fillu na open."""
    wejscia_set = {i for i in wejscia if isinstance(i, int)}
    wyjscia_set = set() if tryb_wyjscia == TRYB_WYLACZONE else {i for i in wyjscia_rsi if isinstance(i, int)}
    atr = atr if atr is not None else [None] * len(swiece)
    pozycja = None
    zdarzenia = []
    sygnal = "brak"
    for i, swieca in enumerate(swiece):
        wyszedl = False
        sygnal = "brak"
        if pozycja is not None and i > pozycja["indeks_wejscia"]:
            low = float(swieca["low"])
            high = float(swieca["high"])
            if low <= pozycja["sl"]:
                zdarzenia.append(_zdarzenie_wskaznika(pozycja, i, swieca, pozycja["sl"], "wyjscie_sl"))
                pozycja = None
                wyszedl = True
                sygnal = "wyjscie_sl"
            elif high >= pozycja["tp"]:
                zdarzenia.append(_zdarzenie_wskaznika(pozycja, i, swieca, pozycja["tp"], "wyjscie_tp"))
                pozycja = None
                wyszedl = True
                sygnal = "wyjscie_tp"
            elif i in wyjscia_set:
                cena = float(swieca["close"])
                zdarzenia.append(_zdarzenie_wskaznika(pozycja, i, swieca, cena, "wyjscie_rsi"))
                pozycja = None
                wyszedl = True
                sygnal = "wyjscie_rsi"
            else:
                sygnal = "brak"
        elif pozycja is not None:
            sygnal = "brak"
        if pozycja is None and not wyszedl and i in wejscia_set:
            cena = float(swieca["close"])
            atr_wejscia = atr[i] if 0 <= i < len(atr) else None
            poziomy = _poziomy(cena, tryb_sl, atr_wejscia)
            if poziomy is None or cena <= 0:
                continue
            sl, tp = poziomy
            pozycja = {
                "indeks_wejscia": i,
                "swieca_wejscia": swieca,
                "cena_wejscia": cena,
                "sl": sl,
                "tp": tp,
                "atr_wejscia": atr_wejscia,
            }
            zdarzenia.append(_zdarzenie_wskaznika(pozycja, i, swieca, cena, "wejscie"))
            sygnal = "wejscie"
    otwarta = None
    if pozycja is not None:
        otwarta = {
            "stan": "long",
            "indeks_wejscia": pozycja["indeks_wejscia"],
            "czas_wejscia_utc": _czas_sygnalu(pozycja["swieca_wejscia"]),
            "cena_wejscia": _r(pozycja["cena_wejscia"]),
            "sl": _r(pozycja["sl"]),
            "tp": _r(pozycja["tp"]),
            "atr_wejscia": None if pozycja["atr_wejscia"] is None else _r(pozycja["atr_wejscia"]),
        }
    return {
        "model": "wskaznik",
        "tryb_sl": tryb_sl,
        "tryb_wyjscia": tryb_wyjscia,
        "stan": "long" if otwarta else "brak",
        "sygnal": sygnal,
        "pozycja": otwarta,
        "sl": None if otwarta is None else otwarta["sl"],
        "tp": None if otwarta is None else otwarta["tp"],
        "cena_wejscia": None if otwarta is None else otwarta["cena_wejscia"],
        "liczba_wejsc": sum(1 for item in zdarzenia if item["rodzaj"] == "wejscie"),
        "liczba_wyjsc": sum(1 for item in zdarzenia if item["rodzaj"] != "wejscie"),
        "zdarzenia": zdarzenia,
        "opis": OPIS_WSKAZNIKA,
    }


def _zdarzenie_wskaznika(pozycja: dict, i: int, swieca: dict, cena: float, rodzaj: str) -> dict:
    return {
        "rodzaj": rodzaj,
        "indeks": i,
        "czas_utc": _czas_sygnalu(swieca),
        "cena": _r(cena),
        "cena_wejscia": _r(pozycja["cena_wejscia"]),
        "sl": _r(pozycja["sl"]),
        "tp": _r(pozycja["tp"]),
    }


def egzekwuj(
    swiece: list[dict],
    wejscia: list[int],
    wyjscia_rsi: list[int],
    *,
    tryb_sl: str,
    atr: list[float | None] | None = None,
    tick_usd: float | None = TICK_USD,
    tryb_wyjscia: str = TRYB_DOMYSLNY,
) -> dict:
    """Jedna pozycja long. `wejscia` to indeksy świec sygnału, nie świec wejścia."""
    slip, opis_slip = _slip(tick_usd)
    wejscia_set = {i for i in wejscia if isinstance(i, int)}
    wyjscia_set = set() if tryb_wyjscia == TRYB_WYLACZONE else {i for i in wyjscia_rsi if isinstance(i, int)}
    atr = atr if atr is not None else [None] * len(swiece)
    kapital = KAPITAL_USD
    gotowka = KAPITAL_USD
    pozycja = None
    transakcje = []
    szczyt = KAPITAL_USD
    obsuniecie = 0.0
    obsuniecie_pct = 0.0

    def kapital_z_wycena(cena: float | None) -> float:
        if pozycja is None or cena is None:
            return gotowka
        return gotowka + pozycja["ilosc"] * cena

    def zapisz_obsuniecie(cena: float | None) -> None:
        nonlocal szczyt, obsuniecie, obsuniecie_pct
        wycena = kapital_z_wycena(cena)
        if wycena > szczyt:
            szczyt = wycena
        if szczyt <= 0:
            return
        spadek = szczyt - wycena
        if spadek > obsuniecie:
            obsuniecie = spadek
        udzial = spadek / szczyt
        if udzial > obsuniecie_pct:
            obsuniecie_pct = udzial

    def domknij(i: int, cena: float, powod: str) -> None:
        nonlocal gotowka, pozycja
        ilosc = pozycja["ilosc"]
        prowizja = ilosc * cena * PROWIZJA
        gotowka += ilosc * cena - prowizja
        koszty = pozycja["prowizja_wejscie"] + prowizja
        wynik = ilosc * (cena - pozycja["cena_wejscia"]) - koszty
        transakcje.append(
            _transakcja(
                pozycja,
                tryb_sl=tryb_sl,
                tryb_wyjscia=tryb_wyjscia,
                tick_usd=tick_usd,
                indeks_wyjscia=i,
                swieca_wyjscia=swiece[i],
                cena_wyjscia=cena,
                powod=powod,
                prowizja_wyjscie=prowizja,
                koszty=koszty,
                wynik=wynik,
                otwarta=False,
            )
        )
        pozycja = None
        zapisz_obsuniecie(None)

    for i, swieca in enumerate(swiece):
        byla_pozycja = pozycja is not None
        if byla_pozycja and pozycja.get("rsi_na_otwarciu"):
            otwarcie = float(swieca["open"])
            if otwarcie <= pozycja["sl"]:
                domknij(i, otwarcie - slip, "sl_luka")
            elif otwarcie >= pozycja["tp"]:
                domknij(i, otwarcie - slip, "tp_luka")
            else:
                domknij(i, otwarcie - slip, "rsi_" + tryb_wyjscia)
        elif byla_pozycja:
            trafienie = _wyjscie_cenowe(swieca, pozycja["sl"], pozycja["tp"], slip)
            if trafienie is not None:
                domknij(i, trafienie[1], trafienie[0])
            elif i in wyjscia_set:
                pozycja["rsi_na_otwarciu"] = True
        if pozycja is None and not byla_pozycja and (i - 1) in wejscia_set:
            fill = float(swieca["open"]) + slip
            atr_sygnalu = atr[i - 1] if 0 <= i - 1 < len(atr) else None
            poziomy = _poziomy(fill, tryb_sl, atr_sygnalu)
            if poziomy is None or gotowka <= 0 or fill <= 0:
                continue
            sl, tp = poziomy
            notional = gotowka * UDZIAL_POZYCJI
            ilosc = notional / fill
            prowizja = notional * PROWIZJA
            gotowka -= notional + prowizja
            pozycja = {
                "indeks_sygnalu": i - 1,
                "swieca_sygnalu": swiece[i - 1],
                "indeks_wejscia": i,
                "swieca_wejscia": swieca,
                "cena_otwarcia": float(swieca["open"]),
                "cena_wejscia": fill,
                "sl": sl,
                "tp": tp,
                "atr_sygnalu": atr_sygnalu,
                "ilosc": ilosc,
                "notional": notional,
                "prowizja_wejscie": prowizja,
                "rsi_na_otwarciu": False,
            }
            zapisz_obsuniecie(fill)
            trafienie = _wyjscie_cenowe(swieca, sl, tp, slip)
            if trafienie is not None:
                domknij(i, trafienie[1], trafienie[0])
            elif i in wyjscia_set:
                pozycja["rsi_na_otwarciu"] = True
        if pozycja is not None:
            zapisz_obsuniecie(float(swieca["close"]))

    otwarta = None
    if pozycja is not None:
        ostatnia = swiece[-1]
        cena = float(ostatnia["close"])
        niezrealizowany = pozycja["ilosc"] * (cena - pozycja["cena_wejscia"]) - pozycja["prowizja_wejscie"]
        otwarta = _transakcja(
            pozycja,
            tryb_sl=tryb_sl,
            tryb_wyjscia=tryb_wyjscia,
            tick_usd=tick_usd,
            indeks_wyjscia=None,
            swieca_wyjscia=None,
            cena_wyjscia=None,
            powod=None,
            prowizja_wyjscie=None,
            koszty=pozycja["prowizja_wejscie"],
            wynik=None,
            otwarta=True,
        )
        otwarta["wycena_close_usd"] = _r(cena)
        otwarta["niezrealizowany_po_koszcie_wejscia_usd"] = _r(niezrealizowany)
        otwarta["uwaga"] = (
            "Pozycja jest otwarta. Wycena używa ostatniego zamknięcia i nie jest "
            "zrealizowanym wynikiem. Prowizja wyjścia nie została jeszcze pobrana."
        )
        zapisz_obsuniecie(cena)

    koszty = sum(item["koszty_usd"] for item in transakcje)
    if otwarta is not None:
        koszty += otwarta["koszty_usd"]
    wynik = sum(item["wynik_netto_usd"] for item in transakcje)
    if pozycja is not None and swiece:
        wartosc_portfela = kapital_z_wycena(float(swiece[-1]["close"]))
    else:
        wartosc_portfela = gotowka
    return {
        "tryb_sl": tryb_sl,
        "tryb_wyjscia": tryb_wyjscia,
        "opis_wyjscia": OPIS_WYJSC.get(tryb_wyjscia, tryb_wyjscia),
        "tick_usd": None if tick_usd is None else _r(tick_usd, 8),
        "opis_poslizgu": opis_slip,
        "transakcje": transakcje,
        "liczba_transakcji": len(transakcje),
        "pozycja_otwarta": otwarta,
        "koszty_usd": _r(koszty),
        "wynik_netto_usd": _r(wynik),
        "gotowka_usd": _r(gotowka),
        "wartosc_portfela_usd": _r(wartosc_portfela),
        "obsuniecie_max_usd": _r(obsuniecie),
        "obsuniecie_max_pct": _r(obsuniecie_pct, 8),
        "kapital_start_usd": _r(kapital),
        "udzial_pozycji": UDZIAL_POZYCJI,
        "prowizja": PROWIZJA,
    }


def _transakcja(
    pozycja: dict,
    *,
    tryb_sl: str,
    tryb_wyjscia: str,
    tick_usd: float | None,
    indeks_wyjscia: int | None,
    swieca_wyjscia: dict | None,
    cena_wyjscia: float | None,
    powod: str | None,
    prowizja_wyjscie: float | None,
    koszty: float,
    wynik: float | None,
    otwarta: bool,
) -> dict:
    sygnal = pozycja["swieca_sygnalu"]
    wejscie = pozycja["swieca_wejscia"]
    return {
        "wariant": tryb_sl,
        "tryb_wyjscia": tryb_wyjscia,
        "indeks_sygnalu": pozycja["indeks_sygnalu"],
        "czas_sygnalu_utc": _czas_sygnalu(sygnal),
        "cena_sygnalu": _r(float(sygnal["close"])),
        "indeks_wejscia": pozycja["indeks_wejscia"],
        "czas_wejscia_utc": _czas(wejscie, "czas_utc"),
        "cena_otwarcia": _r(pozycja["cena_otwarcia"]),
        "cena_wejscia": _r(pozycja["cena_wejscia"]),
        "tick_usd": None if tick_usd is None else _r(tick_usd),
        "poślizg_ticki": 0 if tick_usd is None else POSLIZG_TICKI,
        "sl": _r(pozycja["sl"]),
        "tp": _r(pozycja["tp"]),
        "atr_sygnalu": None if pozycja["atr_sygnalu"] is None else _r(pozycja["atr_sygnalu"]),
        "ilosc": _r(pozycja["ilosc"]),
        "notional_usd": _r(pozycja["notional"]),
        "prowizja_wejscie_usd": _r(pozycja["prowizja_wejscie"]),
        "indeks_wyjscia": indeks_wyjscia,
        "czas_wyjscia_utc": None if swieca_wyjscia is None else _czas(swieca_wyjscia, "czas_utc"),
        "cena_wyjscia": None if cena_wyjscia is None else _r(cena_wyjscia),
        "powod_wyjscia": powod,
        "prowizja_wyjscie_usd": None if prowizja_wyjscie is None else _r(prowizja_wyjscie),
        "koszty_usd": _r(koszty),
        "wynik_netto_usd": None if wynik is None else _r(wynik),
        "otwarta": otwarta,
    }


def _meta_historii(swiece: list[dict], wymagaj_ema_rosnaca: bool) -> dict:
    pierwszy = pierwszy_indeks_sygnalu(wymagaj_ema_rosnaca)
    return {
        "zrodlo": "już pobrane zamknięte świece Kraken SOL/USD 5 min",
        "para": "SOL/USD",
        "interwal": "5 min",
        "liczba_swiec": len(swiece),
        "poczatek_utc": _czas(swiece[0], "czas_utc") if swiece else None,
        "koniec_utc": _czas(swiece[-1], "czas_utc") if swiece else None,
        "rozgrzewka_indeks": pierwszy,
        "rozgrzewka_opis": (
            "EMA200 zaczyna się na indeksie 199, RSI Wildera 14 i ATR14 na indeksie 14. "
            "Przy włączonym warunku rosnącej EMA pierwszy sygnał jest możliwy na indeksie "
            + str(pierwszy)
            + ", bo potrzebne jest porównanie z EMA sprzed "
            + str(EMA_WZROST_SWIEC)
            + " świec. Wskaźnik oznacza pozycję na tym zamknięciu. "
            "Badanie wykonania potrzebuje jeszcze następnego otwarcia."
        ),
        "to_nie_jest_test_od_2023": True,
        "uwaga_zakresu": UWAGA_ZAKRESU,
    }


def _widok_pusty(powod: str, status: str, swiece: list[dict] | None, tryb_wyjscia: str, ema_rosnaca: bool) -> dict:
    historia = _meta_historii(swiece or [], ema_rosnaca)
    return {
        "status": status,
        "powod": powod,
        "badanie": "RSI + EMA200",
        "dry_run": True,
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
        "nie_steruje_sniperem": True,
        "nie_zmienia_portfela": True,
        "nie_zmienia_strategii_luk": True,
        "skutecznosc_potwierdzona": False,
        "uwaga_skutecznosci": UWAGA_SKUTECZNOSCI,
        "zmiana_wobec_pine": ZMIANA_WOBEC_PINE,
        "obsluga_luk": OBSLUGA_LUK,
        "parametry": _parametry(tryb_wyjscia, ema_rosnaca, TICK_USD),
        "historia": historia,
        "odczyt": None,
        "rozdzielenie_modeli": OPIS_ROZDZIELENIA,
        "modele_identyczne": False,
        "warianty": [],
        "liczba_swiec": historia["liczba_swiec"],
        "poczatek_utc": historia["poczatek_utc"],
        "koniec_utc": historia["koniec_utc"],
    }


def _parametry(tryb_wyjscia: str, ema_rosnaca: bool, tick_usd: float | None) -> dict:
    return {
        "rsi_okres": RSI_OKRES,
        "rsi_dol": RSI_DOL,
        "rsi_gora": RSI_GORA,
        "ema_okres": EMA_OKRES,
        "ema_rosnaca": ema_rosnaca,
        "ema_wzrost_swiec": EMA_WZROST_SWIEC,
        "tryb_wyjscia": tryb_wyjscia,
        "opis_wyjscia": OPIS_WYJSC.get(tryb_wyjscia, tryb_wyjscia),
        "tryby_wyjscia": list(TRYBY_WYJSCIA),
        "opisy_wyjscia": [OPIS_WYJSC[tryb] for tryb in TRYBY_WYJSCIA],
        "sl_pct": SL_PCT,
        "tp_pct": TP_PCT,
        "atr_okres": ATR_OKRES,
        "atr_sl": ATR_SL,
        "atr_tp": ATR_TP,
        "kapital_usd": KAPITAL_USD,
        "udzial_pozycji": UDZIAL_POZYCJI,
        "prowizja_strona": PROWIZJA,
        "tick_usd": tick_usd,
        "poślizg_ticki": POSLIZG_TICKI,
        "kierunek": "long",
        "jedna_pozycja": True,
    }


def zbadaj(
    swiece: list[dict] | None,
    *,
    tryb_wyjscia: str = TRYB_DOMYSLNY,
    wymagaj_ema_rosnaca: bool = True,
    tick_usd: float | None = TICK_USD,
) -> dict:
    """Liczy badanie na przekazanych świecach. Bez HTTP i bez zleceń."""
    if tryb_wyjscia not in TRYBY_WYJSCIA:
        return _widok_pusty(
            "Nieznany tryb wyjścia RSI.",
            "bledne_dane",
            swiece if isinstance(swiece, list) else [],
            tryb_wyjscia,
            wymagaj_ema_rosnaca,
        )
    if not swiece:
        return _widok_pusty(
            "Brak zamkniętych świec do badania RSI + EMA200.",
            "brak_danych",
            [],
            tryb_wyjscia,
            wymagaj_ema_rosnaca,
        )
    if any(not _swieca_poprawna(swieca) for swieca in swiece):
        return _widok_pusty(
            "Świece OHLC są niepoprawne. Badanie nie zostało policzone.",
            "bledne_dane",
            [],
            tryb_wyjscia,
            wymagaj_ema_rosnaca,
        )
    luka = _luka_historii(swiece)
    if luka is not None:
        widok = _widok_pusty(
            _powod_luki(luka),
            "luka_w_historii",
            swiece,
            tryb_wyjscia,
            wymagaj_ema_rosnaca,
        )
        widok["historia"]["luka"] = luka
        return widok
    wskazniki = oblicz_wskazniki(swiece)
    pierwszy = pierwszy_indeks_sygnalu(wymagaj_ema_rosnaca)
    historia = _meta_historii(swiece, wymagaj_ema_rosnaca)
    odczyt = _odczyt_ostatni(swiece, wskazniki)
    if len(swiece) <= pierwszy:
        widok = _widok_pusty(
            "Za mało zamkniętych świec po rozgrzewce wskaźników. "
            "Pierwszy sygnał jest możliwy na indeksie "
            + str(pierwszy)
            + ", jest "
            + str(len(swiece))
            + " świec. To nie jest test od 2023 roku.",
            "za_krotka_historia",
            swiece,
            tryb_wyjscia,
            wymagaj_ema_rosnaca,
        )
        widok["historia"] = historia
        widok["odczyt"] = odczyt
        widok["liczba_swiec"] = len(swiece)
        widok["poczatek_utc"] = historia["poczatek_utc"]
        widok["koniec_utc"] = historia["koniec_utc"]
        return widok

    wejscia_wskaznika = [
        i
        for i in range(pierwszy, len(swiece))
        if sygnal_wejscia(swiece, i, wymagaj_ema_rosnaca=wymagaj_ema_rosnaca, wskazniki=wskazniki)
    ]
    wejscia_wykonania = [i for i in wejscia_wskaznika if i + 1 < len(swiece)]
    wyjscia = [
        i
        for i in range(pierwszy, len(swiece))
        if sygnal_wyjscia_rsi(swiece, i, tryb_wyjscia, wskazniki=wskazniki)
    ]
    warianty = []
    for tryb_sl in TRYBY_SL:
        wykonanie = egzekwuj(
            swiece,
            wejscia_wykonania,
            wyjscia,
            tryb_sl=tryb_sl,
            atr=wskazniki["atr"],
            tick_usd=tick_usd,
            tryb_wyjscia=tryb_wyjscia,
        )
        wykonanie["wskaznik"] = prowadz_wskaznik(
            swiece,
            wejscia_wskaznika,
            wyjscia,
            tryb_sl=tryb_sl,
            atr=wskazniki["atr"],
            tryb_wyjscia=tryb_wyjscia,
        )
        wykonanie["model"] = "wykonanie"
        warianty.append(wykonanie)
    liczba = sum(item["liczba_transakcji"] for item in warianty)
    otwarte = sum(1 for item in warianty if item["pozycja_otwarta"])
    stany = ", ".join(
        item["tryb_sl"] + " " + item["wskaznik"]["stan"] + "/" + item["wskaznik"]["sygnal"]
        for item in warianty
    )
    if liczba == 0 and otwarte == 0:
        powod = (
            "Badanie wykonania nie ma transakcji. Wskaźnik: "
            + stany
            + ". "
            + OPIS_ROZDZIELENIA
            + " "
            + UWAGA_SKUTECZNOSCI
        )
    else:
        powod = (
            "Badanie wykonania: "
            + str(liczba)
            + " zamkniętych transakcji. Wskaźnik: "
            + stany
            + ". "
            + OPIS_ROZDZIELENIA
            + " "
            + UWAGA_SKUTECZNOSCI
        )
    return {
        "status": "policzone",
        "powod": powod,
        "badanie": "RSI + EMA200",
        "dry_run": True,
        "wyslano_on_chain": WYSLANO_ON_CHAIN,
        "nie_steruje_sniperem": True,
        "nie_zmienia_portfela": True,
        "nie_zmienia_strategii_luk": True,
        "skutecznosc_potwierdzona": False,
        "uwaga_skutecznosci": UWAGA_SKUTECZNOSCI,
        "zmiana_wobec_pine": ZMIANA_WOBEC_PINE,
        "obsluga_luk": OBSLUGA_LUK,
        "rozdzielenie_modeli": OPIS_ROZDZIELENIA,
        "modele_identyczne": False,
        "parametry": _parametry(tryb_wyjscia, wymagaj_ema_rosnaca, tick_usd),
        "historia": historia,
        "odczyt": odczyt,
        "warianty": warianty,
        "liczba_swiec": len(swiece),
        "poczatek_utc": historia["poczatek_utc"],
        "koniec_utc": historia["koniec_utc"],
        "liczba_sygnalow_wejscia": len(wejscia_wykonania),
        "liczba_sygnalow_wskaznika": len(wejscia_wskaznika),
    }


def pusty_widok() -> dict:
    return _widok_pusty(
        "Jeszcze nie zbadano zamkniętych świec.",
        "brak_danych",
        [],
        TRYB_DOMYSLNY,
        True,
    )


def stan_agenta(widok: dict) -> tuple[str, str]:
    status = (widok or {}).get("status") or "brak_danych"
    historia = (widok or {}).get("historia") or {}
    zakres = (
        str(historia.get("liczba_swiec") if historia.get("liczba_swiec") is not None else widok.get("liczba_swiec") or 0)
        + " świec, "
        + str(historia.get("poczatek_utc") or "brak początku")
        + " — "
        + str(historia.get("koniec_utc") or "brak końca")
    )
    tekst = "RSI + EMA200, DRY_RUN. " + zakres + ". " + str((widok or {}).get("powod") or "")
    if status == "policzone":
        return "BADANIE", tekst
    if status == "bledne_dane":
        return "BLAD", tekst
    return "CZEKA", tekst
