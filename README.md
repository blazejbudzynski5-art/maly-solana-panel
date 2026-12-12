# MALY SOLANA Panel

Read-only SOL market panel for the Superteam / CoinGecko Long Tail hackathon (Trading & Financial Markets). It compares public SOL prices, charts an Orca SOL/USDC pool, and shows a long-tail scan next to CoinGecko on-chain data.

The public build does not connect a wallet, sign transactions, place orders, or move funds. `WYSLANO_ON_CHAIN` stays `nie`. Withdrawals stay blocked. Paper fills and the order endpoint stay off unless `PANEL_TRADING_EXECUTION=1`, which must stay unset on a public host.

## Live demo

https://maly-solana-panel.onrender.com

The free Render instance may take up to about a minute to wake after inactivity. The first open of `/` or `/health` can sit on that cold start, then later requests are immediate. Local run stays http://127.0.0.1:8766.

`GET /health` returns JSON with the age of the last good price from Jupiter, Binance, OKX, Kraken, and CoinGecko. It does not include API keys or other environment values.

## What you see

- **SOL market.** Jupiter, Binance, OKX, and Kraken side by side, plus CoinGecko. The four exchange sources are fresh for 2.5 seconds. CoinGecko uses its own interval and, on a Demo key, stays a reference price outside that median.
- **Orca chart.** 5-minute SOL/USDC candles from the CoinGecko on-chain OHLCV endpoint. Cached at least 10 minutes. The chart is not a trade signal.
- **Trust tab.** Two Solana SOL/USDC pools (Orca and a quieter Meteora pool), fetched on demand.
- **Long tail tab.** Scanner tokens get a DEX price, GT Score, mint/freeze, and holder distribution from CoinGecko. Trending Solana pools show names the scanner does not have yet. The verdict is the panel's, not a CoinGecko recommendation.
- **Desk.** Validator, risk limits, Sniper, Scout, Quant Candle (Kraken OHLC), a strategy study, and a public Solana RPC slot read. In the public build these are displays. They do not send transactions.

CoinGecko figures are labeled **Data by Coingecko API**. Jupiter, Binance, OKX, and Kraken prices are not attributed to CoinGecko.

Screenshots from the local panel:

![Desk](docs/panel-stanowisko.png)

![Price trust tab](docs/zaufanie-ceny.png)

![Long tail tab](docs/dlugi-ogon.png)

![SOL strip and pool chart](docs/rynek-sol.png)

## Read-only disclaimer

This process only reads public market and chain data.

- No wallet connection, seed phrase, or private key.
- No transaction signing and no `send_transaction`.
- `POST /api/zlecenie-probne`, withdraw, and transfer paths return **403** while `PANEL_TRADING_EXECUTION` is unset.
- The price loop does not fill the simulated SOL portfolio in that mode.
- Setting `PANEL_TRADING_EXECUTION=1` turns on a local paper journal and a simulated SOL portfolio only. It still cannot withdraw or broadcast a transaction. Do not set it on the public service.

The panel keeps running when `COINGECKO_API_KEY` is missing. CoinGecko rows and the Orca chart then show as unavailable. Jupiter, Binance, OKX, and Kraken still update.

## Run locally

Requirements: Python 3.10+ and the standard library. No pip packages.

```bash
git clone https://github.com/blazejbudzynski5-art/maly-solana-panel.git
cd maly-solana-panel
cp .env.example .env
python3 -B app.py
```

Open http://127.0.0.1:8766 and http://127.0.0.1:8766/health.

The listen address stays `127.0.0.1:8766` unless you set variables (see below). Optional CoinGecko access: put a key in `.env` as `COINGECKO_API_KEY` and set `COINGECKO_DEMO=1` for a Demo key. `.env` is gitignored. Do not commit it.

Tests:

```bash
python3 -B -m unittest test_health.py test_sniper.py
```

## Deploy on Render (free web service)

This repo includes a `Dockerfile` and `render.yaml`. The container listens on `0.0.0.0` and `$PORT` when Render sets `PORT`.

1. Merge the public-read-only pull request into `main` (or point Render at that branch).
2. Make the GitHub repository public so judges can clone it. Do this in GitHub settings. This README does not change visibility.
3. In Render, create a **Web Service** from this repo. Render can read `render.yaml` (Blueprint) or you can choose Docker and the repo Dockerfile.
4. Plan: **Free**. Health check path: `/health`.
5. Add `COINGECKO_API_KEY` as a secret environment variable. `render.yaml` marks it `sync: false`, so the value is entered in the dashboard and is not stored in git. Leave it empty if you want the degraded mode.
6. For a CoinGecko Demo key, also set `COINGECKO_DEMO=1`. For a Pro key, leave that unset or set `0`.
7. Leave `PANEL_TRADING_EXECUTION` unset.
8. Deploy, open the service URL, confirm `/` and `/health` return 200, then paste that URL over the live-demo placeholder above.

Docker alone:

```bash
docker build -t maly-solana-panel .
docker run --rm -p 8766:8766 -e PORT=8766 maly-solana-panel
```

That process binds `0.0.0.0:8766`. Open http://127.0.0.1:8766.

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `PORT` | unset | When set, listen on `0.0.0.0` and this port (Render). Overrides `PANEL_PORT`. |
| `PANEL_HOST` | `127.0.0.1`, or `0.0.0.0` when `PORT` is set | Bind address. |
| `PANEL_PORT` | `8766` | Local port when `PORT` is unset. |
| `COINGECKO_API_KEY` | empty | CoinGecko key. Empty: that source is unavailable. Never commit the value. |
| `COINGECKO_DEMO` | `0` | `0` uses the Pro API and `x-cg-pro-api-key`. `1` uses the Demo API and `x-cg-demo-api-key`. |
| `COINGECKO_INTERWAL_S` | 1.5 s Pro, 600 s Demo | Positive poll interval in seconds. |
| `COINGECKO_REFERENCYJNA` | on for Demo | `1` keeps CoinGecko out of the four-source median. |
| `PANEL_TRADING_EXECUTION` | off | `1` enables paper orders and simulated SOL fills. Leave unset in public. |
| `PANEL_KAPITAL_USD` | `1000` | Paper capital. Unused for fills while execution is off. |
| `PANEL_PROWIZJA` | unset | Paper fee fraction. Both cost vars must be set before a paper open. |
| `PANEL_POSLIZG_SYMULACJI` | unset | Paper slippage fraction. |
| `PANEL_PORTFEL` | `~/maly-solana-panel/historia/portfel.json` | Simulated portfolio file. Stays outside the repo. |
| `PANEL_DZIENNIK` | `~/maly-solana-panel/historia/uzasadnienia.csv` | Decision journal. |
| `PANEL_BASE_DIR` | `/home/maly/trading-bots/solana-scanner` | Optional local scanner CSV directory. Missing files show as empty tables. |
| `PANEL_TELEGRAM_ENV` | path under the scanner dir | Optional `telegram.env` outside the repo. Not used by the public demo. |
| `PANEL_ROZJAZD_ALERT` | off | `1` sends one Telegram message on a sustained SOL price gap. Leave unset in public. |
| `KRAKEN_DEADLINE_S` | `0.9` | Kraken ticker deadline only. |

## Optional Kraken deadline

The default Kraken ticker deadline stays 0.9 seconds. `KRAKEN_DEADLINE_S=1.2` lengthens only that deadline. It does not change Jupiter, Binance, OKX, the 2.5 second freshness threshold, or `WYSLANO_ON_CHAIN=nie`. Compare a live run's diagnostics if you need that measurement. Testy jednostkowe nie są tym pomiarem.

## Data sources (read-only)

CoinGecko SOL pool price:

`GET /onchain/simple/networks/solana/token_price/So11111111111111111111111111111111111111112`

Optional reference: `GET /simple/price?ids=solana&vs_currencies=usd`. The key is sent only as a header (`x-cg-pro-api-key` or `x-cg-demo-api-key`), never in the URL or the page.

Solana RPC is public `getSlot` (`confirmed`) and `getBlockTime` on `https://api.mainnet-beta.solana.com`, at most twice a minute. No wallet and no API key.

Other public reads: Jupiter price, Binance, OKX, Kraken ticker and OHLC, DexScreener for the network check.

## License notes for the demo

Market data stays with its provider. CoinGecko responses are shown with the attribution string above. Nothing in this repository is financial advice or a live trading system.
