# Panel MALY SOLANA

Lokalny panel WWW statusu sieci skanera Solana: status usług, historia i alerty.

## Wymagania

- Python 3.10 lub nowszy
- wyłącznie biblioteka standardowa (bez dodatkowych pakietów)

## Uruchomienie

```bash
python3 app.py
```

Panel otwiera się pod adresem http://127.0.0.1:8766.

## Stanowisko transakcyjne

Osiem agentów (Radar, Shield, Trigger, Orca, Tripwire, Harvest, Pulse, Conductor) porównuje cenę SOL z Jupitera z Binance, OKX i Krakenem co 400 ms. Monety ze skanera są oceniane w pięciu wymiarach: luki, płynność, dynamika, przepływy i hype. Shield sprawdza emisję, blokadę płynności, największych posiadaczy i oznaki honeypotu.

Tripwire przepuszcza wyłącznie decyzje KUP albo SPRZEDAJ: maksymalnie 35% kapitału, poślizg 1,5%, stop-loss −5%. Harvest zapisuje uzasadnienie w dzienniku. Wypłata środków jest zablokowana, a panel nie podpisuje transakcji on-chain.

## Dane na laptopie

- katalog danych skanera: `/home/maly/trading-bots/solana-scanner`
- status usług: `systemctl --user`
- logi usług: `journalctl --user`
- lokalna historia awarii sieci i stan alertu: `~/maly-solana-panel/historia/`

## Telegram

Plik `telegram.env` z tokenem Telegrama zostaje poza repozytorium i nie wolno go commitować. Domyślna ścieżka na laptopie: `/home/maly/trading-bots/solana-scanner/telegram.env`.

## Zmienne środowiskowe

Gdy zmienne nie są ustawione (albo są puste), panel używa dotychczasowych wartości.

| Zmienna | Domyślnie | Znaczenie |
| --- | --- | --- |
| `PANEL_HOST` | `127.0.0.1` | Adres nasłuchu panelu |
| `PANEL_PORT` | `8766` | Port nasłuchu panelu |
| `PANEL_BASE_DIR` | `/home/maly/trading-bots/solana-scanner` | Katalog danych skanera (pliki CSV) |
| `PANEL_TELEGRAM_ENV` | `/home/maly/trading-bots/solana-scanner/telegram.env` | Ścieżka do pliku `telegram.env` |
| `PANEL_KAPITAL_USD` | `1000` | Kapitał, od którego liczony jest udział decyzji (nie saldo portfela) |
| `PANEL_DZIENNIK` | `~/maly-solana-panel/historia/uzasadnienia.csv` | Dziennik uzasadnień decyzji |
