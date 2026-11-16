
import csv
from datetime import datetime, timezone
from pathlib import Path

PLIK = Path.home() / "maly-solana-panel/historia/awarie_sieci.csv"

def zapisz_stan(dane):
    PLIK.parent.mkdir(parents=True, exist_ok=True)

    teraz = datetime.now(timezone.utc).isoformat(timespec="seconds")
    dziala = (
        dane.get("dns") == "OK"
        and dane.get("api") == "OK"
        and dane.get("http") == 200
    )

    stan = "OK" if dziala else "AWARIA"
    poprzedni = None

    if PLIK.exists():
        with PLIK.open("r", encoding="utf-8", newline="") as f:
            for wiersz in csv.DictReader(f):
                poprzedni = wiersz.get("stan")

    if stan == poprzedni:
        return

    nowy = not PLIK.exists() or PLIK.stat().st_size == 0

    with PLIK.open("a", encoding="utf-8", newline="") as f:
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
    if not PLIK.exists():
        return []

    with PLIK.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))[-limit:]
