# Panel MALY SOLANA

Lokalny panel WWW statusu sieci skanera Solana: status usług, historia i alerty.

## Wymagania

- Python 3.10 lub nowszy
- wyłącznie biblioteka standardowa (bez dodatkowych pakietów)

## How Coingecko API is used

Panel czyta CoinGecko tylko do odczytu. Główne zapytanie to cena SOL z pul DEX na Solanie:

`GET /onchain/simple/networks/solana/token_price/So11111111111111111111111111111111111111112?include_24hr_price_change=true`

Drugie, opcjonalne zapytanie to odniesienie `GET /simple/price?ids=solana&vs_currencies=usd&include_last_updated_at=true`. Ta liczba nie zastępuje ceny z pul i nie wchodzi do mediany jako drugie SOL.

Bazę Pro `https://pro-api.coingecko.com/api/v3` i nagłówek `x-cg-pro-api-key` wybiera `COINGECKO_DEMO=0` oraz brak tej zmiennej. W panelu ten tryb nazywa się analyst. Przy `COINGECKO_DEMO=1` panel przełącza się na `https://api.coingecko.com/api/v3` i nagłówek `x-cg-demo-api-key`. Klucz jest wyłącznie w zmiennej `COINGECKO_API_KEY`. Nie trafia do adresu URL, logu, testu ani repozytorium. Brak klucza zostawia źródło jako niedostępne, a reszta panelu działa.

Plan Analyst pobiera własnym taktem co 1,5 s, z limitem 1,5 s. Przy `COINGECKO_DEMO=1` domyślny interwał to 600 s. `COINGECKO_INTERWAL_S` ustawia ten takt niezależnie od bazy i musi być dodatnią, skończoną liczbą. Pusta wartość zostawia domyślne. CoinGecko Demo jest dodatkową ceną referencyjną: nie wchodzi do mediany i nie zmienia porównania Jupitera, Binance, OKX i Krakena. `COINGECKO_REFERENCYJNA=1` zostawia cenę poza tą medianą także przy bazie Pro. Próg świeżości tych czterech źródeł zostaje 2,5 s. Pobranie nie wchodzi w porównanie co 400 ms. Spóźniona, starsza albo błędna odpowiedź nie nadpisuje ostatniej poprawnej ceny ani jej czasu. Przy planie Analyst świeża cena onchain wchodzi do mediany tylko jako kolejna cena, obok Binance, OKX i Krakena. Do sygnału nadal potrzebne są świeże ceny Jupitera oraz tych trzech giełd.

Pełny cykl to dwa żądania HTTP: cena z pul i odniesienie `simple/price`. Drugie i kolejne żądanie tego samego adresu w tym samym cyklu liczy się jako ponowienie. Harmonogram ponowienia nie planuje. Po HTTP 429 cykl czeka co najmniej tyle, ile wskaże Retry-After, a następne żądanie jest już kolejnym cyklem. Przy Demo, 2 żądaniach i interwale 600 s prognoza na 31 dni to 8928 żądań. Dokumentacja Demo podaje 100 żądań na minutę. Panel pokazuje osobno czas pobrania, liczony u nas w chwili odpowiedzi, oraz dwa znaczniki z API. `last_updated_at` z `simple/price` jest wyłącznie czasem aktualizacji ceny referencyjnej. Znacznik ostatniego handlu z pul DEX jest podpisany jako czas ostatniego handlu i nie zastępuje czasu aktualizacji. Po HTTP 429 czekanie Retry-After liczy się od otrzymania odpowiedzi i nie jest skracane o czas pobrania.

Takt stanowiska nie woła `/onchain/networks/solana/tokens/{address}/info` ani listy pul. Zakładka „Czy tej cenie można ufać?” woła na żądanie dwie pule SOL/USDC: Orca `Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE` i mniej aktywną Meteora `5rCf1DM8LjKTw4YqhnoLcngyZYeNnQqztScTogYHAS6`. Każde żądanie to `GET /onchain/networks/solana/pools/{adres}?include=base_token,quote_token,dex`. Adres w ścieżce to adres puli. Mint SOL `So11111111111111111111111111111111111111112` i mint USDC zostają opisem tokenów, a ten sam endpoint dla mintu SOL zwraca HTTP 404. Odpowiedź ma pamięć podręczną 15 s. Pobranie nie wchodzi w takt 1,5 s, 600 s, porównanie co 400 ms ani odświeżanie panelu co 30 s. Awaria jednej puli zostawia liczby drugiej. Zakładka pokazuje obie pule obok siebie: cenę SOL w USD, płynność, wolumen 24 h, liczbę transakcji 24 h, czas pobrania, krótki wniosek z tych liczb i napis „Data by Coingecko API”. Zero transakcji zostaje zerem. Brak pola `transactions.h24` zostaje brakiem danych.

Zakładka „Długi ogon” woła na żądanie trzy endpointy on-chain, z pamięcią 30 s, poza taktem stanowiska:

- `GET /onchain/simple/networks/solana/token_price/{addresses}?include_24hr_price_change=true&include_total_reserve_in_usd=true` — cena DEX i płynność tokenów ze skanera plus SOL
- `GET /onchain/networks/solana/tokens/{address}/info` — GT Score, mint/freeze, liczba posiadaczy i udział top 10
- `GET /onchain/networks/solana/trending_pools?include=base_token,quote_token,dex` — trending pule Solany, z tokenem ogona (nie SOL/USDC/USDT)

Lista tokenów pochodzi z lokalnego CSV skanera, nie z Megafilter. Werdykt CZYSTO / UWAGA / BLOKADA / BAZOWY liczy panel i jest podpisany jako werdykt panelu, nie pole CoinGecko. Porównanie Shield zestawia mint/freeze z RPC z Token Info. Napis „Data by Coingecko API” stoi przy tej zakładce.

Pasek „Rynek SOL” i wykres pod nim biorą świece z `GET /onchain/networks/solana/pools/Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE/ohlcv/minute?aggregate=5&limit=48&currency=usd&token=base`. To pula Orca SOL/USDC, ta sama co odniesienie w zakładce zaufania. Base to mint SOL. Pamięć trwa co najmniej 600 s i nie wchodzi w takt ceny ani w prognozę żądań tego taktu. Awaria zostawia ostatnie świece. Ostatnia świeca 5 min może być jeszcze otwarta i nie jest sygnałem.

Napis „Data by Coingecko API” stoi tylko przy danych CoinGecko. Ceny Jupitera, Binance, OKX i Krakena nie są przypisywane do CoinGecko.

## How Solana is used

Solana jest tu tylko do odczytu. CoinGecko oddaje cenę SOL liczoną z pul DEX na Solanie, po adresie `So11111111111111111111111111111111111111112`, oraz on-chain Token Info i trending pule sieci `solana`. Shield nadal czyta publiczne dane mintu i posiadaczy przez RPC, bez portfela. On-chain Solana osobno czyta publiczny JSON-RPC: `getSlot` z `commitment=confirmed` i `getBlockTime` dla tego slotu, najwyżej dwa żądania na cykl, nie częściej niż co 60 s. Kontekst pul SOL pochodzi z już dostępnej pamięci podręcznej. Zakładka „Długi ogon” zestawia skaner z Token Info i trending pulami. Nie ma połączenia z portfelem, podpisu, transakcji ani wysyłki na sieć. `DRY_RUN` zostaje, `WYSLANO_ON_CHAIN` zostaje `nie`, a wypłaty są zablokowane.

## How to run

W katalogu z `app.py`:

```bash
cp .env.example .env
python3 app.py
```

W przeglądarce na tym samym komputerze: http://127.0.0.1:8766

Na górze zakładki Panel jest pasek „Rynek SOL”: cena, luka, wiek po polsku i kolorowy stan każdego źródła (świeże, nieświeże, odniesienie, nieaktualne, błąd, niedostępne). Pod spodem wykres 5-minutowych świec SOL z puli Orca na Solanie. Zakładki „Czy tej cenie można ufać?” i „Długi ogon” zostają. Panel jest DRY_RUN: bez portfela, bez podpisu i bez wysyłki na sieć.

Plik `.env` zostaje lokalnie. W `.env.example` jest tylko puste miejsce na klucz. Bez uzupełnionego `COINGECKO_API_KEY` panel wstaje, a wiersz CoinGecko pokazuje stan niedostępny. Przy `COINGECKO_DEMO=1` i braku klucza widać tryb demo oraz ten sam stan niedostępny. Wykres używa tego samego klucza i nie dokłada zmiennej. Pamięć wykresu trwa co najmniej 600 s, także gdy takt ceny jest krótszy. To jedno żądanie OHLCV poza cyklem ceny (cykl zostaje: cena z pul i `simple/price`).

English: open http://127.0.0.1:8766, read the SOL strip and the Orca pool chart at the top, then the trust and long-tail tabs. Paper only.

## What's new since Dec 1, 2026

Od 1 grudnia 2026 panel ma źródło CoinGecko: cena SOL z pul DEX na Solanie, odniesienie `simple/price`, osobny takt 1,5 s i atrybucja „Data by Coingecko API”. Doszedł plik `.env.example`. Limity Jupitera, Binance, OKX i Krakena są te same. Wypłaty i wysyłka on-chain pozostają wyłączone.

Nowa, osobna funkcja hackathonu Long Tail: zakładka „Długi ogon”. Skaner zostaje źródłem listy tokenów. CoinGecko Onchain API dociąga cenę DEX, Token Info i trending pule Solany. Panel liczy własny werdykt i oznacza pule, których skaner jeszcze nie widzi. To nie jest przepis `trading-screener` ani `consumer-wallet` z Builder Kit.

5 grudnia 2026 doszedł pasek „Rynek SOL” i wykres OHLCV z puli Orca SOL/USDC (`minute`, `aggregate=5`, 48 świec, `currency=usd`, `token=base`). Wiek źródeł jest po polsku, a stan ma kolor: świeże, nieświeże, odniesienie, nieaktualne, błąd albo niedostępne. Świeżość CoinGecko na ekranie liczy się jego interwałem, próg 2,5 s czterech źródeł do decyzji zostaje. Błędne pobranie nie kasuje ostatniej ceny ani ostatnich świec. Wykres jest poza taktem ceny i poza licznikiem żądań tego taktu. Napis „Data by Coingecko API” stoi przy pasku, przy tabeli cen i przy wykresie.

English: the SOL strip shows a human age and a colored status per source, and a 5-minute Orca SOL/USDC chart comes from the CoinGecko onchain OHLCV endpoint, cached at least 600 seconds and kept out of the price loop.

## Screenshots

![Panel stanowiska](docs/panel-stanowisko.png)

![Zakładka czy tej cenie można ufać](docs/zaufanie-ceny.png)

![Zakładka Długi ogon](docs/dlugi-ogon.png)

![Pasek rynku SOL i wykres puli](docs/rynek-sol.png)

## Uruchomienie na Linux Mint

W terminalu wejdź do katalogu, w którym leży `app.py`, i uruchom panel. Nasłuch jest tylko na tym komputerze.

```bash
cd /home/maly/maly-solana-panel
python3 app.py
```

Jeśli repozytorium leży gdzie indziej, zamiast tej ścieżki podaj katalog z plikiem `app.py`. W przeglądarce na tym samym laptopie otwórz:

http://127.0.0.1:8766

## Jedno zlecenie próbne

Przy włączonym panelu, w drugim terminalu:

```bash
curl -sS -X POST http://127.0.0.1:8766/api/zlecenie-probne \
  -H 'Content-Type: application/json' \
  -d '{"akcja":"KUP","udzial":0.05}'
```

To zapis DRY_RUN: 5% kapitału, poślizg maksymalny 1,5%, stop-loss −5%. Odpowiedź ma `wyslano_on_chain` równe `nie` i status `ZATWIERDZONA_NIEWYSLANA`. Panel nie przyjmuje klucza i nie wysyła transakcji.

Historia tego wpisu:

```bash
tail -n 5 "$HOME/maly-solana-panel/historia/uzasadnienia.csv"
```

Ten sam wiersz widać w przeglądarce w sekcji „Dziennik uzasadnień”. Wypłata nadal jest odrzucana:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8766/api/wyplata
```

Odpowiedź to `403`.

## Porównanie deadline Krakena 0,9 s i 1,2 s

Domyślny deadline tickera Krakena zostaje 0,9 s. Takt żądań zostaje 1 s. `KRAKEN_DEADLINE_S=1.2` wydłuża wyłącznie ten deadline. Jupiter, Binance, OKX, świece OHLC, próg świeżości 2,5 s i `WYSLANO_ON_CHAIN=nie` zostają.

Następne pobranie jest ustawiane w chwili startu cyklu. Odstęp 1 s jest sprawdzany później, po DNS, TCP i TLS, tuż przed wysłaniem HTTP. Gdy poprzednie wysłanie nastąpiło już po starcie tamtego cyklu, kolejne pobranie zaczyna się wcześniej, niż pozwala odstęp. Różnica jest czekaniem `przed_wyslaniem` i zużywa ten sam deadline. Zostaje na odpowiedź: deadline minus DNS, TCP, TLS i to czekanie. Odczyt nagłówków i body jest osobno. Czekanie na zamek połączenia też siedzi w deadline i nie wchodzi do tych czterech składników.

Błąd oraz odpowiedź po deadline nie zapisują nowej ceny. Zostaje poprzednia cena i jej czas.

Na laptopie, w katalogu z `app.py`, uruchom dwa osobne pomiary. Każdy wymaga własnego startu procesu. Działającego panelu nie restartuj tym poleceniem, jeśli ma zostać przy obecnym kodzie.

```bash
cd /home/maly/maly-solana-panel
python3 app.py
```

Po około 65 minutach odczytaj diagnostykę z już zebranego stanu, bez nowego zapytania do giełdy:

```bash
python3 - <<'PY'
import json, urllib.request
stan = json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/stanowisko"))
print("kraken_deadline_s", stan.get("kraken_deadline_s"))
for zrodlo in stan["diagnostyka_pobrania"]["od_startu"]["zrodla"]:
    if zrodlo["zrodlo"] == "Kraken":
        print(json.dumps(zrodlo, ensure_ascii=False, indent=2))
PY
```

Potem zatrzymaj ten proces i powtórz z wariantem:

```bash
KRAKEN_DEADLINE_S=1.2 python3 app.py
```

`kraken_deadline_s` ma pokazać 0,9 albo 1,2. W `skladniki` porównaj sumy DNS, TCP, TLS, `przed_wyslaniem_s` i `zostalo_na_odpowiedz_s` oraz liczbę błędów na etapie nagłówków. Podziel sumę przez `proby`, żeby dostać średnią jednego pobrania. Ostatnie 500 prób nie jest tym podsumowaniem.

Testy jednostkowe nie są tym pomiarem. Nie łączą się z Krakenem i nie zastępują liczb z laptopa.

## Aktualizacja na Linux Mint

W katalogu z `app.py`:

```bash
cd /home/maly/maly-solana-panel
git fetch origin cursor/stanowisko-transakcyjne-0271
git checkout cursor/stanowisko-transakcyjne-0271
git pull --ff-only origin cursor/stanowisko-transakcyjne-0271
python3 -m unittest test_stanowisko.py
```

Zatrzymaj działający panel klawiszami Ctrl+C w jego terminalu i uruchom go ponownie:

```bash
python3 app.py
```

Adres w przeglądarce: http://127.0.0.1:8766

Istniejący plik `~/maly-solana-panel/historia/uzasadnienia.csv` zostaje. Aktualizacja tylko dopisuje nowe wiersze.

## Stanowisko transakcyjne

Osiem agentów (Radar, Shield, Trigger, Orca, Tripwire, Harvest, Pulse, Conductor) porównuje cenę SOL z Jupitera z Binance, OKX i Krakenem co 400 ms. Validator sprawdza poprawność, błędy i świeżość tych czterech cen, wymaga liczb dodatnich i skończonych oraz podaje powód blokady. CoinGecko referencyjne nie blokuje tego porównania. Risk Engine spina dotychczasowe kontrole Shield i Tripwire i nie otwiera obok nich drugiej ścieżki. CoinGecko przy planie Analyst jest dodatkowym odczytem onchain co 1,5 s i wchodzi do mediany tylko jako kolejna cena. Przy `COINGECKO_DEMO=1` takt wynosi 600 s, a odczyt zostaje ceną referencyjną poza tym porównaniem. `COINGECKO_INTERWAL_S` i `COINGECKO_REFERENCYJNA=1` ustawiają ten sam takt i tę samą rolę przy bazie Pro. To porównanie nie wysyła zapytań HTTP. Binance, OKX i Kraken są pobierane co 1 s. Jupiter idzie na `https://lite-api.jup.ag/price/v3` co 2 s, bo keyless ma budżet 0,5 zapytania na sekundę (5 zapytań w oknie około 10 s). Gdy remaining spada do zera, następne zapytanie czeka do `x-ratelimit-reset` plus 1 s, żeby nie wejść w pełne okno. Jeden pozostały slot idzie zwykłym taktem 2 s: reset zwalnia jeden najstarszy slot, a czekanie do niego plus 1 s przy remaining 1 starzeje cenę powyżej 2,5 s. Po HTTP 429 źródło czeka co najmniej tyle, ile wskaże Retry-After albo ten sam reset z zapasem, a kolejne odmowy wydłużają przerwę. Dla Jupitera panel zapisuje czas faktycznego wysłania HTTP, odstęp od poprzedniego wysłania, status oraz wyłącznie nagłówki Date, Retry-After i x-ratelimit-*. Pokazuje wyliczony termin następnego żądania i powód czekania, zarówno dla nowego połączenia, jak i dla utrzymanego. Próg świeżości zostaje 2,5 s. Ta sama pętla liczy, w ilu ocenach wszystkie cztery ceny są świeże, oraz przerwy przez błędne albo nieświeże dane, z rozbiciem na źródło i przyczynę. Łączny czas niedostępności nie sumuje przerw, które nachodzą na siebie. Brak danych na starcie i zwykły brak sygnału strategii są liczone osobno. Binance czyta `data-api.binance.vision` z limitem 2,2 s, bo krótszy limit ucinał odpowiedź, a `api.binance.com` zwraca HTTP 451 i nie zastępuje ceny. Binance, Kraken i Jupiter utrzymują po jednym połączeniu HTTPS na host. Każde żądanie HTTP Krakena, także przez istniejące połączenie i przy ponowieniu, jest sprawdzane po TCP/TLS tuż przed wysłaniem: najwyżej jedno na sekundę, a czekanie wchodzi w limit 0,9 s. Żądanie, które się nie mieści, idzie w następnym cyklu i zostawia zdrowe połączenie. Jupiter ma deadline 0,9 s. Między faktycznymi wysłaniami HTTP, już po TCP/TLS, zostaje co najmniej 2,0 s, także na zachowanym połączeniu. Czekanie wchodzi w ten deadline; gdy się nie mieści, żądanie jest odłożone, a zdrowe gniazdo oraz poprzednia cena zostają. Po zerwaniu nie wychodzi drugie żądanie w tym samym pobraniu. Gdy remaining spada do zera, następne czeka do resetu plus 1 s. Jeden wolny slot zostaje przy takcie 2 s. HTTP 429 nadal czeka Retry-After albo reset z zapasem. OKX otwiera połączenie przy każdym pobraniu. Błędna albo nieświeża cena nie wchodzi do sygnału, a Conductor podaje powód wstrzymania. Wiek liczy się od ostatniego poprawnego pobrania. Panel pokazuje liczbę zapytań Jupitera, liczbę odpowiedzi 429, czas kolejnego ponowienia i czas ostatniego poprawnego pobrania. OKX jest łączone najpierw po IPv4, z włączonym sprawdzaniem certyfikatu TLS. Scanner V2 i Monitor V4 czytają lokalne CSV i nie wołają Jupitera. Monety ze skanera są oceniane w pięciu wymiarach: luki, płynność, dynamika, przepływy i hype. Shield sprawdza emisję, blokadę płynności, największych posiadaczy i oznaki honeypotu.

Risk Engine przepuszcza decyzję tylko przez Shield i Tripwire: wyłącznie KUP albo SPRZEDAJ, maksymalnie 35% kapitału, poślizg 1,5%, stop-loss −5%. Harvest zapisuje uzasadnienie w dzienniku.

Quant Candle analizuje wyłącznie zamknięte świece SOL/USD z publicznego REST API Krakena: `GET https://api.kraken.com/0/public/OHLC?pair=SOLUSD&interval=5`. Dokumentacja: https://docs.kraken.com/api/docs/rest-api/get-ohlc-data. To nie są świece puli DEX. Ostatni wiersz odpowiedzi to bieżący, niezatwierdzony okres i nie wchodzi do analizy. Pobranie idzie osobnym połączeniem HTTPS, poza gniazdem i limitem 1 s tickera Krakena, najwyżej raz na 60 s i poza porównaniem cen co 400 ms. Quant Candle i odświeżenie strony czytają wspólną pamięć podręczną. Formacje (doji, młot, objęcie wzrostowe i spadkowe) nie są gwarancją ruchu ceny ani zgodą na handel. Dodatkowe oznaczenia star, inside i outside mogą współistnieć z tą formacją: gwiazda to geometria z długim górnym knotem, nie deklaracja odwrócenia; inside i outside wymagają poprzedniej zamkniętej świecy i ciągłości 5 min. Otwarty okres Krakena odpada jako ostatni wiersz, nie przez porównanie czasu z polem last. Analiza nie składa zleceń i nie zmienia strategii.

Strategy Researcher bada historię już pobranych zamkniętych świec Quant Candle. W pierwszej wersji liczy brutto zmianę ceny po doji, młocie, objęciu wzrostowym i spadkowym oraz oznaczeniach star, inside i outside, po 1, 3 i 6 świecach (5, 15 i 30 min). Rozpoznawanie używa wyłącznie danych znanych w chwili zamknięcia badanej świecy. Niekompletny horyzont nie jest zerem ani stratą. Świece Krakena nie są testem strategii luk między Jupiterem a giełdami — do tego brakuje historii zsynchronizowanych kwotowań Jupiter, Binance, OKX i Kraken, i panel pokazuje ten konkretny brak. Obliczenia idą po aktualizacji świec, poza pętlą 400 ms. Odświeżenie strony czyta gotowy wynik, bez całej historii świec. Poniżej 20 obserwacji jest mała próba. Agent nie ogłasza najlepszej strategii, nie składa zleceń, nie zmienia parametrów i nie steruje Sniperem.

RSI + EMA200 jest osobnym badaniem tych samych zamkniętych świec. RSI 14, progi 30 i 70, wejście po przecięciu RSI ponad 30, gdy close jest powyżej EMA200 i EMA jest wyższa niż 10 świec wcześniej. Wskaźnik oznacza umowną pozycję na zamknięciu, a SL/TP sprawdza od następnej świecy w kolejności SL, TP, RSI i nie wchodzi ponownie na świecy wyjścia. Badanie wykonania zostawia sygnał na zamknięciu, a zlecenie modeluje na następnym otwarciu. Te dwa modele nie są identyczne. Sygnał liczy się na zamknięciu, a wejście badania na następnym otwarciu. SL i TP są odległością od ceny wykonania (3% i 6% albo ATR14 razy 2 i 4), a nie od close sygnału jak w oryginalnym Pine. Domyślne wyjście RSI to powrót poniżej 70. Opcja Wyłączone zostawia tylko SL i TP. Czas sygnału jest zamknięciem świecy. Luka inna niż 5 minut zatrzymuje badanie i nie dostaje statusu policzone. Przy otwartej pozycji gotówka nie jest wartością portfela. Procent obsunięcia jest liczony wobec szczytu z chwili spadku. Poślizg to dwa ticki przy jawnym ticku 0,01 USD. Luka przez poziom rozlicza się po otwarciu, a świeca sięgająca SL i TP wychodzi na SL. Kapitał badawczy to 10 000 USD, pozycja 10% i jedna pozycja long. Prowizja to 0,1% od każdej strony. Panel pokazuje faktyczny początek i koniec historii oraz rozgrzewkę wskaźników. Kilkaset świec Krakena nie jest testem od 2023 roku. Brak transakcji albo brak danych nie oznacza skuteczności. Obliczenie idzie po aktualizacji świec, bez nowego HTTP i poza pętlą 400 ms. Nie zmienia Snipera, strategii luk ani portfela ExecutionTrader.

On-chain Solana pokazuje publiczny odczyt sieci: potwierdzony slot i czas jego bloku z `https://api.mainnet-beta.solana.com`. Dokumentacja: https://solana.com/docs/rpc/http/getslot oraz https://solana.com/docs/rpc/http/getblocktime. Cykl ma najwyżej dwa żądania RPC, interwał 60 s i limit 2,2 s, bez ponowień i bez globalnej blokady cen na czas HTTP. Odświeżenie strony i karta czytają gotową pamięć podręczną. Brak czasu bloku zostaje brakiem — nie zastępuje go czas pobrania. Wiek liczy się od czasu pobrania; dane są nieaktualne po 120 s (dwa interwały). Kontekst pul SOL (adres puli, para, źródło, płynność, czas) pochodzi z pamięci zakładki i z już policzonej oceny SOL; agent nie powiela pobierania CoinGecko, skanera ani zakładki pul. Natywne SOL, mint WSOL i adres puli są rozdzielone. Agent nie ogłasza honeypotu, kontroli holderów ani uprawnień, których te dane nie potwierdzają. To kontekst analityczny: bez nowej zgody i bez nowej blokady handlu. Awaria albo wolny RPC nie blokuje porównania cen ani świec.

ExecutionTrader bierze zatwierdzone decyzje KUP i SPRZEDAJ SOL i wypełnia je wyłącznie na osobnym portfelu symulacyjnym. Korzysta z bieżącego Validatora, Shield i Risk Engine, bez nowych zapytań HTTP. KUP otwiera jedną pozycję SOL; kolejne KUP przy otwartej pozycji jest pomijane z wyjaśnieniem. SPRZEDAJ sprzedaje tylko posiadane SOL, w rozmiarze dopuszczonym przez obecne kontrole, i bez pozycji nie otwiera shorta. Zlecenie próbne zostaje w dzienniku i nie zmienia salda. Tej samej decyzji nie wykonuje ponownie.

Scout porządkuje kandydatów wyłącznie z ocen już obecnych w panelu. Nie wysyła nowych zapytań HTTP, nie składa zleceń i nie zmienia strategii. Ranking pokazuje nazwę, mint, wynik z uzasadnieniem, płynność, dynamikę, przepływy, hype, werdykt Shield oraz źródło i czas danych, gdy są w rekordzie. Zero zostaje zerem, brak danych zostaje brakiem. Kandydat z blokadą Shield nie jest przedstawiany jako dopuszczony do handlu. Duplikaty według mintu są usuwane, a kolejność rankingu jest stabilna. Ranking Scouta nie uprawnia do handlu innymi tokenami. ExecutionTrader nadal obsługuje wyłącznie SOL.

Sniper wskazuje okazję wyłącznie dla SOL według obecnej strategii: próg luki 0,40%, KUP albo SPRZEDAJ, cooldown 2 minuty i limity portfela. Korzysta z pamięci podręcznej Jupitera, Binance, OKX i Krakena; wymaga dodatnich, skończonych i świeżych cen z progiem 2,5 s. CoinGecko referencyjne zostaje poza tym warunkiem. Decyzja idzie istniejącą ścieżką Trigger → Conductor → zapis dziennika → ExecutionTrader, przez Validator, Shield, Risk Engine i ponowną kontrolę danych przed fillu. Ten sam identyfikator decyzji nie powoduje drugiego zapisu ani drugiego wykonania. Quant Candle jest kontekstem (źródło, czas zamknięcia, status, formacja) i nie daje zgody na handel; brak albo awaria świec nie zmienia warunków strategii. Karta pokazuje CZEKA (brak okazji, cooldown, ograniczenie portfela), BLOKADA (kontrola danych albo ryzyka) albo SYGNAŁ (strategia wygenerowała decyzję). SYGNAŁ nie oznacza wykonanego zlecenia: karta rozróżnia decyzję, zapis i wynik wykonania i aktualizuje się także gdy strategia zwraca None.

Portfolio Manager trzyma ten portfel: gotówkę, ilość SOL, cenę wejścia, wartość pozycji, wynik niezrealizowany, zrealizowany i koszty. Kapitał początkowy bierze z `PANEL_KAPITAL_USD`. Prowizja (`PANEL_PROWIZJA`) i poślizg (`PANEL_POSLIZG_SYMULACJI`) są jawnymi ustawieniami; brak obu blokuje nowe otwarcia. Gotówka nie spada poniżej zera. Stan i identyfikatory wykonanych decyzji są w `PANEL_PORTFEL` (domyślnie `~/maly-solana-panel/historia/portfel.json`) i zostają poza repozytorium. Błąd odczytu stanu blokuje wykonanie zamiast resetować saldo. Historyczne wpisy dziennika nie otwierają pozycji.

Wypłata środków jest zablokowana, `WYSLANO_ON_CHAIN` zostaje `nie`, a panel nie podpisuje transakcji on-chain.

## Dane na laptopie

- katalog danych skanera: `/home/maly/trading-bots/solana-scanner`
- status usług: `systemctl --user`
- logi usług: `journalctl --user`
- lokalna historia awarii sieci i stan alertu: `~/maly-solana-panel/historia/`

## Telegram

Plik `telegram.env` z tokenem Telegrama zostaje poza repozytorium i nie wolno go commitować. Domyślna ścieżka na laptopie: `/home/maly/trading-bots/solana-scanner/telegram.env`.

## Zdrowie, rozjazd cen i raport dnia

`GET /health` oddaje JSON. Dla Jupitera, Binance, OKX, Krakena i CoinGecko jest wiek ostatniej poprawnej ceny w sekundach, znacznik świeżości i krótki ostatni błąd. Cztery porównywane źródła są świeże do 2,5 s. CoinGecko liczy świeżość własnym interwałem. Jest też czas działania panelu. W odpowiedzi nie ma kluczy, tokenów ani wartości ze środowiska.

Alert rozjazdu jest wyłączony. `PANEL_ROZJAZD_ALERT=1` wysyła jeden komunikat Telegramem, gdy `|Jupiter − mediana(Binance, OKX, Kraken)| / mediana` przekracza próg i utrzymuje się co najmniej 30 s. Potem jest cisza 900 s. Liczą się tylko świeże ceny; nieświeża próbka nie uruchamia alertu i zrywa serię. CoinGecko nie wchodzi do tej mediany. Zdarzenie dopisuje `historia/rozjazdy.csv`. Wysyłka idzie obok porównania co 400 ms. Awaria Telegrama nie zatrzymuje panelu.

`GET /raport?dzien=YYYY-MM-DD` pokazuje raport (bez daty: dzisiaj, Europe/Warsaw). `python3 raport_dzienny.py [YYYY-MM-DD]` zapisuje `historia/raport_YYYY-MM-DD.md`. W środku jest dostępność i awarie składników z `awarie_sieci.csv` (sieć, dns, api, http), pokrycie pomiarem, liczba alertów sieci, liczba rozjazdów oraz wnioski badacza strategii z `historia/wnioski_badacza_YYYY-MM-DD.md`, jeśli plik ma treść. Obserwacja jest ważna 60 s; przerwa bez pomiaru, także między dwoma wpisami, jest nieznana i nie potwierdza dostępności. Starsza historia bez okresowego zapisu nie wypełnia dnia. Okresowy zapis tej samej sygnatury idzie przy odświeżeniu panelu (30 s), poza pętlą 400 ms i bez nowego HTTP. Historia zapisuje też zmianę dns/api/http przy tej samej AWARII, a raport liczy początki ciągłych awarii, nie każdy wiersz. Długość dnia to rzeczywiste sekundy UTC między północami Europe/Warsaw. Brak pliku albo brak obserwacji zostaje brakiem danych, a nie zerem. Zła data jest odrzucana. Panel zostaje tylko do odczytu: `DRY_RUN` i zablokowane wypłaty bez zmian. Historia awarii nie dostaje dodatkowego taktu w pętli 400 ms.

## Zmienne środowiskowe

Gdy zmienne nie są ustawione (albo są puste), panel używa dotychczasowych wartości.

| Zmienna | Domyślnie | Znaczenie |
| --- | --- | --- |
| `PANEL_HOST` | `127.0.0.1` | Adres nasłuchu panelu |
| `PANEL_PORT` | `8766` | Port nasłuchu panelu |
| `PANEL_BASE_DIR` | `/home/maly/trading-bots/solana-scanner` | Katalog danych skanera (pliki CSV) |
| `PANEL_TELEGRAM_ENV` | `/home/maly/trading-bots/solana-scanner/telegram.env` | Ścieżka do pliku `telegram.env` |
| `PANEL_KAPITAL_USD` | `1000` | Kapitał, od którego liczony jest udział decyzji, oraz początkowa gotówka portfela symulacyjnego |
| `PANEL_DZIENNIK` | `~/maly-solana-panel/historia/uzasadnienia.csv` | Dziennik uzasadnień decyzji |
| `PANEL_PORTFEL` | `~/maly-solana-panel/historia/portfel.json` | Stan portfela symulacyjnego. Poza repozytorium |
| `PANEL_PROWIZJA` | brak | Prowizja symulacji (ułamek). Puste blokuje nowe otwarcia |
| `PANEL_POSLIZG_SYMULACJI` | brak | Poślizg fillu (ułamek). Puste blokuje nowe otwarcia |
| `COINGECKO_API_KEY` | puste | Klucz CoinGecko. Pusty: źródło niedostępne. Wartość zostaje poza repozytorium |
| `COINGECKO_DEMO` | `0` | `0` wybiera bazę Pro i nagłówek `x-cg-pro-api-key`. `1` wybiera bazę Demo i nagłówek `x-cg-demo-api-key` |
| `COINGECKO_INTERWAL_S` | 1,5 s przy Pro, 600 s przy Demo | Takt w sekundach, niezależnie od bazy. Dodatnia, skończona liczba. Puste zostawia domyślne |
| `COINGECKO_REFERENCYJNA` | `1` przy Demo, wyłączone przy Pro | `1` zostawia cenę poza medianą czterech źródeł |
| `PANEL_HISTORIA` | `~/maly-solana-panel/historia` | Katalog awarii, rozjazdów, raportów i wniosków. Poza repozytorium |
| `PANEL_ROZJAZD_ALERT` | wyłączone | `1` włącza alert rozjazdu ceny. Inna wartość zostawia wyłączone |
| `PANEL_ROZJAZD_PROG_PCT` | `0.5` | Próg w procentach. Dodatnia, skończona liczba. Puste zostawia 0,5% |
| `PANEL_ROZJAZD_MIN_S` | `30` | Ile sekund rozjazd musi trwać bez przerwy |
| `PANEL_ROZJAZD_COOLDOWN_S` | `900` | Cisza po alercie, w sekundach |
