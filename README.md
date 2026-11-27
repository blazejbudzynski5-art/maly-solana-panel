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
