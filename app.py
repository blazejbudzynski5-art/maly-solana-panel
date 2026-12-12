#!/usr/bin/env python3
import csv
from telegram_status import get_telegram_status
from network_status import get_network_status
from network_history import zapisz_stan, pobierz_historie
from network_alert import obsluz_alert_sieci
from stanowisko import snapshot, start, wykonanie_dozwolone, zablokuj_wyplate, zlecenie_probne
from zaufanie_ceny import odczyt as odczyt_zaufania
from zdrowie import widok_zdrowia
from raport import odpowiedz_http
from ogonek import odczyt as odczyt_ogonek
from wykres_sol import odczyt as odczyt_wykresu
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def _from_env(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    value = value.strip()
    return value if value else default


def _port_from_env(name, default):
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    port = int(raw.strip())
    if port < 1 or port > 65535:
        raise ValueError(f"{name} poza zakresem 1-65535")
    return port


BASE = Path(_from_env("PANEL_BASE_DIR", "/home/maly/trading-bots/solana-scanner"))
_START_MONO = time.monotonic()


def adres_nasluchu():
    """Local default is 127.0.0.1:8766. PORT selects 0.0.0.0 and that port."""
    raw_port = os.environ.get("PORT")
    if raw_port is not None and raw_port.strip():
        port = int(raw_port.strip())
        if port < 1 or port > 65535:
            raise ValueError("PORT poza zakresem 1-65535")
        return _from_env("PANEL_HOST", "0.0.0.0"), port
    return _from_env("PANEL_HOST", "127.0.0.1"), _port_from_env("PANEL_PORT", 8766)


def widok_health():
    """Wiek cen i czas działania. Bez kluczy, tokenów i wartości ze środowiska."""
    return widok_zdrowia(time.monotonic() - _START_MONO)

SERVICES = {
    "Scanner V2": "solana-v2.service",
    "Monitor V4": "solana-v4.service",
    "Telegram": "solana-telegram.service",
}

def read_csv(filename, limit=100):
    path = BASE / filename
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        return rows[-limit:]
    except (OSError, csv.Error, UnicodeError):
        return []

def service_status(name):
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-active", name],
            capture_output=True, text=True, timeout=5
        )
        return result.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"

def get_data():
    v2 = read_csv("wyniki.csv", 100)
    history = read_csv("monitor_v4_history.csv", 300)
    top10 = [r for r in history if r.get("typ") == "TOP10"]
    latest_scan = max(
        (int(r.get("skan", 0)) for r in top10
         if r.get("skan", "").isdigit()),
        default=0
    )
    ranking = [
        r for r in top10
        if r.get("skan") == str(latest_scan)
    ]
    ranking.sort(key=lambda r: int(r.get("pozycja") or 999))
    events = [r for r in history if r.get("typ") != "TOP10"]
    network = get_network_status()
    network_history = []
    try:
        zapisz_stan(network)
        try:
            obsluz_alert_sieci(network)
        except Exception:
            pass
        network_history = pobierz_historie(20)[::-1]
    except OSError:
        pass
    return {
        "telegram": get_telegram_status(),
        "network": network,
        "network_history": network_history,
        "services": {
            label: service_status(service)
            for label, service in SERVICES.items()
        },
        "v2": v2[-30:],
        "ranking": ranking[:10],
        "events": events[-30:][::-1],
        "latest_scan": latest_scan,
        "v2_time": v2[-1].get("czas_utc", "") if v2 else "",
        "v4_time": ranking[0].get("czas_utc", "") if ranking else "",
        "updated": datetime.now(timezone.utc).isoformat(),
    }

HTML = r"""<!doctype html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<title>MALY SOLANA CONTROL PANEL</title>
<style>
body{margin:0;background:#0b1220;color:#e5edf8;
font:15px Arial,sans-serif}
main{max-width:1200px;margin:auto;padding:24px}
h1{color:#6ee7b7;margin-bottom:4px}
h2{font-size:19px;margin-top:30px}
small,.muted{color:#94a3b8}
.cards{display:grid;grid-template-columns:
repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:24px 0}
.card{background:#172337;border:1px solid #304158;
border-radius:12px;padding:18px;overflow-wrap:anywhere}
.status{font-size:22px;font-weight:bold;margin-top:12px}
.active{color:#4ade80}.inactive{color:#fb7185}
table{width:100%;border-collapse:collapse;min-width:680px}
th,td{text-align:left;padding:10px;border-bottom:1px solid #304158}
th{color:#93c5fd}td{font-size:13px}
.scroll{overflow-x:auto;background:#172337;border-radius:12px}
#strategy-researcher-tabela{min-width:1080px}
#rsi-ema-tabela{min-width:1280px}
#strategy-researcher-tabela-wrap{margin-top:12px;max-width:100%}
#strategy-researcher-komunikat{margin-top:12px}
#strategy-researcher-nakladanie{margin-top:12px}
.pill{display:inline-block;background:#164e3b;color:#86efac;
padding:6px 10px;border-radius:20px}
.cena-duza{font-size:22px;font-weight:bold;margin:8px 0}
.stan-pill{display:inline-block;padding:3px 8px;border-radius:999px;font-size:12px;font-weight:bold}
.stan-swieze,.stan-odniesienie{background:#164e3b;color:#86efac}
.stan-nieswieze,.stan-nieaktualne,.stan-oczekuje{background:#3f3a1a;color:#facc15}
.stan-blad,.stan-niedostepne{background:#3f1d2a;color:#fb7185}
.wykres-svg{width:100%;height:180px;display:block;margin-top:8px}
details.opis-stanowiska{margin:12px 0}
details.opis-stanowiska summary{cursor:pointer;color:#e5edf8}

.net-ok {
  color: #4ade80;
  border-color: #22c55e;
}
.net-warning {
  color: #facc15;
  border-color: #eab308;
}
.net-error {
  color: #fb7185;
  border-color: #ef4444;
}
.wait{color:#facc15}
.wrap{white-space:normal;min-width:280px;max-width:520px}
.zakladki{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}
.zakladki button,.akcja{background:#172337;color:#e5edf8;border:1px solid #304158;
border-radius:999px;padding:8px 14px;cursor:pointer;font:inherit}
.zakladki button.aktywna{background:#164e3b;color:#86efac;border-color:#22c55e}
.porownanie{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:16px;align-items:start}
.kolumna{min-width:0;background:#121c2e;border:1px solid #304158;border-radius:12px;padding:12px;overflow-wrap:anywhere}
.kolumna h3{margin:0 0 8px;font-size:16px}
footer{margin:30px 0;color:#94a3b8}
</style>
</head>
<body>
<main>
<h1>MALY SOLANA</h1>
<div class="muted">CONTROL PANEL • public read-only • no wallet, no orders, no withdrawals</div>
<p class="muted">This public build does not connect a wallet, sign, place orders, or move funds. WYSLANO_ON_CHAIN=nie.</p>
<p><span class="pill">READ-ONLY — DRY_RUN — zapis próbny wyłączony — bez wysyłki na sieć</span></p>
<nav class="zakladki" aria-label="Widoki panelu">
<button type="button" id="zakladka-panel" class="aktywna">Panel</button>
<button type="button" id="zakladka-zaufanie">Czy tej cenie można ufać?</button>
<button type="button" id="zakladka-ogonek">Długi ogon</button>
</nav>
<div id="widok-panel">
<h2>Rynek SOL</h2>
<p class="muted">Pięć źródeł obok siebie. Świeżość Jupitera, Binance, OKX i Krakena to 2,5 s. CoinGecko liczy świeżość własnym interwałem. Przy cenie referencyjnej nie wchodzi do mediany. Wiek liczy się od ostatniej poprawnej ceny. Błąd zostawia tę cenę i pokazuje powód.</p>
<div class="cards" id="rynek"></div>
<h2>Wykres SOL z puli na Solanie</h2>
<p class="muted">Orca SOL/USDC, świece 5 min, cena w USD. Źródło: CoinGecko Onchain. Ostatnia świeca może być jeszcze otwarta. Wykres nie jest zgodą na handel. Pobranie najwyżej raz na 10 minut i nie wchodzi w takt ceny.</p>
<div class="card" id="wykres-sol">Ładowanie wykresu...</div>
<p class="muted" id="wykres-meta"></p>
<p class="muted" id="wykres-atrybucja">Data by Coingecko API</p>
<div class="cards" id="services"></div>
<h2>Scanner V2 — ostatnie tokeny</h2>
<p class="muted" id="v2time"></p>
<div class="scroll"><table>
<thead><tr><th>Token</th><th>Cena USD</th>
<th>Płynność USD</th><th>Wolumen 24h USD</th></tr></thead>
<tbody id="v2"></tbody></table></div>
<h2>Monitor V4 — ranking TOP 10</h2>
<p class="muted" id="v4time"></p>
<div class="scroll"><table>
<thead><tr><th>#</th><th>Para</th><th>DEX</th>
<th>Score</th><th>Płynność USD</th></tr></thead>
<tbody id="ranking"></tbody></table></div>
<h2>Historia zdarzeń V4</h2>
<div class="scroll"><table>
<thead><tr><th>Czas UTC</th><th>Typ</th>
<th>Para</th><th>Zmiana</th></tr></thead>
<tbody id="events"></tbody></table></div>
<h2>Internet i API — diagnostyka</h2>
<div class="card" id="network-status">
  Sprawdzanie internetu, DNS i DexScreener...
</div>
<h2>Historia awarii sieci</h2>
<p class="muted">Zmiany stanu DNS / DexScreener (tylko gdy coś się zmienia)</p>
<div class="scroll"><table>
<thead><tr><th>Czas UTC</th><th>Stan</th>
<th>DNS</th><th>API</th><th>HTTP</th><th>Błąd</th></tr></thead>
<tbody id="network-history"></tbody></table></div>
<h2>Telegram — diagnostyka</h2>
<div class="card" id="telegram-status">Ładowanie statusu Telegram...</div>
<h2>Stanowisko transakcyjne</h2>
<details class="opis-stanowiska"><summary>Jak liczone jest stanowisko</summary>
<p class="muted">Osiem agentów: Radar, Shield, Trigger, Orca, Tripwire, Harvest, Pulse, Conductor. Validator sprawdza poprawność, błędy i świeżość czterech cen do decyzji SOL i podaje powód blokady. Risk Engine spina Shield i Tripwire, więc decyzja nie omija tych kontroli. Sniper wskazuje okazję wyłącznie dla SOL według obecnej strategii — próg luki 0,40%, KUP/SPRZEDAJ, cooldown i limity portfela — i oddaje decyzję tej samej ścieżce Trigger → Conductor → zapis → ExecutionTrader. Nie otwiera drugiej pętli sygnałów, nie dodaje nowej strategii ani automatycznego wyjścia. Quant Candle jest kontekstem (źródło, czas zamknięcia, status, formacja); formacja nie jest zgodą na handel. Ranking Scouta nie uprawnia do handlu innymi tokenami. ExecutionTrader wykonuje zatwierdzone KUP i SPRZEDAJ wyłącznie na portfelu symulacyjnym SOL, bez nowych zapytań HTTP. Portfolio Manager pokazuje gotówkę, ilość SOL, cenę wejścia, wartość pozycji, wynik i koszty. Scout porządkuje kandydatów z ocen już obecnych w panelu: ranking nazwy, mintu, wyniku, płynności, dynamiki, przepływów, hype i werdyktu Shield, bez nowych zapytań HTTP i bez zleceń. Quant Candle analizuje zamknięte świece SOL/USD z publicznego REST OHLC Krakena, interwał 5 minut. To nie są świece puli DEX. Pobranie idzie osobnym połączeniem, najwyżej raz na 60 s, poza porównaniem cen; odświeżenie strony czyta tylko pamięć podręczną. Formacja nie jest gwarancją ruchu ceny ani zgodą na handel. Strategy Researcher bada te zamknięte świece (doji, młot, objęcie) i osobno zgłasza brak historii zsynchronizowanych kwotowań do testu strategii luk. Liczy po aktualizacji świec, poza pętlą 400 ms. Nie składa zleceń, nie zmienia parametrów i nie steruje Sniperem. RSI + EMA200 jest osobnym badaniem tych samych świec: sygnał na zamknięciu, wejście na następnym otwarciu, bez nowego HTTP i bez zmiany Snipera, strategii luk oraz portfela. Świece Krakena nie są testem strategii luk. On-chain Solana pokazuje publiczny odczyt sieci: potwierdzony slot i czas bloku, z jawnym źródłem, wiekiem i ograniczeniami. Kontekst pul SOL pochodzi z już dostępnej pamięci. To kontekst analityczny: bez nowej zgody i bez nowej blokady handlu. Awaria tego odczytu nie blokuje cen ani świec. Radar porównuje cenę SOL z Jupitera z Binance, OKX i Kraken co 400 ms. Próg świeżości tych czterech źródeł zostaje 2,5 s. Zapytania HTTP idą osobno: Jupiter co 2 s, giełdy co 1 s. CoinGecko przy planie Analyst idzie osobnym taktem 1,5 s i wchodzi do mediany tylko jako kolejna cena. Przy COINGECKO_DEMO=1 jest dodatkową ceną referencyjną co 600 s i nie zmienia tego porównania. COINGECKO_INTERWAL_S oraz COINGECKO_REFERENCYJNA=1 ustawiają ten takt i tę rolę także przy bazie Pro. Każda moneta dostaje pięć ocen: luki cenowe, płynność, dynamika, przepływy kupna i sprzedaży oraz hype. Shield sprawdza emisję, blokadę płynności, największych posiadaczy i honeypot.</p>
</details>
<p><span class="pill">MAX 35% KAPITAŁU · POŚLIZG 1,5% · STOP −5% · WYPŁATY ZABLOKOWANE · WYSLANO_ON_CHAIN=nie</span></p>
<div class="cards">
<div class="card" id="validator-karta">Validator: ładowanie kontroli danych SOL.</div>
<div class="card" id="risk-karta">Risk Engine: ładowanie limitów.</div>
<div class="card" id="execution-karta">ExecutionTrader: ładowanie wykonania symulacyjnego.</div>
<div class="card" id="sniper-karta">Sniper: ładowanie okazji SOL.</div>
<div class="card" id="portfel-karta">Portfolio Manager: ładowanie portfela symulacyjnego.</div>
<div class="card" id="scout-karta">Scout: ładowanie rankingu kandydatów.</div>
<div class="card" id="quant-candle-karta">Quant Candle: ładowanie analizy świec Krakena.</div>
<div class="card" id="strategy-researcher-karta">Strategy Researcher: ładowanie badania historii.</div>
<div class="card" id="rsi-ema-karta">RSI + EMA200: ładowanie badania.</div>
<div class="card" id="onchain-solana-karta">On-chain Solana: ładowanie odczytu sieci.</div>
</div>
<div class="cards" id="agenci"></div>
<div class="card" id="werdykt">Ładowanie stanowiska...</div>
<h2>Portfel symulacyjny SOL</h2>
<p class="muted">Osobny portfel DRY_RUN. Kapitał początkowy z PANEL_KAPITAL_USD. ExecutionTrader otwiera jedną pozycję SOL. SPRZEDAJ sprzedaje tylko posiadane SOL i nie otwiera shorta. Zlecenie próbne zostaje w dzienniku i nie zmienia salda. Stan portfela jest poza repozytorium. Wypłaty zablokowane.</p>
<div class="scroll"><table>
<thead><tr>
<th>Gotówka USD</th><th>Ilość SOL</th><th>Cena wejścia</th>
<th>Wartość pozycji</th><th>Niezrealizowany</th><th>Zrealizowany</th><th>Koszty</th>
</tr></thead>
<tbody id="portfel-tabela"></tbody></table></div>
<h2>Cena SOL</h2>
<div class="scroll"><table>
<thead><tr><th>Źródło</th><th>Cena USD</th><th>Luka wobec Jupitera</th><th>Wiek</th><th>Stan</th></tr></thead>
<tbody id="ceny"></tbody></table></div>
<p class="muted" id="coingecko-linia">CoinGecko: kwotowanie SOL z pul DEX na Solanie. Data by Coingecko API</p>
<h2>Quant Candle — świece Kraken SOL/USD</h2>
<p class="muted">Publiczne API Krakena GET /0/public/OHLC, para SOL/USD, interwał 5 minut. To nie są świece puli DEX. Tylko zamknięte świece. Formacja (doji, młot, objęcie) może współistnieć z oznaczeniami star, inside i outside. Gwiazda to geometria z długim górnym knotem, nie deklaracja odwrócenia trendu. Formacja nie jest gwarancją ruchu ceny ani zgodą na handel. DRY_RUN, bez zleceń. Odświeżenie strony czyta wspólną pamięć podręczną.</p>
<div class="card" id="quant-candle-sekcja">Ładowanie analizy świec...</div>
<h2>Strategy Researcher — badanie historii</h2>
<p class="muted">Pierwsza wersja bada formacje Quant Candle na zamkniętych świecach Kraken SOL/USD 5 min, w tym oznaczenia star, inside i outside. To nie jest test strategii luk między Jupiterem a giełdami. Wynik to zmiana ceny brutto po 5, 15 i 30 minutach, nie zysk portfela. Poniżej 20 obserwacji jest mała próba. Odświeżenie strony czyta gotowy wynik. DRY_RUN, bez zleceń, bez sterowania Sniperem.</p>
<div id="strategy-researcher-sekcja">
<div class="card" id="strategy-researcher-opis">Ładowanie badania historii...</div>
<p class="card" id="strategy-researcher-komunikat" hidden></p>
<div class="scroll" id="strategy-researcher-tabela-wrap">
<table id="strategy-researcher-tabela">
<thead><tr>
<th>Formacja / oznaczenie</th>
<th>Horyzont</th>
<th>Liczba obserwacji</th>
<th>Wzrosty / spadki / brak zmiany</th>
<th>Średnia</th>
<th>Mediana</th>
<th>Porównanie z bazą</th>
<th>Mała próba</th>
</tr></thead>
<tbody></tbody>
</table>
</div>
<p class="muted" id="strategy-researcher-nakladanie"></p>
</div>
<h2>RSI + EMA200 — osobne badanie</h2>
<p class="muted">Osobne badanie na już pobranych, zamkniętych świecach Kraken SOL/USD 5 min. Bez nowego HTTP. RSI 14, progi 30/70, cena powyżej EMA200 i EMA wyższa niż 10 świec wcześniej. Wejście po przecięciu RSI ponad 30. Wskaźnik oznacza pozycję po close, a SL/TP sprawdza od następnej świecy w kolejności SL, potem TP, potem RSI. Na świecy wyjścia nie wchodzi ponownie. Badanie wykonania zostawia sygnał na zamknięciu i modeluje zlecenie na następnym otwarciu. SL/TP tego badania są liczone od ceny wykonania. Procentowo jest to 3% i 6%. Domyślne wyjście RSI to powrót poniżej 70. Opcja Wyłączone zostawia tylko SL i TP. Czas sygnału jest zamknięciem świecy, nie jej początkiem. Luka w historii zatrzymuje badanie i nie dostaje statusu policzone. Wskaźnik i badanie wykonania nie są identyczne. Dwa ticki poślizgu przy jawnym ticku 0,01 USD. Luka przez SL albo TP w badaniu wykonania rozlicza się po otwarciu. Świeca, która sięga obu poziomów, wychodzi na SL. Kapitał badawczy 10 000 USD, pozycja 10%, jedna pozycja long, prowizja 0,1% od strony. To nie zmienia Snipera, strategii luk ani portfela ExecutionTrader. DRY_RUN, WYSLANO_ON_CHAIN=nie. Brak transakcji albo brak danych nie oznacza potwierdzonej skuteczności. Dostępne świece, także 720, nie są testem od 2023 roku.</p>
<div id="rsi-ema-sekcja">
<div class="card" id="rsi-ema-opis">Ładowanie badania RSI + EMA200...</div>
<div class="card" id="rsi-ema-wskaznik">Ładowanie stanu wskaźnika...</div>
<p class="muted" id="rsi-ema-rozdzielenie"></p>
<p class="card" id="rsi-ema-komunikat" hidden></p>
<div class="scroll" id="rsi-ema-tabela-wrap">
<table id="rsi-ema-tabela">
<thead><tr>
<th>Wariant</th><th>Sygnał</th><th>Wejście</th><th>SL</th><th>TP</th>
<th>Wyjście</th><th>Powód</th><th>Koszty</th><th>Wynik netto</th>
</tr></thead>
<tbody></tbody>
</table>
</div>
</div>
<h2>On-chain Solana — sieć i pule</h2>
<p class="muted">Publiczny JSON-RPC mainnet-beta: getSlot (commitment confirmed) i getBlockTime. Bez portfela, podpisu i klucza API. Najwyżej dwa żądania na cykl, nie częściej niż co 60 s, z limitem czasu. Brak czasu bloku zostaje brakiem — nie zastępuje go czas pobrania. Wiek liczy się od czasu pobrania. Natywne SOL, mint WSOL i adres puli są osobnymi bytami. Kontekst pul pochodzi z pamięci podręcznej; ten agent nie pobiera zakładki ani CoinGecko. To kontekst analityczny, nie zgoda na handel. DRY_RUN, WYSLANO_ON_CHAIN=nie.</p>
<div class="card" id="onchain-solana-opis">Ładowanie odczytu sieci...</div>
<div class="scroll"><table>
<thead><tr>
<th>Źródło</th><th>Potwierdzenie</th><th>Slot</th><th>Czas bloku</th>
<th>Czas pobrania</th><th>Wiek</th><th>Status</th><th>Powód</th>
</tr></thead>
<tbody id="onchain-siec"></tbody>
</table></div>
<div class="scroll"><table>
<thead><tr>
<th>Rodzaj</th><th>Adres</th><th>Para</th><th>Źródło</th>
<th>Płynność</th><th>Czas danych</th><th>Powód</th>
</tr></thead>
<tbody id="onchain-pule"></tbody>
</table></div>
<p class="muted" id="onchain-regula"></p>
<p class="muted" id="jupiter-budzet">Budżet Jupitera: ładowanie.</p>
<p class="muted" id="pomiar-swiezosci">Pomiar świeżości: ładowanie.</p>
<p class="muted" id="pomiar-przerwy"></p>
<p class="muted" id="diagnostyka-pobrania">Diagnostyka pobierania: ładowanie.</p>
<h2>Ocena monet</h2>
<p class="muted" id="ocena-czas">Pięć wymiarów. Przepływ to nierównowaga kupna i sprzedaży na DEX oraz zmiana sald największych kont między odczytami.</p>
<div class="scroll"><table>
<thead><tr><th>Moneta</th><th>Luki</th><th>Płynność</th><th>Dynamika</th><th>Przepływy</th><th>Hype</th>
<th>Emisja</th><th>LP zablok.</th><th>Największy posiadacz</th><th>Honeypot</th><th>Shield</th></tr></thead>
<tbody id="monety"></tbody></table></div>
<h2>Scout — ranking kandydatów</h2>
<p class="muted" id="scout-opis">Ranking z ocen panelu. Zero zostaje zerem. Brak danych zostaje brakiem. Scout nie składa zleceń i nie zmienia strategii. ExecutionTrader nadal obsługuje wyłącznie SOL.</p>
<div class="scroll"><table>
<thead><tr><th>#</th><th>Nazwa</th><th>Mint</th><th>Wynik</th><th>Uzasadnienie</th>
<th>Płynność</th><th>Dynamika</th><th>Przepływy</th><th>Hype</th>
<th>Shield</th><th>Źródło</th><th>Czas</th></tr></thead>
<tbody id="scout"></tbody></table></div>
<h2>Dziennik uzasadnień</h2>
<p class="muted">Każda zatwierdzona albo odrzucona decyzja ma uzasadnienie. Zlecenie próbne zostaje w dzienniku ze statusem niewysłanym. Wypłata środków jest zablokowana.</p>
<div class="scroll"><table>
<thead><tr><th>Czas UTC</th><th>Moneta</th><th>Akcja</th><th>Udział</th><th>Kwota USD</th>
<th>Poślizg</th><th>Stop</th><th>Status</th><th>Uzasadnienie</th></tr></thead>
<tbody id="dziennik"></tbody></table></div>
<footer id="footer">Ładowanie danych...</footer>
</div>
<div id="widok-zaufanie" hidden>
<h2>Czy tej cenie można ufać?</h2>
<p class="muted">Dwie pule SOL/USDC na Solanie, obok siebie. Orca zostaje odniesieniem, druga jest mniej aktywna. Odczyt idzie na żądanie i zostaje w pamięci podręcznej 15 s. Odświeżanie panelu co 30 sekund i stanowiska co 400 ms zostaje bez zmian.</p>
<p><span class="pill">DRY_RUN — tylko analiza, bez portfela i bez zleceń</span></p>
<p><button type="button" class="akcja" id="zaufanie-pobierz">Pobierz dane pul</button></p>
<p id="zaufanie-wniosek"></p>
<div class="porownanie" id="zaufanie-pule"></div>
<p class="muted" id="zaufanie-czas"></p>
<p class="muted" id="zaufanie-atrybucja">Data by Coingecko API</p>
<p class="muted" id="zaufanie-stan"></p>
</div>
<div id="widok-ogonek" hidden>
<h2>Długi ogon — skaner kontra CoinGecko</h2>
<p class="muted">Tokeny ze skanera dostają cenę DEX, GT Score, mint/freeze i rozkład posiadaczy z CoinGecko. Osobno trending pule Solany pokazują ogon, którego skaner jeszcze nie ma. Werdykt liczy panel, to nie jest pole CoinGecko. Odczyt na żądanie, pamięć 30 s. Takt stanowiska zostaje bez zmian.</p>
<p><span class="pill">DRY_RUN — tylko analiza, bez portfela i bez zleceń</span></p>
<p><span class="pill">WERDYKT PANELU, NIE POLE COINGECKO</span></p>
<p><button type="button" class="akcja" id="ogonek-pobierz">Pobierz ogon</button></p>
<p id="ogonek-wniosek"></p>
<h3>Tokeny skanera</h3>
<div class="scroll"><table>
<thead><tr><th>Token</th><th>Cena skaner</th><th>Cena DEX</th><th>Luka</th><th>GT Score</th>
<th>Mint</th><th>Freeze</th><th>Top 10</th><th>Werdykt panelu</th><th>Shield</th></tr></thead>
<tbody id="ogonek-tokeny"></tbody></table></div>
<h3>Trending pule Solany poza skanerem</h3>
<div class="scroll"><table>
<thead><tr><th>Para</th><th>DEX</th><th>Token</th><th>Cena USD</th><th>Płynność</th>
<th>Wolumen 24 h</th><th>W skanerze</th></tr></thead>
<tbody id="ogonek-trending"></tbody></table></div>
<p class="muted" id="ogonek-czas"></p>
<p class="muted" id="ogonek-atrybucja">Data by Coingecko API</p>
<p class="muted" id="ogonek-stan"></p>
</div>
</main>
<script>
function cell(row,value){
 const td=document.createElement("td");
 td.textContent=value ?? "";
 row.appendChild(td);
}
function cellZrodlo(row,item){
 const td=document.createElement("td");
 td.textContent=item.zrodlo ?? "";
 if(item.zrodlo==="CoinGecko"){
  const dopisek=document.createElement("span");
  dopisek.className="muted";
  dopisek.textContent=" · Data by Coingecko API";
  td.appendChild(dopisek);
 }
 row.appendChild(td);
}
function renderTable(id,rows,keys){
 const body=document.getElementById(id);
 body.replaceChildren();
 for(const item of rows){
  const tr=document.createElement("tr");
  for(const key of keys)cell(tr,item[key]);
  body.appendChild(tr);
 }
 if(!rows.length){
  const tr=document.createElement("tr");
  const td=document.createElement("td");
  td.colSpan=keys.length;
  td.textContent="Brak danych";
  tr.appendChild(td);body.appendChild(tr);
 }
}
async function refresh(){
 try{
  const response=await fetch("/api/data",{cache:"no-store"});
  if(!response.ok)throw new Error("HTTP "+response.status);
  const data=await response.json();
  const cards=document.getElementById("services");
  cards.replaceChildren();
  for(const [name,status] of Object.entries(data.services)){
   const box=document.createElement("div");
   box.className="card";
   const title=document.createElement("strong");
   title.textContent=name;
   const state=document.createElement("div");
   state.className="status "+(status==="active"?"active":"inactive");
   state.textContent=status.toUpperCase();
   box.append(title,state);cards.appendChild(box);
  }
  renderTable("v2",data.v2,
   ["token","cena_usd","plynnosc_usd","wolumen_24h_usd"]);
  renderTable("ranking",data.ranking,
   ["pozycja","para","dex","score","plynnosc_usd"]);
  renderTable("events",data.events,
   ["czas_utc","typ","para","zmiana"]);

  const net = data.network || {};
  const networkBox = document.getElementById("network-status");
  if (networkBox) {
      const ms = Number(net.czas_ms);
    const apiOK = net.api === "OK" && net.dns === "OK";
    const kolor = !apiOK || (net.czas_ms != null && ms > 3000)
      ? "net-error"
      : net.czas_ms != null && ms >= 1000
        ? "net-warning"
        : "net-ok";

    networkBox.classList.remove("net-ok", "net-warning", "net-error");
    networkBox.classList.add(kolor);
  networkBox.textContent =
      "Internet: " + (net.internet || "BRAK DANYCH") +
      " | DNS: " + (net.dns || "BRAK DANYCH") +
      " | DexScreener API: " + (net.api || "BRAK DANYCH") +
      " | HTTP: " + (net.http ?? "brak") +
      " | Czas: " + (net.czas_ms ?? "brak") + " ms" +
      " | Błąd: " + (net.blad || "brak");
  }

  renderTable("network-history", data.network_history || [],
   ["czas_utc","stan","dns","api","http","blad"]);

  const tg = data.telegram || {};
  const telegramBox = document.getElementById("telegram-status");
  if (telegramBox) {
    telegramBox.textContent =
      "Status: " + (tg.status || "BRAK DANYCH") +
      " | Ostatni przebieg: " + (tg.ostatni_przebieg || "brak") +
      " | Wysłane: " + (tg.wyslane ?? 0) +
      " | Błędy: " + (tg.bledy ?? 0) +
      " | Ostrzeżenie: " + (tg.ostatnie_ostrzezenie || "brak");
  }
  function freshness(timestamp){
   if(!timestamp)return "BRAK DANYCH";
   const time=Date.parse(timestamp);
   if(!Number.isFinite(time))return "NIEZNANY CZAS";
   const minutes=(Date.now()-time)/60000;
   if(minutes<0)return "SPRAWDŹ ZEGAR";
   if(minutes<=5)return "🟢 ŚWIEŻE";
   if(minutes<=10)return "🟡 OPÓŹNIONE";
   return "🔴 NIEAKTUALNE";
  }
  document.getElementById("v2time").textContent=
   "Ostatni zapis V2 (UTC): "+(data.v2_time||"brak")+
   " | "+freshness(data.v2_time);
  document.getElementById("v4time").textContent=
   "Skan #"+data.latest_scan+" • "+
   (data.v4_time||"brak danych")+
   " | "+freshness(data.v4_time);
  document.getElementById("footer").textContent=
   "Ostatnie odświeżenie: "+new Date().toLocaleTimeString("pl-PL")+
   " • Automatycznie co 30 sekund";
 }catch(error){
  document.getElementById("footer").textContent=
   "Błąd odczytu: "+error.message;
 }
}
function plNum(value, digits){
 if(value == null || value === "" || Number.isNaN(Number(value))) return "brak";
 return Number(value).toLocaleString("pl-PL", {
  minimumFractionDigits: digits,
  maximumFractionDigits: digits
 });
}
function plPct(fraction){
 if(fraction == null || fraction === "" || Number.isNaN(Number(fraction))) return "brak";
 return plNum(Number(fraction) * 100, 2) + "%";
}
function krotko(adres){
 if(!adres) return "brak";
 const text = String(adres);
 if(text.length < 12) return text;
 return text.slice(0, 4) + "…" + text.slice(-4);
}
function plWymiar(item, pole){
 const stan = item[pole + "_stan"];
 if(stan === "blad") return "błąd";
 if(stan === "brak" || (item[pole] == null && stan !== "zero")) return "brak";
 return plNum(item[pole], 1);
}
function renderKontrole(data){
 const radar = data.radar || {};
 const kontrolaDanych = radar.validator || {};
 const karta = document.getElementById("validator-karta");
 if(karta){
  const kontrola = kontrolaDanych.kontrola || "CZEKA";
  const powod = kontrolaDanych.powod ? " Powód blokady: " + kontrolaDanych.powod + "." : "";
  const prog = kontrolaDanych.prog_s == null ? 2.5 : kontrolaDanych.prog_s;
  karta.textContent = "Validator: " + kontrola + "." + powod
   + " Próg " + plNum(prog, 1) + " s."
   + " Wymagane dodatnie, skończone ceny: Jupiter, Binance, OKX, Kraken."
   + " CoinGecko referencyjne nie blokuje porównania.";
 }
 const risk = data.risk || {};
 const riskKarta = document.getElementById("risk-karta");
 if(riskKarta){
  riskKarta.textContent = "Risk Engine: " + (risk.kontrola || "CZUWA") + ". "
   + (risk.powod || "")
   + " Udział do " + plPct(risk.udzial_max == null ? 0.35 : risk.udzial_max)
   + ", poślizg do " + plPct(risk.poslizg_max == null ? 0.015 : risk.poslizg_max)
   + ", stop-loss " + plPct(risk.stop_loss == null ? -0.05 : risk.stop_loss)
   + ". Wypłaty " + (risk.wyplaty || "ZAKAZANE")
   + ". WYSLANO_ON_CHAIN=" + (risk.wyslano_on_chain || "nie") + ".";
 }
 const execution = data.execution || {};
 const executionKarta = document.getElementById("execution-karta");
 if(executionKarta){
  executionKarta.textContent = "ExecutionTrader: " + (execution.kontrola || "CZEKA") + ". "
   + (execution.powod || "Czeka na zatwierdzoną decyzję KUP albo SPRZEDAJ SOL.")
   + " Bez nowych zapytań HTTP."
   + " Wypłaty " + (execution.wyplaty || "ZAKAZANE")
   + ". WYSLANO_ON_CHAIN=" + (execution.wyslano_on_chain || "nie") + ".";
 }
 const portfel = data.portfel || {};
 const portfelKarta = document.getElementById("portfel-karta");
 if(portfelKarta){
  const koszty = portfel.koszty_skonfigurowane
   ? ("prowizja " + plPct(portfel.prowizja) + ", poślizg " + plPct(portfel.poslizg))
   : "brak konfiguracji kosztów — nowe otwarcia zablokowane";
  portfelKarta.textContent = portfel.blokada
   ? ("Portfolio Manager: BLOKADA. " + (portfel.blad || "Błąd odczytu stanu.")
      + " Saldo nie zostało zresetowane. Wypłaty ZAKAZANE. WYSLANO_ON_CHAIN=nie.")
   : ("Portfolio Manager: gotówka " + plNum(portfel.gotowka_usd, 2) + " USD"
      + ", SOL " + plNum(portfel.ilosc_sol, 6)
      + ", wejście " + plNum(portfel.cena_wejscia, 4)
      + ", wartość " + plNum(portfel.wartosc_pozycji_usd, 2)
      + ", niezrealizowany " + plNum(portfel.wynik_niezrealizowany_usd, 2)
      + ", zrealizowany " + plNum(portfel.wynik_zrealizowany_usd, 2)
      + ", koszty " + plNum(portfel.koszty_usd, 2)
      + ". " + koszty
      + ". Wypłaty " + (portfel.wyplaty || "ZAKAZANE")
      + ". WYSLANO_ON_CHAIN=" + (portfel.wyslano_on_chain || "nie") + ".");
 }
 renderPortfelTabela(portfel);
 renderQuantCandleKarta(data.quant_candle);
 renderStrategyResearcherKarta(data.strategy_researcher);
 renderOnchainSolanaKarta(data.onchain_solana);
 renderSniper(data.sniper);
 const scoutKarta = document.getElementById("scout-karta");
 const scout = data.scout || [];
 if(scoutKarta){
  scoutKarta.textContent = "Scout: ranking " + scout.length + " pozycji z danych panelu. Bez zleceń, bez nowych zapytań HTTP. ExecutionTrader nadal obsługuje wyłącznie SOL.";
 }
}
function etykietaFormacji(formacja){
 if(formacja === "doji") return "doji";
 if(formacja === "mlot") return "młot";
 if(formacja === "objecie_wzrostowe") return "objęcie wzrostowe";
 if(formacja === "objecie_spadkowe") return "objęcie spadkowe";
 if(formacja === "star") return "gwiazda";
 if(formacja === "inside") return "inside";
 if(formacja === "outside") return "outside";
 if(formacja === "brak") return "brak formacji";
 return "brak";
}
function etykietyOznaczen(oznaczenia){
 if(!oznaczenia || !oznaczenia.length) return "brak";
 return oznaczenia.map(etykietaFormacji).join(", ");
}
function etykietaStatusuSwiec(status){
 if(status === "ok") return "ok";
 if(status === "brak_danych") return "brak danych";
 if(status === "blad_pobrania") return "błąd pobrania";
 if(status === "nieaktualne") return "nieaktualne";
 if(status === "bledne_dane") return "błędne dane";
 return status || "brak";
}
function renderQuantCandleKarta(quant){
 const karta = document.getElementById("quant-candle-karta");
 if(!karta) return;
 quant = quant || {};
 const status = etykietaStatusuSwiec(quant.status);
 const formacja = etykietaFormacji(quant.formacja);
 karta.textContent = "Quant Candle: " + status + ". "
  + (quant.powod ? quant.powod + " " : "")
  + "Źródło " + (quant.zrodlo || "Kraken public REST OHLC")
  + ", para " + (quant.para || "SOL/USD")
  + ", interwał " + (quant.interwal || "5 min")
  + ". Formacja: " + formacja
  + ". Oznaczenia: " + etykietyOznaczen(quant.oznaczenia) + ". "
  + "To nie są świece puli DEX. "
  + "Formacja nie jest gwarancją ruchu ceny ani zgodą na handel. "
  + "WYSLANO_ON_CHAIN=" + (quant.wyslano_on_chain || "nie") + ".";
}
function renderSniper(sniper){
 const karta = document.getElementById("sniper-karta");
 if(!karta) return;
 sniper = sniper || {};
 const swiece = sniper.swiece || {};
 const decyzja = sniper.decyzja || {};
 const zapis = sniper.zapis || {};
 const wykonanie = sniper.wykonanie || {};
 const idDecyzji = decyzja.id_decyzji ? " id " + decyzja.id_decyzji : "";
 karta.textContent = "Sniper: " + (sniper.stan || "CZEKA") + ". "
  + (sniper.powod || "Brak okazji SOL.")
  + " Decyzja: " + (decyzja.status || "brak")
  + (decyzja.akcja ? " " + decyzja.akcja : "")
  + idDecyzji
  + ". Zapis: " + (zapis.stan || "BRAK")
  + (zapis.powod ? " (" + zapis.powod + ")" : "")
  + ". Wykonanie: " + (wykonanie.stan || "BRAK")
  + (wykonanie.wykonano ? " (wykonano w symulacji)" : " (nie wykonano)")
  + (wykonanie.powod ? " " + wykonanie.powod : "")
  + ". Quant Candle kontekst: źródło " + (swiece.zrodlo || "brak")
  + ", zamknięcie " + (swiece.czas_zamkniecia_utc || "brak")
  + ", status " + etykietaStatusuSwiec(swiece.status)
  + ", formacja " + etykietaFormacji(swiece.formacja)
  + ". Formacja nie jest zgodą na handel."
  + " Scout nie uprawnia do handlu innymi tokenami."
  + " Tylko SOL. DRY_RUN. WYSLANO_ON_CHAIN=" + (sniper.wyslano_on_chain || "nie") + ".";
}
function renderQuantCandle(quant){
 const box = document.getElementById("quant-candle-sekcja");
 if(!box) return;
 quant = quant || {};
 const ohlcv = quant.ohlcv || {};
 const status = etykietaStatusuSwiec(quant.status);
 const zaMalo = quant.status && quant.status !== "ok";
 const wolumen = ohlcv.volume == null ? "brak" : plNum(ohlcv.volume, 8);
 const linie = [
  "Źródło: " + (quant.zrodlo || "brak") + ". " + (quant.zrodlo_opis || "To nie są świece puli DEX."),
  "Para: " + (quant.para || "SOL/USD") + " (API " + (quant.para_api || "SOLUSD") + ").",
  "Interwał: " + (quant.interwal || "5 min") + ".",
  "Czas zamknięcia ostatniej świecy: " + (quant.czas_zamkniecia_utc || "brak") + ".",
  "Czas pobrania: " + (quant.czas_pobrania_utc || "brak") + ".",
  "Status: " + status + ".",
  "OHLCV: O " + plNum(ohlcv.open, 4)
   + " · H " + plNum(ohlcv.high, 4)
   + " · L " + plNum(ohlcv.low, 4)
   + " · C " + plNum(ohlcv.close, 4)
   + " · V " + wolumen + ".",
  "Formacja: " + etykietaFormacji(quant.formacja) + ".",
  "Oznaczenia: " + etykietyOznaczen(quant.oznaczenia) + ".",
  "Uzasadnienie: " + (quant.uzasadnienie || "brak")
 ];
 if(zaMalo){
  linie.push("Powód niewystarczających danych: " + (quant.powod || "brak szczegółu") + ".");
 }
 linie.push("DRY_RUN. WYSLANO_ON_CHAIN=" + (quant.wyslano_on_chain || "nie") + ". Bez zleceń.");
 box.textContent = linie.join(" ");
}
function etykietaStatusuBadacza(status){
 if(status === "ok") return "ok";
 if(status === "brak_danych") return "brak danych";
 if(status === "blad_pobrania") return "błąd";
 if(status === "nieaktualne") return "nieaktualne";
 if(status === "bledne_dane") return "błąd";
 return status || "brak danych";
}
function komorkaObserwacji(stats){
 const n = stats && stats.obserwacje;
 if(n == null) return "brak";
 if(n === 0) return "0 (brak, nie zero)";
 return String(n);
}
function komorkaKierunkow(stats){
 if(!(stats && stats.obserwacje)) return "brak";
 return plPct(stats.udzial_wzrostow) + " / " + plPct(stats.udzial_spadkow) + " / " + plPct(stats.udzial_bez_zmiany);
}
function komorkaSredniej(stats){
 if(!(stats && stats.obserwacje)) return "brak";
 return plPct(stats.srednia);
}
function komorkaMediany(stats){
 if(!(stats && stats.obserwacje)) return "brak";
 return plPct(stats.mediana);
}
function komorkaPorownania(stats, bazaH){
 if(!(stats && stats.obserwacje)) return "brak";
 const por = stats.porownanie || {};
 const bazaN = por.obserwacje_bazy == null
  ? (bazaH && bazaH.obserwacje != null ? bazaH.obserwacje : "brak")
  : por.obserwacje_bazy;
 return "baza " + bazaN
  + ", Δ średnia " + plPct(por.roznica_srednich)
  + ", Δ mediana " + plPct(por.roznica_median);
}
function komorkaMalejProby(stats){
 const n = stats && stats.obserwacje;
 if(n == null) return "brak";
 if(!n) return "tak (brak zakończonych obserwacji)";
 return stats.mala_proba ? "tak" : "nie";
}
function renderStrategyResearcherKarta(badacz){
 const karta = document.getElementById("strategy-researcher-karta");
 if(!karta) return;
 badacz = badacz || {};
 const status = etykietaStatusuBadacza(badacz.status);
 const luka = (badacz.inwentaryzacja || {}).strategia_luk || {};
 karta.textContent = "Strategy Researcher: " + status + ". "
  + (badacz.powod ? badacz.powod + " " : "")
  + "Źródło " + (badacz.zrodlo || "Kraken public REST OHLC")
  + ", para " + (badacz.para || "SOL/USD")
  + ", interwał " + (badacz.interwal || "5 min")
  + ", świece " + (badacz.liczba_swiec == null ? "brak" : badacz.liczba_swiec)
  + ". To nie jest test strategii luk. "
  + (luka.powod ? "Luka: " + luka.powod + ". " : "")
  + "Zmiana ceny brutto, nie zysk portfela. Bez zleceń, bez sterowania Sniperem. "
  + "WYSLANO_ON_CHAIN=" + (badacz.wyslano_on_chain || "nie") + ".";
}
function renderRsiEma(badanie){
 const karta = document.getElementById("rsi-ema-karta");
 const opis = document.getElementById("rsi-ema-opis");
 const komunikat = document.getElementById("rsi-ema-komunikat");
 const tabela = document.getElementById("rsi-ema-tabela");
 if(!opis || !tabela) return;
 badanie = badanie || {};
 const historia = badanie.historia || {};
 const parametry = badanie.parametry || {};
 const linie = [
  "Badanie: RSI + EMA200. Osobne od Snipera, strategii luk i portfela ExecutionTrader.",
  "Zakres: " + (historia.poczatek_utc || badanie.poczatek_utc || "brak")
   + " — " + (historia.koniec_utc || badanie.koniec_utc || "brak")
   + ", świece " + (historia.liczba_swiec == null ? "brak" : historia.liczba_swiec) + ".",
  historia.uwaga_zakresu || "Dostępne świece nie są testem od 2023 roku.",
  historia.rozgrzewka_opis || "Rozgrzewka wskaźników nie jest jeszcze opisana.",
  badanie.zmiana_wobec_pine || "",
  badanie.obsluga_luk || "",
  "Parametry: RSI " + (parametry.rsi_okres || 14)
   + ", progi " + (parametry.rsi_dol || 30) + "/" + (parametry.rsi_gora || 70)
   + ", EMA " + (parametry.ema_okres || 200)
   + (parametry.ema_rosnaca ? ", EMA rosnąca względem 10 świec." : ", bez warunku rosnącej EMA.")
   + " Wyjście: " + (parametry.opis_wyjscia || parametry.tryb_wyjscia || "brak")
   + ". Opcje: " + ((parametry.opisy_wyjscia || []).join("; ") || "brak")
   + ". SL/TP procentowe " + plPct(parametry.sl_pct == null ? 0.03 : parametry.sl_pct)
   + " i " + plPct(parametry.tp_pct == null ? 0.06 : parametry.tp_pct) + ".",
  "Kapitał " + plNum(parametry.kapital_usd == null ? 10000 : parametry.kapital_usd, 2)
   + " USD, pozycja " + plPct(parametry.udzial_pozycji == null ? 0.1 : parametry.udzial_pozycji)
   + ", prowizja " + plPct(parametry.prowizja_strona == null ? 0.001 : parametry.prowizja_strona)
   + " od strony. Tick " + (parametry.tick_usd == null ? "brak, poślizg nienaliczony" : plNum(parametry.tick_usd, 2) + " USD")
   + ", poślizg " + (parametry["poślizg_ticki"] == null ? 2 : parametry["poślizg_ticki"]) + " ticki.",
  badanie.rozdzielenie_modeli || "Wskaźnik i badanie wykonania nie są identyczne.",
  badanie.uwaga_skutecznosci || "Brak transakcji albo brak danych nie oznacza potwierdzonej skuteczności.",
  "DRY_RUN. WYSLANO_ON_CHAIN=" + (badanie.wyslano_on_chain || "nie") + "."
 ];
 opis.textContent = linie.filter(Boolean).join(" ");
 const odczyt = badanie.odczyt || {};
 const boxWskaznika = document.getElementById("rsi-ema-wskaznik");
 const linieWskaznika = [
  "Odczyt ostatniej zamkniętej świecy: RSI " + plNum(odczyt.rsi, 2)
   + ", EMA " + plNum(odczyt.ema, 2)
   + ", ATR " + plNum(odczyt.atr, 4)
   + ", close " + plNum(odczyt.close, 4) + "."
 ];
 for(const wariant of (badanie.warianty || [])){
  const wskaznik = wariant.wskaznik || {};
  const pozycja = wskaznik.pozycja || {};
  linieWskaznika.push(
   "Wskaźnik " + (wariant.tryb_sl || "")
   + ": stan " + (wskaznik.stan || "brak")
   + ", sygnał ostatniej świecy " + (wskaznik.sygnal || "brak")
   + ", wejście " + plNum(pozycja.cena_wejscia, 4)
   + ", SL " + plNum(wskaznik.sl, 4)
   + ", TP " + plNum(wskaznik.tp, 4) + "."
  );
 }
 if(!((badanie.warianty || []).length)){
  linieWskaznika.push("Wskaźnik: brak umownej pozycji. Sygnał niedostępny przed końcem rozgrzewki.");
 }
 if(boxWskaznika) boxWskaznika.textContent = linieWskaznika.join(" ");
 const rozdzielenie = document.getElementById("rsi-ema-rozdzielenie");
 if(rozdzielenie){
  rozdzielenie.textContent = (badanie.rozdzielenie_modeli || "Wskaźnik i badanie wykonania nie są identyczne.")
   + " Tabela poniżej jest badaniem wykonania, z sygnałem na zamknięciu i zleceniem na następnym otwarciu.";
 }
 const warianty = badanie.warianty || [];
 const podsumowanie = warianty.map(function(wariant){
  const otwarta = wariant.pozycja_otwarta;
  return (wariant.tryb_sl || "wariant")
   + ": transakcje " + (wariant.liczba_transakcji == null ? "brak" : wariant.liczba_transakcji)
   + ", koszty " + plNum(wariant.koszty_usd, 2)
   + ", wynik netto " + plNum(wariant.wynik_netto_usd, 2)
   + ", obsunięcie " + plNum(wariant.obsuniecie_max_usd, 2)
   + " (" + plPct(wariant.obsuniecie_max_pct) + ")"
   + ", gotówka " + plNum(wariant.gotowka_usd, 2)
   + ", wartość portfela " + plNum(wariant.wartosc_portfela_usd, 2)
   + ", pozycja " + (otwarta ? "otwarta od " + (otwarta.czas_wejscia_utc || "brak czasu") + " po " + plNum(otwarta.cena_wejscia, 4) : "brak");
 });
 if(karta){
  const odczytKarty = badanie.odczyt || {};
  karta.textContent = "RSI + EMA200: " + (badanie.status || "brak danych") + ". "
   + "Wskaźnik RSI " + plNum(odczytKarty.rsi, 2)
   + ", EMA " + plNum(odczytKarty.ema, 2)
   + ", ATR " + plNum(odczytKarty.atr, 4) + ". "
   + (podsumowanie.join(" | ") || (badanie.powod || "Brak policzonego badania."))
   + " Wskaźnik i wykonanie nie są identyczne."
   + " DRY_RUN. WYSLANO_ON_CHAIN=" + (badanie.wyslano_on_chain || "nie") + ".";
 }
 if(komunikat){
  const brak = badanie.status === "brak_danych" || badanie.status === "za_krotka_historia" || badanie.status === "bledne_dane" || badanie.status === "luka_w_historii";
  if(brak){
   komunikat.hidden = false;
   komunikat.className = "card " + (badanie.status === "bledne_dane" ? "net-error" : "wait");
   komunikat.textContent = (badanie.powod || "Brak danych badania RSI + EMA200.")
    + " Brak transakcji albo brak danych nie oznacza potwierdzonej skuteczności.";
  }else{
   komunikat.hidden = true;
   komunikat.textContent = "";
  }
 }
 const body = tabela.querySelector("tbody");
 if(!body) return;
 body.replaceChildren();
 for(const wariant of warianty){
  const pozycje = (wariant.transakcje || []).slice();
  if(wariant.pozycja_otwarta) pozycje.push(wariant.pozycja_otwarta);
  if(!pozycje.length){
   const tr = document.createElement("tr");
   const td = document.createElement("td");
   td.colSpan = 9;
   td.textContent = (wariant.tryb_sl || "wariant") + ": brak transakcji. To nie jest potwierdzona skuteczność.";
   tr.appendChild(td);
   body.appendChild(tr);
   continue;
  }
  for(const pozycja of pozycje){
   const tr = document.createElement("tr");
   cell(tr, pozycja.wariant || wariant.tryb_sl || "");
   cell(tr, (pozycja.czas_sygnalu_utc || "brak") + " @ " + plNum(pozycja.cena_sygnalu, 4));
   cell(tr, (pozycja.czas_wejscia_utc || "brak") + " @ " + plNum(pozycja.cena_wejscia, 4));
   cell(tr, plNum(pozycja.sl, 4));
   cell(tr, plNum(pozycja.tp, 4));
   cell(tr, pozycja.otwarta ? "otwarta, wycena " + plNum(pozycja.wycena_close_usd, 4) : (pozycja.czas_wyjscia_utc || "brak") + " @ " + plNum(pozycja.cena_wyjscia, 4));
   cell(tr, pozycja.otwarta ? "pozycja otwarta" : (pozycja.powod_wyjscia || "brak"));
   cell(tr, plNum(pozycja.koszty_usd, 2));
   cell(tr, pozycja.otwarta ? "niezrealizowany " + plNum(pozycja.niezrealizowany_po_koszcie_wejscia_usd, 2) : plNum(pozycja.wynik_netto_usd, 2));
   body.appendChild(tr);
  }
 }
}
function renderStrategyResearcher(badacz){
 const opis = document.getElementById("strategy-researcher-opis");
 const komunikat = document.getElementById("strategy-researcher-komunikat");
 const wrap = document.getElementById("strategy-researcher-tabela-wrap");
 const tabela = document.getElementById("strategy-researcher-tabela");
 const nakladanie = document.getElementById("strategy-researcher-nakladanie");
 if(!opis || !tabela) return;
 badacz = badacz || {};
 const status = etykietaStatusuBadacza(badacz.status);
 const inw = badacz.inwentaryzacja || {};
 const swiece = inw.formacje_swiece || {};
 const luka = inw.strategia_luk || {};
 const linie = [
  "Źródło: " + (badacz.zrodlo || swiece.zrodlo || "brak") + ". " + (badacz.zrodlo_opis || "To nie są świece puli DEX."),
  "Para: " + (badacz.para || "SOL/USD") + ", interwał " + (badacz.interwal || "5 min") + ".",
  "Początek próby: " + (badacz.poczatek_utc || "brak") + ".",
  "Koniec próby: " + (badacz.koniec_utc || "brak") + ".",
  "Liczba świec: " + (badacz.liczba_swiec == null ? "brak" : badacz.liczba_swiec) + ".",
  "Czas analizy: " + (badacz.czas_analizy_utc || "brak") + ".",
  "Status: " + status + ".",
  "Badanie formacji: " + String(swiece.uwaga || "zamknięte świece Kraken SOL/USD 5 min").replace(/\.+$/, "") + ".",
  "Strategia luk: " + String(luka.powod || "brak historii zsynchronizowanych kwotowań").replace(/\.+$/, "") + "."
 ];
 const braki = luka.braki || [];
 if(braki.length){
  linie.push("Konkretny brak: " + braki.join("; ") + ".");
 }
 const ograniczenia = badacz.ograniczenia || [];
 if(ograniczenia.length){
  linie.push("Ograniczenia: " + ograniczenia.join(" "));
 }
 const dry = "DRY_RUN. WYSLANO_ON_CHAIN=" + (badacz.wyslano_on_chain || "nie") + ". Bez zleceń. Nie steruje Sniperem.";
 if(!linie.join(" ").includes("DRY_RUN")){
  linie.push(dry);
 }
 opis.textContent = linie.join(" ");
 let tekstKomunikatu = "";
 if(badacz.status === "brak_danych"){
  tekstKomunikatu = "Brak danych: " + (badacz.powod || "brak zamkniętych świec do badania") + ".";
 }else if(badacz.status === "blad_pobrania"){
  tekstKomunikatu = "Błąd pobrania: " + (badacz.powod || "błąd danych świec") + ".";
 }else if(badacz.status === "bledne_dane"){
  tekstKomunikatu = "Błędne dane: " + (badacz.powod || "błąd danych świec") + ".";
 }else if(badacz.status === "nieaktualne"){
  tekstKomunikatu = "Nieaktualne dane: " + (badacz.powod || "ostatnia świeca jest za stara") + ".";
 }else if(!badacz.status){
  tekstKomunikatu = "Brak danych: brak statusu badania historii.";
 }
 if(komunikat){
  if(tekstKomunikatu){
   komunikat.hidden = false;
   komunikat.className = "card " + ((badacz.status === "blad_pobrania" || badacz.status === "bledne_dane") ? "net-error" : "wait");
   komunikat.textContent = tekstKomunikatu;
  }else{
   komunikat.hidden = true;
   komunikat.textContent = "";
  }
 }
 const brakWynikow = badacz.status === "brak_danych" || badacz.status === "blad_pobrania" || badacz.status === "bledne_dane";
 if(wrap) wrap.hidden = !!brakWynikow;
 const body = tabela.querySelector("tbody");
 if(body){
  body.replaceChildren();
  if(!brakWynikow){
   const formacje = badacz.formacje || {};
   const oznaczenia = badacz.oznaczenia || {};
   const baza = badacz.baza || {};
   const kolejnosc = ["doji", "mlot", "objecie_wzrostowe", "objecie_spadkowe", "star", "inside", "outside"];
   for(const klucz of kolejnosc){
    const pozycja = formacje[klucz] || oznaczenia[klucz] || {};
    const horyzonty = pozycja.horyzonty || {};
    const etykieta = pozycja.etykieta || etykietaFormacji(klucz) || klucz;
    for(const h of ["1", "3", "6"]){
     const stats = horyzonty[h] || {};
     const minuty = stats.horyzont_minuty == null ? (Number(h) * 5) : stats.horyzont_minuty;
     const tr = document.createElement("tr");
     cell(tr, etykieta);
     const slowoHoryzontu = h === "1" ? "świeca" : (h === "3" ? "świece" : "świec");
     cell(tr, h + " " + slowoHoryzontu + " (" + minuty + " min)");
     cell(tr, komorkaObserwacji(stats));
     cell(tr, komorkaKierunkow(stats));
     cell(tr, komorkaSredniej(stats));
     cell(tr, komorkaMediany(stats));
     cell(tr, komorkaPorownania(stats, baza[h]));
     cell(tr, komorkaMalejProby(stats));
     body.appendChild(tr);
    }
   }
  }
 }
 if(nakladanie){
  nakladanie.textContent = badacz.nakladanie || "Formacja i oznaczenia dodatkowe mogą się nakładać. W obrębie danego oznaczenia każdą obserwację liczę najwyżej raz.";
 }
}
function etykietaStatusuOnchain(status){
 if(status === "ok") return "ok";
 if(status === "brak_danych") return "brak danych";
 if(status === "blad_rpc") return "błąd RPC";
 if(status === "nieaktualne") return "nieaktualne";
 return status || "brak danych";
}
function etykietaRodzajuOnchain(rodzaj){
 if(rodzaj === "natywny_sol") return "natywne SOL";
 if(rodzaj === "mint_wsol") return "mint WSOL";
 if(rodzaj === "adres_puli") return "adres puli";
 return rodzaj || "brak";
}
function renderOnchainSolanaKarta(onchain){
 const karta = document.getElementById("onchain-solana-karta");
 if(!karta) return;
 onchain = onchain || {};
 const status = etykietaStatusuOnchain(onchain.status);
 karta.textContent = "On-chain Solana: " + status + ". "
  + (onchain.powod ? onchain.powod + " " : "")
  + "Źródło " + (onchain.zrodlo || "Solana RPC publiczny odczyt")
  + ", potwierdzenie " + (onchain.commitment || "confirmed")
  + ", slot " + (onchain.slot == null ? "brak" : onchain.slot)
  + ", czas bloku " + (onchain.czas_bloku_utc || "brak")
  + ". Kontekst analityczny, bez zgody na handel. "
  + "WYSLANO_ON_CHAIN=" + (onchain.wyslano_on_chain || "nie") + ".";
}
function renderOnchainSolana(onchain){
 const opis = document.getElementById("onchain-solana-opis");
 const siec = document.getElementById("onchain-siec");
 const pule = document.getElementById("onchain-pule");
 const regula = document.getElementById("onchain-regula");
 onchain = onchain || {};
 const status = etykietaStatusuOnchain(onchain.status);
 if(opis){
  const linie = [
   "Źródło: " + (onchain.zrodlo || "brak") + " (" + (onchain.zrodlo_adres || "brak hosta") + ").",
   (onchain.zrodlo_opis || "Publiczny odczyt JSON-RPC."),
   "Potwierdzenie: " + (onchain.commitment || "confirmed") + ".",
   onchain.commitment_uwaga || "",
   "Żądania w cyklu: " + (onchain.zadania_rpc == null ? "brak" : onchain.zadania_rpc)
    + " / " + (onchain.max_zadan_rpc == null ? 2 : onchain.max_zadan_rpc)
    + " (metody: " + ((onchain.metody || []).join(", ") || "brak") + ").",
   "Limit czasu cyklu: " + (onchain.timeout_cyklu_s == null ? "2,2" : onchain.timeout_cyklu_s) + " s, bez ponowień."
  ];
  if(onchain.status === "brak_danych"){
   linie.push("Brak danych: " + (onchain.powod || "jeszcze nie pobrano potwierdzonego slotu") + ".");
  }else if(onchain.status === "blad_rpc"){
   linie.push("Błąd RPC: " + (onchain.powod || "publiczny odczyt nie wrócił") + ".");
  }else if(onchain.status === "nieaktualne"){
   linie.push("Nieaktualne dane: " + (onchain.powod || "wiek od czasu pobrania przekroczył próg") + ".");
  }
  if(!onchain.czas_bloku_utc){
   linie.push("Czas bloku: brak. " + (onchain.powod_czasu_bloku || "nie zastępuję go czasem pobrania") + ".");
  }
  linie.push("DRY_RUN. WYSLANO_ON_CHAIN=" + (onchain.wyslano_on_chain || "nie") + ". Bez zgody na handel i bez nowej blokady.");
  opis.textContent = linie.filter(Boolean).join(" ");
 }
 if(siec){
  siec.replaceChildren();
  const tr = document.createElement("tr");
  const wiek = onchain.wiek_s == null ? "brak" : plNum(onchain.wiek_s, 1) + " s";
  const powod = onchain.status === "ok"
   ? (onchain.powod_czasu_bloku || "")
   : (onchain.powod || onchain.powod_czasu_bloku || "brak szczegółu");
  [
   onchain.zrodlo || "brak",
   onchain.commitment || "brak",
   onchain.slot == null ? "brak" : String(onchain.slot),
   onchain.czas_bloku_utc || "brak",
   onchain.czas_pobrania_utc || "brak",
   wiek,
   status,
   powod || (onchain.status === "ok" ? "dane w progu aktualności" : "brak szczegółu")
  ].forEach(function(wartosc){ cell(tr, wartosc); });
  siec.appendChild(tr);
 }
 if(pule){
  pule.replaceChildren();
  const wiersze = ((onchain.kontekst_pul || {}).wiersze) || [];
  if(!wiersze.length){
   const tr = document.createElement("tr");
   const td = document.createElement("td");
   td.colSpan = 7;
   td.textContent = ((onchain.kontekst_pul || {}).braki || []).join("; ")
    || "brak kontekstu pul w pamięci podręcznej — ten agent nie pobiera pul";
   tr.appendChild(td);
   pule.appendChild(tr);
  }else{
   for(const wiersz of wiersze){
    const tr = document.createElement("tr");
    [
     etykietaRodzajuOnchain(wiersz.rodzaj) + (wiersz.etykieta ? " · " + wiersz.etykieta : ""),
     wiersz.adres || "brak",
     wiersz.para || "brak",
     wiersz.zrodlo || "brak",
     wiersz.plynnosc_usd == null ? "brak" : plNum(wiersz.plynnosc_usd, 2),
     wiersz.czas_danych_utc || "brak",
     wiersz.powod || "brak"
    ].forEach(function(wartosc){ cell(tr, wartosc); });
    pule.appendChild(tr);
   }
  }
 }
 if(regula){
  const braki = ((onchain.kontekst_pul || {}).braki) || [];
  regula.textContent = (onchain.regula_aktualnosci || "")
   + (braki.length ? " Braki pul: " + braki.join("; ") + "." : "")
   + " Natywne SOL, mint WSOL i adres puli są rozdzielone. "
   + "Agent nie ogłasza honeypotu, kontroli holderów ani uprawnień, których te dane nie potwierdzają.";
 }
}
function renderPortfelTabela(portfel){
 const body = document.getElementById("portfel-tabela");
 if(!body) return;
 body.replaceChildren();
 const tr = document.createElement("tr");
 if(portfel && portfel.blokada){
  const td = document.createElement("td");
  td.colSpan = 7;
  td.textContent = portfel.blad || "Błąd odczytu stanu portfela. Wykonanie zablokowane.";
  tr.appendChild(td);
  body.appendChild(tr);
  return;
 }
 cell(tr, plNum(portfel.gotowka_usd, 2));
 cell(tr, plNum(portfel.ilosc_sol, 6));
 cell(tr, plNum(portfel.cena_wejscia, 4));
 cell(tr, plNum(portfel.wartosc_pozycji_usd, 2));
 cell(tr, plNum(portfel.wynik_niezrealizowany_usd, 2));
 cell(tr, plNum(portfel.wynik_zrealizowany_usd, 2));
 cell(tr, plNum(portfel.koszty_usd, 2));
 body.appendChild(tr);
}
function renderAgenci(list){
 const cards = document.getElementById("agenci");
 cards.replaceChildren();
 for(const agent of list || []){
  const box = document.createElement("div");
  box.className = "card";
  const title = document.createElement("strong");
  title.textContent = agent.nazwa || "";
  const state = document.createElement("div");
  const stan = agent.stan || "CZEKA";
  state.className = "status " + (stan === "AKTYWNY" || stan === "SYGNAŁ" ? "active" : stan === "CZEKA" ? "wait" : "inactive");
  state.textContent = stan;
  const text = document.createElement("p");
  text.className = "muted";
  text.textContent = agent.tekst || "";
  box.append(title, state, text);
  cards.appendChild(box);
 }
}
function kodZOpisu(item){
 if(item.stan_kod) return item.stan_kod;
 if(item.referencyjna){
  if(item.blad) return "blad";
  if(item.cena == null) return "niedostepne";
  return "odniesienie";
 }
 if(item.blad) return "blad";
 if(item.cena == null) return "niedostepne";
 return item.swieza ? "swieze" : "nieswieze";
}
function opisStanu(item){
 if(item.stan_opis) return item.stan_opis;
 if(item.referencyjna){
  if(item.blad) return item.blad;
  return item.cena == null ? "niedostępne" : "odniesienie";
 }
 if(item.blad) return item.blad;
 if(item.cena == null) return "niedostępne";
 return item.swieza ? "świeże" : "nieświeże";
}
function pillStanu(kod, opis){
 const span = document.createElement("span");
 span.className = "stan-pill stan-" + (kod || "oczekuje");
 span.textContent = opis || "brak";
 return span;
}
function czasLudzki(iso){
 if(!iso) return "brak czasu";
 const czas = Date.parse(iso);
 if(!Number.isFinite(czas)) return "brak czasu";
 return new Date(czas).toLocaleString("pl-PL", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  timeZone: "UTC"
 }) + " UTC";
}
function wierszJupitera(radar){
 return {
  zrodlo: "Jupiter",
  cena: radar.jupiter,
  luka: null,
  wiek_ms: radar.jupiter_wiek_ms,
  wiek_tekst: radar.jupiter_wiek_tekst,
  stan_kod: radar.jupiter_stan_kod,
  stan_opis: radar.jupiter_stan_opis,
  stan_szczegol: radar.jupiter_stan_szczegol,
  pobrano_utc: radar.jupiter_pobrano_utc,
  swieza: radar.jupiter_swieza,
  blad: radar.jupiter_blad,
  baza: true
 };
}
function kartaZrodla(item, meta){
 const box = document.createElement("div");
 box.className = "card";
 const title = document.createElement("strong");
 title.textContent = item.zrodlo || "";
 const cena = document.createElement("div");
 cena.className = "cena-duza";
 cena.textContent = plNum(item.cena, 4);
 const stan = document.createElement("div");
 stan.append(pillStanu(kodZOpisu(item), opisStanu(item)));
 const info = document.createElement("p");
 info.className = "muted";
 const linie = [
  "Wiek: " + (item.wiek_tekst || (item.wiek_ms == null ? "brak" : item.wiek_ms + " ms"))
 ];
 if(item.baza) linie.push("baza");
 else if(item.luka != null) linie.push("luka " + plPct(item.luka));
 if(item.pobrano_utc) linie.push(czasLudzki(item.pobrano_utc));
 if(item.stan_szczegol) linie.push(item.stan_szczegol);
 if(item.zrodlo === "CoinGecko"){
  const zmiana = !meta || meta.zmiana_24h == null ? "brak" : plNum(meta.zmiana_24h, 2) + "%";
  linie.push("Zmiana 24 h: " + zmiana);
  linie.push("Data by Coingecko API");
 }
 info.textContent = linie.join(" · ");
 box.append(title, cena, stan, info);
 return box;
}
function renderRynek(radar){
 const box = document.getElementById("rynek");
 if(!box) return;
 radar = radar || {};
 const meta = radar.coingecko || {};
 const wiersze = [wierszJupitera(radar)].concat(radar.zrodla || []);
 box.replaceChildren();
 const decyzja = document.createElement("div");
 decyzja.className = "card";
 const tytul = document.createElement("strong");
 tytul.textContent = "Luka Jupitera";
 const liczba = document.createElement("div");
 liczba.className = "cena-duza";
 liczba.textContent = radar.luka == null ? "brak" : plPct(radar.luka);
 const stan = document.createElement("div");
 stan.append(pillStanu(
  radar.swieze ? "swieze" : "nieswieze",
  radar.swieze ? "świeże cztery źródła" : "wstrzymane"
 ));
 const dopisek = document.createElement("p");
 dopisek.className = "muted";
 let powod = radar.powod_wstrzymania || "";
 if(powod.length > 140) powod = powod.slice(0, 139) + "…";
 dopisek.textContent = "Mediana " + (radar.mediana_cex == null ? "brak" : plNum(radar.mediana_cex, 4))
  + " USD." + (powod ? " " + powod : "");
 decyzja.append(tytul, liczba, stan, dopisek);
 box.appendChild(decyzja);
 for(const item of wiersze) box.appendChild(kartaZrodla(item, meta));
}
function svgWykres(swiece){
 const NS = "http://www.w3.org/2000/svg";
 const szerokosc = 640;
 const wysokosc = 180;
 const margines = 8;
 const svg = document.createElementNS(NS, "svg");
 svg.setAttribute("viewBox", "0 0 " + szerokosc + " " + wysokosc);
 svg.setAttribute("class", "wykres-svg");
 svg.setAttribute("role", "img");
 svg.setAttribute("aria-label", "Cena SOL z puli Orca, interwał 5 minut");
 const ceny = swiece.map(function(item){ return Number(item.c); }).filter(function(n){
  return Number.isFinite(n);
 });
 if(ceny.length < 2) return svg;
 const dol = Math.min.apply(null, ceny);
 const gora = Math.max.apply(null, ceny);
 const zakres = gora - dol || 1;
 const punkty = ceny.map(function(cena, indeks){
  const x = margines + (indeks * (szerokosc - 2 * margines)) / (ceny.length - 1);
  const y = margines + (1 - (cena - dol) / zakres) * (wysokosc - 2 * margines);
  return [x, y];
 });
 const tekst = punkty.map(function(punkt){
  return punkt[0].toFixed(1) + "," + punkt[1].toFixed(1);
 }).join(" ");
 const pole = document.createElementNS(NS, "polygon");
 pole.setAttribute(
  "points",
  punkty[0][0].toFixed(1) + "," + (wysokosc - margines) + " " + tekst + " "
   + punkty[punkty.length - 1][0].toFixed(1) + "," + (wysokosc - margines)
 );
 pole.setAttribute("fill", "rgba(110,231,183,0.15)");
 const linia = document.createElementNS(NS, "polyline");
 linia.setAttribute("points", tekst);
 linia.setAttribute("fill", "none");
 linia.setAttribute("stroke", "#6ee7b7");
 linia.setAttribute("stroke-width", "2");
 svg.append(pole, linia);
 return svg;
}
function renderWykres(data){
 const box = document.getElementById("wykres-sol");
 const meta = document.getElementById("wykres-meta");
 const atrybucja = document.getElementById("wykres-atrybucja");
 if(!box) return;
 data = data || {};
 if(atrybucja) atrybucja.textContent = data.atrybucja || "Data by Coingecko API";
 const swiece = data.swiece || [];
 box.replaceChildren();
 if(!swiece.length){
  box.textContent = data.blad === "niedostępne"
   ? "Wykres niedostępny. Brak klucza CoinGecko w środowisku serwera."
   : "Wykres niedostępny. " + (data.blad || "brak świec");
  if(meta) meta.textContent = "";
  return;
 }
 const naglowek = document.createElement("p");
 const zmiana = data.zmiana_okna == null ? "brak" : plPct(data.zmiana_okna);
 naglowek.textContent = "Ostatnie zamknięcie " + plNum(data.ostatnia, 4)
  + " USD · zmiana okna " + zmiana
  + " · zakres " + plNum(data.min_okna, 2) + "–" + plNum(data.max_okna, 2)
  + " · świece " + swiece.length;
 box.appendChild(naglowek);
 box.appendChild(svgWykres(swiece));
 if(meta){
  const zrodlo = data.z_cache ? "Z pamięci podręcznej." : "Nowe pobranie.";
  const uwaga = data.nieaktualne ? " Ostatnie świece, nowe pobranie nie doszło." : "";
  meta.textContent = (data.para || "SOL/USDC") + " · " + (data.dex || "Orca")
   + " · " + (data.interwal || "5 min")
   + " · " + czasLudzki(data.czas_pobrania_utc)
   + ". " + zrodlo + uwaga
   + (data.blad ? " " + data.blad + "." : "");
 }
}
let wykresBusy = false;
async function pobierzWykres(){
 if(wykresBusy) return;
 wykresBusy = true;
 try{
  const response = await fetch("/api/wykres-sol", {cache: "no-store"});
  if(!response.ok) throw new Error("HTTP " + response.status);
  renderWykres(await response.json());
 }catch(error){
  const box = document.getElementById("wykres-sol");
  if(box) box.textContent = "Błąd odczytu wykresu: " + error.message;
 }finally{
  wykresBusy = false;
 }
}
function renderCeny(radar){
 const body = document.getElementById("ceny");
 body.replaceChildren();
 const rows = [wierszJupitera(radar)].concat(radar.zrodla || []);
  if(!radar.jupiter && !(radar.zrodla || []).length){
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 5;
  td.textContent = "Brak kwotowań";
  tr.appendChild(td);
  body.appendChild(tr);
  renderLiniaCoinGecko(radar);
  return;
 }
 for(const item of rows){
  const tr = document.createElement("tr");
  cellZrodlo(tr, item);
  cell(tr, plNum(item.cena, 4));
  cell(tr, item.baza ? "baza" : plPct(item.luka));
  const wiek = document.createElement("td");
  wiek.textContent = item.wiek_tekst || (item.wiek_ms == null ? "brak" : item.wiek_ms + " ms");
  if(item.wiek_ms != null) wiek.title = item.wiek_ms + " ms";
  tr.appendChild(wiek);
  const stanTd = document.createElement("td");
  stanTd.append(pillStanu(kodZOpisu(item), opisStanu(item)));
  if(item.stan_szczegol){
   const dop = document.createElement("div");
   dop.className = "muted";
   dop.textContent = item.stan_szczegol;
   stanTd.appendChild(dop);
  }
  tr.appendChild(stanTd);
  body.appendChild(tr);
 }
 const budzet = radar.jupiter_budzet || {};
 const linia = document.getElementById("jupiter-budzet");
 if(linia){
  const za = budzet.ponowienie_za_s == null ? "brak" : budzet.ponowienie_za_s + " s";
  const kiedy = budzet.ponowienie_utc ? " (" + budzet.ponowienie_utc + " UTC)" : "";
  const reset = budzet.oczekiwanie_reset_s == null ? "brak" : budzet.oczekiwanie_reset_s + " s";
  const bladPobrania = budzet.blad_pobrania ? budzet.blad_pobrania : "brak";
  const wyslanie = budzet.wyslano_utc || "brak";
  const odstep = budzet.odstep_s == null ? "brak" : plNum(budzet.odstep_s, 3) + " s";
  const polaczenie = budzet.polaczenie === "ponowione"
   ? "ponownie użyte"
   : budzet.polaczenie === "nowe" ? "nowe" : "brak";
  const status = budzet.status == null ? "brak" : String(budzet.status);
  const nastepneZa = budzet.nastepne_zadanie_za_s == null
   ? "brak" : budzet.nastepne_zadanie_za_s + " s";
  const nastepneKiedy = budzet.nastepne_zadanie_utc
   ? " (" + budzet.nastepne_zadanie_utc + " UTC)" : "";
  linia.textContent =
   "Jupiter " + (budzet.endpoint || "https://lite-api.jup.ag/price/v3") +
   " · budżet " + (budzet.budzet_na_s ?? 0.5) + "/s, " + (budzet.okno || "5 zapytań na około 10 s") +
   ". Zapytania: " + (budzet.zapytania ?? 0) +
   ". Odpowiedzi 429: " + (budzet.odpowiedzi_429 ?? 0) +
   ". Oczekiwanie na reset okna: " + reset +
   ". Błąd pobrania: " + bladPobrania +
   ". Kolejne ponowienie za " + za + kiedy +
   ". Wysłanie HTTP: " + wyslanie +
   ", odstęp od poprzedniego: " + odstep +
   ", połączenie " + polaczenie +
   ", status " + status +
   ". Nagłówki limitu: " + naglowkiLimitu(budzet.naglowki_limitu) +
   ". Następne żądanie za " + nastepneZa + nastepneKiedy +
   ". Powód czekania: " + (budzet.powod_czekania || "brak") +
   ". Ostatnie poprawne pobranie: " + (budzet.ostatnie_udane_utc || "brak") +
   ". Gdy brak wolnego slotu, czekanie obejmuje x-ratelimit-reset plus " +
   (budzet.zapas_s ?? 1) + " s.";
 }
 renderLiniaCoinGecko(radar);
}
function renderLiniaCoinGecko(radar){
 const linia = document.getElementById("coingecko-linia");
 if(!linia) return;
 const meta = radar.coingecko || {};
 const wiersz = (radar.zrodla || []).find(item => item.zrodlo === "CoinGecko") || {};
 const tryb = meta.tryb || "brak";
 const referencyjna = tryb === "demo" || wiersz.referencyjna;
 const stan = wiersz.stan_opis
  ? (wiersz.stan_szczegol ? wiersz.stan_opis + " (" + wiersz.stan_szczegol + ")" : wiersz.stan_opis)
  : wiersz.blad
    ? wiersz.blad
    : referencyjna
      ? (wiersz.cena == null ? "niedostępne" : "odniesienie")
      : wiersz.swieza
        ? "świeże"
        : (wiersz.cena == null ? "niedostępne" : "nieświeże");
 const ref = meta.odniesienie_usd == null ? "brak" : plNum(meta.odniesienie_usd, 4);
 const zmiana = meta.zmiana_24h == null ? "brak" : plNum(meta.zmiana_24h, 2) + "%";
 const pobranie = meta.czas_pobrania_utc || "brak";
 const aktualizacja = meta.czas_aktualizacji_utc || "API nie podało";
 const handel = meta.czas_ostatniego_handlu_utc || "API nie podało";
 const rola = referencyjna
  ? "cena referencyjna, poza porównaniem czterech źródeł"
  : "onchain SOL (pule DEX Solana)";
 linia.textContent =
  "CoinGecko, " + rola + ", tryb " + tryb +
  ", stan " + stan +
  ". Odniesienie simple/price: " + ref +
  ". Zmiana 24h: " + zmiana +
  ". Czas pobrania: " + pobranie +
  ". Czas aktualizacji simple/price: " + aktualizacja +
  ". Czas ostatniego handlu: " + handel +
  ". Interwał: " + (meta.interwal_s ?? "brak") + " s" +
  ". Żądania HTTP na cykl: " + (meta.zadania_na_cykl ?? "brak") +
  ", w tym ponowienia: " + (meta.ponowienia_na_cykl ?? 0) +
  ". Ostatni cykl: " + (meta.zadania_ostatni_cykl ?? "brak") +
  ", w tym ponowienia: " + (meta.ponowienia_ostatni_cykl ?? "brak") +
  ". Prognoza 31 dni: " + (meta.prognoza_31d ?? "brak") +
  ". Data by Coingecko API";
}
function renderPomiar(pomiar){
 const linia = document.getElementById("pomiar-swiezosci");
 if(!linia) return;
 if(!pomiar || !pomiar.start_utc){
  linia.textContent = "Pomiar świeżości zacznie się przy pierwszym porównaniu cen.";
  return;
 }
 const procent = pomiar.procent_swieze == null ? "brak" : plNum(pomiar.procent_swieze, 1) + "%";
 const najdluzsza = pomiar.przerwy
  ? plNum(pomiar.najdluzsza_s, 1) + " s"
    + (pomiar.najdluzsza_przyczyna ? " — " + pomiar.najdluzsza_przyczyna : "")
  : "brak";
 linia.textContent =
  "Pomiar świeżości od " + pomiar.start_utc + " UTC. Próg " + plNum(pomiar.prog_s, 1) + " s. " +
  "Wszystkie cztery ceny świeże w " + procent + " ocen (" +
  (pomiar.oceny_swieze ?? 0) + " z " + (pomiar.oceny ?? 0) + "). " +
  "Przerwy przez błędne lub nieświeże dane: " + (pomiar.przerwy ?? 0) +
  ", łącznie " + plNum(pomiar.przerwy_czas_s, 1) + " s. " +
  "Najdłuższa: " + najdluzsza + ". " +
  "Brak danych na starcie: " + (pomiar.oceny_start ?? 0) + " ocen, " +
  plNum(pomiar.czas_startu_s, 1) + " s. " +
  "Brak sygnału strategii przy świeżych cenach: " + (pomiar.oceny_bez_sygnalu ?? 0) + " ocen. " +
  "Jupiter: nieświeżość podczas oczekiwania na reset " +
  plNum((pomiar.jupiter || {}).nieswiezosc_reset_s, 1) + " s. Błąd pobrania " +
  plNum((pomiar.jupiter || {}).blad_pobrania_s, 1) + " s. Nakładanie " +
  plNum((pomiar.jupiter || {}).nakladanie_s, 1) + " s. Harmonogram " +
  plNum((pomiar.jupiter || {}).harmonogram_s, 1) + " s. Oczekiwanie na uruchomienie " +
  plNum((pomiar.jupiter || {}).oczekiwanie_uruchomienia_s, 1) + " s. Oczekiwanie na połączenie " +
  plNum((pomiar.jupiter || {}).oczekiwanie_polaczenia_s, 1) + " s. Trwające pobranie " +
  plNum((pomiar.jupiter || {}).trwajace_pobranie_s, 1) + " s. Nieznany stan " +
  plNum((pomiar.jupiter || {}).nieznany_s, 1) + " s. Nakładanie przyczyn " +
  plNum((pomiar.jupiter || {}).nakladanie_przyczyn_s, 1) + " s. " +
  "Utrzymanie blokady liczy pętla 400 ms i nie jest sumą wykonania żądań.";
 const przerwy = document.getElementById("pomiar-przerwy");
 if(przerwy){
  const row = pomiar.rownoczesne || {};
  const zestawy = (row.zestawienia || []).filter(item => (item.utrzymanie_s || 0) > 0 || (item.otwarcia || 0) > 0);
  const zestawTekst = zestawy.length
   ? zestawy.map(item => item.zrodla + " " + plNum(item.utrzymanie_s, 1) + " s").join("; ")
   : "brak";
  przerwy.textContent =
   "Według źródła: " + opisPrzerw(pomiar.wedlug_zrodla, "zrodlo") +
   ". Według przyczyny: " + opisPrzerw(pomiar.wedlug_przyczyny, "przyczyna") +
   ". Utrzymanie to czas blokady, nie suma wykonania żądań. " +
   "Równocześnie błędne źródła: " + plNum(row.bledy_s, 1) + " s (" +
   (row.bledy_otwarcia || 0) + " odcinków). Równocześnie nieświeże: " +
   plNum(row.nieswieze_s, 1) + " s. Zestawienia błędów: " + zestawTekst +
   ". Łączny czas niedostępności nie sumuje przerw, które nachodzą na siebie.";
 }
}
function naglowkiLimitu(mapa){
 const pary = Object.entries(mapa || {});
 if(!pary.length) return "brak";
 return pary.map(function(para){ return para[0] + "=" + para[1]; }).join(", ");
}
function renderDiagnostyka(diag){
 const linia = document.getElementById("diagnostyka-pobrania");
 if(!linia) return;
 if(!diag){
  linia.textContent = "Diagnostyka pobierania: brak prób.";
  return;
 }
 const zrodla = (diag.wedlug_zrodla || []).filter(item => (item.proby || 0) > 0).map(item => {
  const nowe = item.nowe || 0;
  const ponowione = item.ponowione || 0;
  const polaczenia = (nowe || ponowione)
   ? ", połączenia nowe " + nowe + ", ponownie użyte " + ponowione
   : "";
  return item.zrodlo + ": DNS " + plNum(item.dns_s, 4) + " s, TCP " + plNum(item.tcp_s, 4) +
  " s, TLS " + plNum(item.tls_s, 4) + " s, nagłówki " + plNum(item.naglowki_s, 4) +
  " s, body " + plNum(item.body_s, 4) + " s (" + item.proby + " prób)" + polaczenia;
 });
 const bledy = (diag.ostatnie_bledy || []).map(item => {
  const etapZRodzina = wpis =>
   (wpis.rodzina ? wpis.rodzina + " " : "") + (wpis.etap || "brak");
  const wczesniej = (item.wczesniejsze || []).map(poprzedni =>
   etapZRodzina(poprzedni) + (poprzedni.blad ? ": " + poprzedni.blad : "")
  );
  const rodzaj = item.polaczenie === "ponowione"
   ? ", połączenie ponownie użyte"
   : item.polaczenie === "nowe" ? ", połączenie nowe" : "";
  const wyslanie = item.wyslano_utc
   ? ", wysłano " + item.wyslano_utc + ", odstęp " +
     (item.odstep_s == null ? "brak" : plNum(item.odstep_s, 3) + " s")
   : "";
  const przed = item.przed_wyslaniem_s
   ? ", przed wysłaniem " + plNum(item.przed_wyslaniem_s, 3) + " s"
   : "";
  const status = item.status == null ? "" : ", status " + item.status;
  const limity = item.naglowki_limitu && Object.keys(item.naglowki_limitu).length
   ? ", nagłówki " + naglowkiLimitu(item.naglowki_limitu) : "";
  const powod = item.powod_czekania ? ". Powód czekania: " + item.powod_czekania : "";
  return item.zrodlo + ", etap " + etapZRodzina(item) + rodzaj + przed + wyslanie + status +
   ", użyto " + plNum(item.uzyto_s, 3) + " s, zostało " + plNum(item.zostalo_s, 3) + " s" +
   (item.blad ? " — " + item.blad : "") + limity + powod +
   (wczesniej.length ? ". Wcześniej: " + wczesniej.join("; ") : "");
 });
 linia.textContent =
  "Diagnostyka pobierania, " + (diag.proby ?? 0) + " z " + (diag.limit ?? 500) +
  " ostatnich prób. " + (zrodla.length ? zrodla.join("; ") : "brak pomiaru etapów") +
  ". Ostatnie błędy: " + (bledy.length ? bledy.join("; ") : "brak") +
  ". " + opisOdStartu(diag);
}
function opisPrzerw(rows, pole){
 const istotne = (rows || []).filter(item => (item.przerwy || 0) > 0 || (item.czas_s || 0) > 0);
 if(!istotne.length) return "brak";
 return istotne.slice(0, 6).map(item =>
  (item[pole] || "") + ": " + (item.przerwy ?? 0) + " przerw, utrzymanie " +
  plNum(item.utrzymanie_s != null ? item.utrzymanie_s : item.czas_s, 1) + " s"
 ).join("; ");
}
function opisOdStartu(diag){
 const blok = (diag && diag.od_startu) || {};
 const zrodla = (blok.zrodla || []).filter(item => (item.proby || 0) > 0);
 if(!zrodla.length) return "Od startu brak zapisanych prób.";
 const etykietaEtapu = {
  dns: "DNS",
  tcp: "TCP",
  tls: "TLS",
  przed_wyslaniem: "oczekiwanie przed wysłaniem",
  naglowki: "nagłówki",
  body: "body",
  nieznany: "nieznany etap"
 };
 const etykietaRodzaju = {
  timeout: "timeout",
  nieosiagalna: "sieć nieosiągalna",
  rozlaczenie: "zerwanie połączenia",
  odlozone: "odłożenie harmonogramem",
  inny: "inny"
 };
 function pary(wiersze, etykiety){
  return (wiersze || []).filter(item => (item.liczba || 0) > 0).map(item =>
   (etykiety[item.etap || item.rodzaj] || item.etap || item.rodzaj) + " " +
   item.liczba + ", wykonanie " + plNum(item.wykonanie_s, 3) + " s"
  ).join(", ");
 }
 return "Od startu, poza ostatnimi " + (diag.limit ?? 500) + " próbami: " +
  zrodla.map(item => {
   const etapy = pary(item.etapy, etykietaEtapu);
   const rodzaje = pary(item.rodzaje, etykietaRodzaju);
   const sklad = item.skladniki || {};
   const budzet = (sklad.budzet_s || 0) > 0
    ? ". Budżet: DNS " + plNum(sklad.dns_s, 3) +
      " s, TCP " + plNum(sklad.tcp_s, 3) +
      " s, TLS " + plNum(sklad.tls_s, 3) +
      " s, przed wysłaniem " + plNum(sklad.przed_wyslaniem_s, 3) +
      " s, zostało na odpowiedź " + plNum(sklad.zostalo_na_odpowiedz_s, 3) + " s"
    : "";
   return item.zrodlo + ": " + item.proby + " prób, błędy " + (item.bledy || 0) +
    ", wykonanie błędów " + plNum(item.wykonanie_bledow_s, 3) + " s" +
    (etapy ? ". Etapy: " + etapy : "") +
    (rodzaje ? ". Rodzaje: " + rodzaje : "") + budzet;
  }).join("; ") + ".";
}
function renderMonety(rows){
 const body = document.getElementById("monety");
 body.replaceChildren();
 if(!rows || !rows.length){
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 11;
  td.textContent = "Shield jeszcze liczy pierwszą ocenę albo skaner nie ma listy monet.";
  tr.appendChild(td);
  body.appendChild(tr);
  return;
 }
 for(const item of rows){
  const tr = document.createElement("tr");
  const w = item.wymiary || {};
  const s = item.shield || {};
  const top = (s.top || [])[0] || {};
  const posiadacz = top.udzial == null
   ? "brak"
   : plPct(top.udzial) + " · " + krotko(top.wlasciciel || top.konto);
  cell(tr, item.nazwa);
  cell(tr, plNum(w.luki, 0));
  cell(tr, plNum(w.plynnosc, 0));
  cell(tr, plNum(w.dynamika, 0));
  cell(tr, plNum(w.przeplywy, 0));
  cell(tr, plNum(w.hype, 0));
  cell(tr, s.emisja || "brak");
  cell(tr, s.lp_opis || (s.lp_zablokowana_pct == null ? "brak" : plNum(s.lp_zablokowana_pct, 1) + "%"));
  const posiadaczBazowy = item.bazowy && top.udzial == null ? "nie dotyczy" : posiadacz;
  cell(tr, posiadaczBazowy);
  cell(tr, s.honeypot ? "TAK" : "nie");
  cell(tr, s.werdykt || "brak");
  body.appendChild(tr);
 }
}
function renderScout(rows){
 const body = document.getElementById("scout");
 if(!body) return;
 body.replaceChildren();
 if(!rows || !rows.length){
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 12;
  td.textContent = "Scout nie ma jeszcze ocenionych monet w panelu. Nie woła HTTP i nie składa zleceń.";
  tr.appendChild(td);
  body.appendChild(tr);
  return;
 }
 for(const item of rows){
  const tr = document.createElement("tr");
  cell(tr, item.pozycja);
  cell(tr, item.nazwa || "brak");
  cell(tr, item.mint || "brak");
  cell(tr, plWymiar(item, "wynik"));
  const td = document.createElement("td");
  td.className = "wrap";
  td.textContent = item.uzasadnienie || "";
  tr.appendChild(td);
  cell(tr, plWymiar(item, "plynnosc"));
  cell(tr, plWymiar(item, "dynamika"));
  cell(tr, plWymiar(item, "przeplywy"));
  cell(tr, plWymiar(item, "hype"));
  cell(tr, item.shield || "brak");
  cell(tr, item.zrodlo || "brak");
  cell(tr, item.czas_utc || "brak");
  body.appendChild(tr);
 }
}
function renderDziennik(rows){
 const body = document.getElementById("dziennik");
 body.replaceChildren();
 if(!rows || !rows.length){
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 9;
  td.textContent = "Brak decyzji. Luka SOL poniżej progu albo monety nie dają sygnału.";
  tr.appendChild(td);
  body.appendChild(tr);
  return;
 }
 for(const item of rows){
  const tr = document.createElement("tr");
  cell(tr, item.czas_utc);
  cell(tr, item.moneta);
  cell(tr, item.akcja);
  cell(tr, plPct(item.udzial_kapitalu));
  cell(tr, plNum(item.kwota_usd, 2));
  cell(tr, item.poslizg_max === "" || item.poslizg_max == null ? "—" : plPct(item.poslizg_max));
  cell(tr, item.stop_loss === "" || item.stop_loss == null ? "—" : plPct(item.stop_loss));
  cell(tr, item.status);
  const td = document.createElement("td");
  td.className = "wrap";
  td.textContent = item.uzasadnienie || "";
  tr.appendChild(td);
  body.appendChild(tr);
 }
}
let deskBusy = false;
async function refreshDesk(){
 if(deskBusy) return;
 deskBusy = true;
 try{
  const response = await fetch("/api/stanowisko", {cache: "no-store"});
  if(!response.ok) throw new Error("HTTP " + response.status);
  const data = await response.json();
  renderAgenci(data.agenci);
  renderKontrole(data);
  renderQuantCandle(data.quant_candle);
  renderStrategyResearcher(data.strategy_researcher);
  renderRsiEma(data.rsi_ema);
  renderOnchainSolana(data.onchain_solana);
  renderRynek(data.radar || {});
  renderCeny(data.radar || {});
  renderPomiar(data.pomiar_swiezosci);
  renderDiagnostyka(data.diagnostyka_pobrania);
  renderMonety(data.monety);
  renderScout(data.scout);
  renderDziennik(data.dziennik);
  const limity = data.limity || {};
  const box = document.getElementById("werdykt");
  box.textContent =
   (data.werdykt || "brak werdyktu") +
   " | cykl " + (data.cykl ?? 0) +
   " | porównanie " + (data.interwal_ms ?? 400) + " ms" +
   " | giełdy " + (data.pobranie_co_ms ?? "brak") + " ms" +
   " | Jupiter " + (data.jupiter_co_ms ?? "brak") + " ms" +
   " | CoinGecko " + (data.coingecko_co_ms ?? "brak") + " ms" +
   " | świece " + (data.swiece_co_ms ?? "brak") + " ms" +
   " | on-chain " + (data.onchain_co_ms ?? "brak") + " ms" +
   " | takt " + (data.cykl_ms ?? "brak") + " ms" +
   " | kapitał " + plNum(data.kapital_usd, 2) + " USD" +
   " | wypłaty " + (limity.wyplaty || "ZAKAZANE") +
   " | WYSLANO_ON_CHAIN=" + (limity.wyslano_on_chain || "nie");
  const ocena = document.getElementById("ocena-czas");
  ocena.textContent =
   "Ostatnia ocena monet: " + (data.ostatnia_ocena || "jeszcze trwa") +
   (data.blad_oceny ? " | błąd: " + data.blad_oceny : "") +
   ". Pięć wymiarów. Przepływ to nierównowaga kupna i sprzedaży na DEX oraz zmiana sald największych kont między odczytami.";
 }catch(error){
  document.getElementById("werdykt").textContent = "Błąd stanowiska: " + error.message;
 }finally{
  deskBusy = false;
 }
}
function pokazZakladke(ktora){
 document.getElementById("widok-panel").hidden = ktora !== "panel";
 document.getElementById("widok-zaufanie").hidden = ktora !== "zaufanie";
 document.getElementById("widok-ogonek").hidden = ktora !== "ogonek";
 document.getElementById("zakladka-panel").classList.toggle("aktywna", ktora === "panel");
 document.getElementById("zakladka-zaufanie").classList.toggle("aktywna", ktora === "zaufanie");
 document.getElementById("zakladka-ogonek").classList.toggle("aktywna", ktora === "ogonek");
 if(ktora === "zaufanie") pobierzZaufanie();
 if(ktora === "ogonek") pobierzOgonek();
}
function kartaZaufania(tytul, wartosc){
 const box = document.createElement("div");
 box.className = "card";
 const title = document.createElement("strong");
 title.textContent = tytul;
 const state = document.createElement("div");
 state.className = "status";
 state.textContent = wartosc;
 box.append(title, state);
 return box;
}
function tekstTransakcji(data){
 if(!data || data.transakcje_24h_stan === "brak" || data.transakcje_24h == null){
  return "brak danych";
 }
 if(data.transakcje_24h_stan === "zero" || Number(data.transakcje_24h) === 0){
  return "0";
 }
 return plNum(data.transakcje_24h, 0);
}
function stanTransakcji(data){
 if(!data || data.transakcje_24h_stan === "brak" || data.transakcje_24h == null) return "brak danych";
 if(data.transakcje_24h_stan === "zero" || Number(data.transakcje_24h) === 0) return "zero";
 return tekstTransakcji(data);
}
function kolumnaPuli(pula){
 const kolumna = document.createElement("section");
 kolumna.className = "kolumna";
 const naglowek = document.createElement("h3");
 naglowek.textContent = (pula.etykieta || "Pula") + " · " + (pula.dex || "DEX");
 const opis = document.createElement("p");
 opis.className = "muted";
 opis.textContent =
  (pula.para || "SOL/USDC") + " na " + (pula.siec || "solana") +
  ". Adres puli: " + (pula.adres_puli || "brak") +
  ". Rodzaj: " + (pula.rodzaj || "pool") +
  ". Token SOL: " + (pula.token_sol || "brak") +
  ". Token USDC: " + (pula.token_usdc || "brak") + ".";
 const karty = document.createElement("div");
 karty.className = "cards";
 karty.append(
  kartaZaufania("Cena SOL USD", pula.cena_sol_usd == null ? "brak danych" : plNum(pula.cena_sol_usd, 4)),
  kartaZaufania("Płynność USD", pula.plynnosc_usd == null ? "brak danych" : plNum(pula.plynnosc_usd, 2)),
  kartaZaufania("Wolumen 24 h USD", pula.wolumen_24h_usd == null ? "brak danych" : plNum(pula.wolumen_24h_usd, 2)),
  kartaZaufania("Transakcje 24 h", tekstTransakcji(pula))
 );
 const transakcje = document.createElement("p");
 transakcje.className = "muted";
 transakcje.textContent = "Transakcje 24 h: " + stanTransakcji(pula) + ".";
 const czas = document.createElement("p");
 czas.className = "muted";
 czas.textContent = "Czas pobrania: " + (pula.czas_pobrania_utc || "brak") + ".";
 kolumna.append(naglowek, opis, karty, transakcje, czas);
 if(pula.blad){
  const blad = document.createElement("p");
  blad.textContent = pula.blad;
  kolumna.append(blad);
 }
 return kolumna;
}
function renderZaufanie(data){
 const pule = data.pule || [];
 document.getElementById("zaufanie-wniosek").textContent = data.wniosek || "";
 const box = document.getElementById("zaufanie-pule");
 box.replaceChildren();
 for(const pula of pule) box.append(kolumnaPuli(pula));
 const zrodlo = data.z_cache
  ? " Z pamięci podręcznej (" + (data.pamiec_s ?? 15) + " s)."
  : " Pobranie na żądanie.";
 document.getElementById("zaufanie-czas").textContent =
  "Czas pobrania: " + (data.czas_pobrania_utc || "brak") + "." + zrodlo;
 document.getElementById("zaufanie-atrybucja").textContent = data.atrybucja || "Data by Coingecko API";
 const stan = document.getElementById("zaufanie-stan");
 const niedostepne = pule.length && pule.every(pula => pula.blad === "niedostępne");
 if(niedostepne){
  stan.textContent = "CoinGecko niedostępne. Klucz zostaje tylko w zmiennej środowiska.";
 }else{
  stan.textContent = "Odczyt zakończony. DRY_RUN, wysłano on-chain: " + (data.wyslano_on_chain || "nie") + ".";
 }
}
let zaufanieBusy = false;
async function pobierzZaufanie(){
 if(zaufanieBusy) return;
 zaufanieBusy = true;
 const stan = document.getElementById("zaufanie-stan");
 if(stan) stan.textContent = "Pobieranie puli...";
 try{
  const response = await fetch("/api/zaufanie-ceny", {cache: "no-store"});
  if(!response.ok) throw new Error("HTTP " + response.status);
  renderZaufanie(await response.json());
 }catch(error){
  if(stan) stan.textContent = "Błąd odczytu: " + error.message;
 }finally{
  zaufanieBusy = false;
 }
}
function mintFreeze(aktywny){
 if(aktywny === true) return "aktywny";
 if(aktywny === false) return "brak";
 return "brak danych";
}
function renderOgonek(data){
 document.getElementById("ogonek-wniosek").textContent = data.wniosek || "";
 const body = document.getElementById("ogonek-tokeny");
 body.replaceChildren();
 const tokeny = data.tokeny || [];
 if(!tokeny.length){
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 10;
  td.textContent = "Brak tokenów skanera. SOL zostaje odniesieniem.";
  tr.appendChild(td);
  body.appendChild(tr);
 }else{
  for(const item of tokeny){
   const tr = document.createElement("tr");
   cell(tr, (item.symbol || item.nazwa || "") + (item.bazowy ? " · odniesienie" : ""));
   cell(tr, item.cena_skaner_usd == null ? "brak" : plNum(item.cena_skaner_usd, 6));
   cell(tr, item.cena_onchain_usd == null ? "brak" : plNum(item.cena_onchain_usd, 6));
   cell(tr, item.luka == null ? "brak" : plPct(item.luka));
   cell(tr, item.gt_score == null ? "brak" : plNum(item.gt_score, 1));
   cell(tr, mintFreeze(item.mint_aktywny));
   cell(tr, mintFreeze(item.freeze_aktywny));
   cell(tr, item.top10_pct == null ? "brak" : plNum(item.top10_pct, 1) + "%");
   const werdykt = document.createElement("td");
   werdykt.textContent = (item.werdykt || "NIEZNANY") + (item.powody && item.powody.length ? " · " + item.powody.join("; ") : "");
   tr.appendChild(werdykt);
   cell(tr, item.porownanie_shield || "brak Shield");
   body.appendChild(tr);
  }
 }
 const trend = document.getElementById("ogonek-trending");
 trend.replaceChildren();
 const pule = data.trending || [];
 if(!pule.length){
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 7;
  td.textContent = "Brak trending pul albo CoinGecko niedostępne.";
  tr.appendChild(td);
  trend.appendChild(tr);
 }else{
  for(const pula of pule){
   const tr = document.createElement("tr");
   cell(tr, pula.para || "");
   cell(tr, pula.dex || "brak");
   cell(tr, pula.symbol || pula.nazwa || krotko(pula.mint));
   cell(tr, pula.cena_usd == null ? "brak" : plNum(pula.cena_usd, 6));
   cell(tr, pula.plynnosc_usd == null ? "brak" : plNum(pula.plynnosc_usd, 2));
   cell(tr, pula.wolumen_24h_usd == null ? "brak" : plNum(pula.wolumen_24h_usd, 2));
   cell(tr, pula.w_skanerze ? "tak" : "nie");
   trend.appendChild(tr);
  }
 }
 const zrodlo = data.z_cache
  ? " Z pamięci podręcznej (" + (data.pamiec_s ?? 30) + " s)."
  : " Pobranie na żądanie.";
 document.getElementById("ogonek-czas").textContent =
  "Czas pobrania: " + (data.czas_pobrania_utc || "brak") + "." + zrodlo;
 document.getElementById("ogonek-atrybucja").textContent =
  data.opis_werdyktu || data.atrybucja || "Data by Coingecko API";
 const stan = document.getElementById("ogonek-stan");
 const niedostepne = tokeny.length && tokeny.every(item => item.blad === "niedostępne");
 if(niedostepne){
  stan.textContent = "CoinGecko niedostępne. Klucz zostaje tylko w zmiennej środowiska.";
 }else{
  stan.textContent = "Odczyt zakończony. DRY_RUN, wysłano on-chain: " + (data.wyslano_on_chain || "nie") + ".";
 }
}
let ogonekBusy = false;
async function pobierzOgonek(){
 if(ogonekBusy) return;
 ogonekBusy = true;
 const stan = document.getElementById("ogonek-stan");
 if(stan) stan.textContent = "Pobieranie ogona...";
 try{
  const response = await fetch("/api/ogonek", {cache: "no-store"});
  if(!response.ok) throw new Error("HTTP " + response.status);
  renderOgonek(await response.json());
 }catch(error){
  if(stan) stan.textContent = "Błąd odczytu: " + error.message;
 }finally{
  ogonekBusy = false;
 }
}
document.getElementById("zakladka-panel").addEventListener("click", function(){ pokazZakladke("panel"); });
document.getElementById("zakladka-zaufanie").addEventListener("click", function(){ pokazZakladke("zaufanie"); });
document.getElementById("zakladka-ogonek").addEventListener("click", function(){ pokazZakladke("ogonek"); });
document.getElementById("zaufanie-pobierz").addEventListener("click", function(){ pobierzZaufanie(); });
document.getElementById("ogonek-pobierz").addEventListener("click", function(){ pobierzOgonek(); });
refresh();
setInterval(refresh,30000);
pobierzWykres();
setInterval(pobierzWykres,30000);
refreshDesk();
setInterval(refreshDesk,400);
</script>
</body></html>"""

class Handler(BaseHTTPRequestHandler):
    def _write(self, code, body, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        czesci = urlsplit(self.path)
        path = czesci.path
        if path == "/":
            self._write(200, HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/health":
            body = json.dumps(widok_health(), ensure_ascii=False).encode("utf-8")
            self._write(200, body, "application/json; charset=utf-8")
        elif path == "/raport":
            kod, typ, tresc = odpowiedz_http(czesci.query)
            self._write(kod, tresc.encode("utf-8"), typ)
        elif path == "/api/data":
            body = json.dumps(get_data(), ensure_ascii=False).encode("utf-8")
            self._write(200, body, "application/json; charset=utf-8")
        elif path == "/api/stanowisko":
            body = json.dumps(snapshot(), ensure_ascii=False).encode("utf-8")
            self._write(200, body, "application/json; charset=utf-8")
        elif path == "/api/zaufanie-ceny":
            body = json.dumps(odczyt_zaufania(), ensure_ascii=False).encode("utf-8")
            self._write(200, body, "application/json; charset=utf-8")
        elif path == "/api/ogonek":
            body = json.dumps(odczyt_ogonek(), ensure_ascii=False).encode("utf-8")
            self._write(200, body, "application/json; charset=utf-8")
        elif path == "/api/wykres-sol":
            body = json.dumps(odczyt_wykresu(), ensure_ascii=False).encode("utf-8")
            self._write(200, body, "application/json; charset=utf-8")
        else:
            self.send_error(404)

    def _czytaj_json(self):
        raw_length = self.headers.get("Content-Length")
        if not raw_length or not raw_length.isdigit():
            return {}
        length = min(int(raw_length), 4096)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            dane = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            return {}
        return dane if isinstance(dane, dict) else {}

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/").lower()
        dane = self._czytaj_json()
        if not wykonanie_dozwolone():
            body = json.dumps(
                {
                    "status": "ODCZYT",
                    "wyslano_on_chain": "nie",
                    "wyplaty": "ZAKAZANE",
                    "powod": (
                        "Public read-only mode. Order, withdraw, transfer, "
                        "and simulated execution endpoints are disabled."
                    ),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self._write(403, body, "application/json; charset=utf-8")
            return
        if path == "/api/zlecenie-probne":
            akcja = str(dane.get("akcja") or "KUP")
            if akcja.strip().upper() in ("WYPLATA", "WYPŁATA", "WITHDRAW", "TRANSFER", "PRZELEW"):
                wiersz = zablokuj_wyplate(path)
                body = json.dumps(wiersz, ensure_ascii=False).encode("utf-8")
                self._write(403, body, "application/json; charset=utf-8")
                return
            udzial = dane.get("udzial", 0.05)
            wiersz = zlecenie_probne(akcja=akcja, udzial=udzial)
            body = json.dumps(wiersz, ensure_ascii=False).encode("utf-8")
            self._write(200, body, "application/json; charset=utf-8")
            return
        if any(fragment in path for fragment in ("wyplat", "withdraw", "transfer", "przelew")):
            wiersz = zablokuj_wyplate(path or "POST")
            body = json.dumps(wiersz, ensure_ascii=False).encode("utf-8")
            self._write(403, body, "application/json; charset=utf-8")
            return
        self.send_error(404)

def _laduj_plik_env(sciezka: Path) -> None:
    """Uzupełnia brakujące zmienne z pliku .env. Nie wypisuje wartości."""
    if not sciezka.is_file():
        return
    try:
        tekst = sciezka.read_text(encoding="utf-8")
    except OSError:
        return
    for linia in tekst.splitlines():
        linia = linia.strip()
        if not linia or linia.startswith("#") or "=" not in linia:
            continue
        klucz, _, wartosc = linia.partition("=")
        klucz = klucz.strip()
        if not klucz or klucz in os.environ:
            continue
        wartosc = wartosc.strip()
        if len(wartosc) >= 2 and wartosc[0] == wartosc[-1] and wartosc[0] in {'"', "'"}:
            wartosc = wartosc[1:-1]
        os.environ[klucz] = wartosc


if __name__ == "__main__":
    _laduj_plik_env(Path(__file__).resolve().parent / ".env")
    start()
    HOST, PORT = adres_nasluchu()
    print(f"MALY SOLANA PANEL: http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


