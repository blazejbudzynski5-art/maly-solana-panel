import csv
from datetime import datetime, timezone

from sciezki import katalog_historia


def plik_awarii():
    return katalog_historia() / "awarie_sieci.csv"


def zapisz_stan(dane):
    plik = plik_awarii()
    plik.parent.mkdir(parents=True, exist_ok=True)

    teraz = datetime.now(timezone.utc).isoformat(timespec="seconds")
    dziala = (
        dane.get("dns") == "OK"
        and dane.get("api") == "OK"
        and dane.get("http") == 200
    )

    stan = "OK" if dziala else "AWARIA"
    poprzedni = None

    if plik.exists():
        with plik.open("r", encoding="utf-8", newline="") as f:
            for wiersz in csv.DictReader(f):
                poprzedni = wiersz.get("stan")

    if stan == poprzedni:
        return

    nowy = not plik.exists() or plik.stat().st_size == 0

    with plik.open("a", encoding="utf-8", newline="") as f:
        pola = ["czas_utc", "stan", "dns", "api", "http", "blad"]
        writer = csv.DictWriter(f, fieldnames=pola)

        if nowy:
            writer.writeheader()

        writer.writerow({
            "czas_utc": teraz,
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
