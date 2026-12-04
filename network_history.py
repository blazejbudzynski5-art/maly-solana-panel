import csv
from datetime import datetime, timezone

from sciezki import katalog_historia


POLA = ["czas_utc", "stan", "dns", "api", "http", "blad"]
# Ważność wpisu i interwał dopisania tej samej sygnatury. Poza pętlą 400 ms.
WAZNOSC_OBSERWACJI_S = 60.0


def plik_awarii():
    return katalog_historia() / "awarie_sieci.csv"


def _http_txt(value) -> str:
    if value is None:
        return ""
    tekst = str(value).strip()
    if not tekst or tekst.lower() == "none":
        return ""
    return tekst


def _stan(dane) -> str:
    dziala = (
        dane.get("dns") == "OK"
        and dane.get("api") == "OK"
        and dane.get("http") == 200
    )
    return "OK" if dziala else "AWARIA"


def _sygnatura_danych(dane) -> tuple[str, str, str, str]:
    return (
        _stan(dane),
        str(dane.get("dns") or ""),
        str(dane.get("api") or ""),
        _http_txt(dane.get("http")),
    )


def _sygnatura_wiersza(wiersz: dict) -> tuple[str, str, str, str]:
    return (
        str(wiersz.get("stan") or "").strip().upper(),
        str(wiersz.get("dns") or ""),
        str(wiersz.get("api") or ""),
        _http_txt(wiersz.get("http")),
    )


def _czas_wiersza(wiersz: dict) -> datetime | None:
    tekst = str(wiersz.get("czas_utc") or "").strip()
    if not tekst:
        return None
    try:
        dt = datetime.fromisoformat(tekst)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def zapisz_stan(dane, teraz: datetime | None = None):
    """Zapis zmiany albo odświeżenia po WAZNOSC_OBSERWACJI_S. Bez HTTP."""
    plik = plik_awarii()
    plik.parent.mkdir(parents=True, exist_ok=True)

    if teraz is None:
        teraz = datetime.now(timezone.utc)
    elif teraz.tzinfo is None:
        teraz = teraz.replace(tzinfo=timezone.utc)
    else:
        teraz = teraz.astimezone(timezone.utc)
    znacznik = teraz.isoformat(timespec="seconds")
    stan = _stan(dane)
    sygnatura = _sygnatura_danych(dane)
    poprzedni = None

    if plik.exists():
        with plik.open("r", encoding="utf-8", newline="") as f:
            for wiersz in csv.DictReader(f):
                poprzedni = wiersz

    if poprzedni is not None and _sygnatura_wiersza(poprzedni) == sygnatura:
        poprzedni_czas = _czas_wiersza(poprzedni)
        if poprzedni_czas is not None:
            wiek = (teraz - poprzedni_czas).total_seconds()
            if wiek < WAZNOSC_OBSERWACJI_S:
                return

    nowy = not plik.exists() or plik.stat().st_size == 0

    with plik.open("a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=POLA)

        if nowy:
            writer.writeheader()

        writer.writerow({
            "czas_utc": znacznik,
            "stan": stan,
            "dns": dane.get("dns", ""),
            "api": dane.get("api", ""),
            "http": dane.get("http", ""),
            "blad": dane.get("blad", ""),
        })

def pobierz_historie(limit=30):
    plik = plik_awarii()
    if not plik.exists():
        return []

    with plik.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))[-limit:]
