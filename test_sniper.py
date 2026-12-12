import csv
import errno
import inspect
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
import stanowisko
from stanowisko import (
    PROG_LUKI,
    SWIEZOSC_S,
    WYSLANO_ON_CHAIN,
    execution_trader,
    ocen_shield,
    scout_ranking,
    snapshot,
)


MINT_BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"


def _shield_bazowy():
    return ocen_shield({
        "bazowy": True,
        "sprawdzono_emisje": True,
        "mint_authority": None,
        "freeze_authority": None,
        "holders": [],
        "lp_locked_pct": None,
    })


def _shield_blokada():
    return ocen_shield({
        "bazowy": False,
        "sprawdzono_emisje": True,
        "mint_authority": None,
        "freeze_authority": "FreezeAuthority111",
        "holders": [{"udzial": 0.05}],
        "lp_locked_pct": 100,
        "buys": 10,
        "sells": 10,
    })


class TestSniperSol(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._dziennik = Path(self._tmp.name) / "uzasadnienia.csv"
        self._portfel = Path(self._tmp.name) / "portfel.json"
        self._saved = {}
        for nazwa in (
            "PANEL_DZIENNIK",
            "PANEL_PORTFEL",
            "PANEL_PROWIZJA",
            "PANEL_POSLIZG_SYMULACJI",
            "PANEL_KAPITAL_USD",
            "PANEL_TRADING_EXECUTION",
        ):
            self._saved[nazwa] = os.environ.get(nazwa)
        os.environ["PANEL_DZIENNIK"] = str(self._dziennik)
        os.environ["PANEL_PORTFEL"] = str(self._portfel)
        os.environ["PANEL_PROWIZJA"] = "0"
        os.environ["PANEL_POSLIZG_SYMULACJI"] = "0"
        os.environ["PANEL_KAPITAL_USD"] = "1000"
        os.environ["PANEL_TRADING_EXECUTION"] = "1"
        stanowisko.reset_sniper()
        stanowisko.reset_quant_candle()
        stanowisko._cooldown.clear()
        stanowisko._dziennik_gotowy = True
        stanowisko._dziennik.clear()
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        stanowisko._state.pop("execution", None)
        stanowisko._state.pop("sniper", None)
        stanowisko._state.pop("risk", None)
        self._monety = list(stanowisko._state.get("monety") or [])
        self._cache = dict(stanowisko._cache)
        stanowisko._state["monety"] = [{
            "bazowy": True,
            "nazwa": "SOL",
            "mint": stanowisko.SOL_MINT,
            "shield": _shield_bazowy(),
            "rynek": {},
            "wymiary": {},
        }]

    def tearDown(self):
        stanowisko._state["monety"] = self._monety
        stanowisko._cache.clear()
        stanowisko._cache.update(self._cache)
        stanowisko.reset_sniper()
        stanowisko.reset_quant_candle()
        stanowisko._cooldown.clear()
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        for nazwa, wartosc in self._saved.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc
        self._tmp.cleanup()

    def test_bez_flagi_sciezka_nie_wypelnia_portfela(self):
        os.environ.pop("PANEL_TRADING_EXECUTION", None)
        wywolania = []
        oryginal = stanowisko.execution_trader

        def szpieg(*args, **kwargs):
            wywolania.append(1)
            return oryginal(*args, **kwargs)

        stanowisko.execution_trader = szpieg
        try:
            wiersz = stanowisko._wiersz_decyzji(
                "SOL", "KUP", 0.05, 50.0, "ZATWIERDZONA", "sygnal tylko do odczytu",
            )
            wynik = stanowisko._obsluz_decyzje_sol(wiersz)
            self.assertEqual(wywolania, [])
            self.assertIsNotNone(wynik)
            self.assertFalse(wynik["wykonano"])
            self.assertEqual(wynik["kontrola"], "ODCZYT")
            self.assertEqual(wynik["wyslano_on_chain"], "nie")
            self.assertAlmostEqual(snapshot()["portfel"]["ilosc_sol"] or 0, 0)
        finally:
            stanowisko.execution_trader = oryginal
            os.environ["PANEL_TRADING_EXECUTION"] = "1"

    def _wstaw_ceny(self, jup, cex, wiek=0.1, extra=None):
        teraz = time.monotonic()
        ceny = {
            "Jupiter": {
                "cena": jup,
                "pobrano": None if wiek is None else teraz - wiek,
                "blad": "",
                "nieudane": False,
                "host": "lite-api.jup.ag",
            },
        }
        for nazwa, cena in zip(("Binance", "OKX", "Kraken"), cex):
            ceny[nazwa] = {
                "cena": cena,
                "pobrano": None if wiek is None else teraz - wiek,
                "blad": "",
                "nieudane": False,
                "host": nazwa.lower(),
            }
        if extra:
            ceny.update(extra)
        stanowisko._cache.clear()
        stanowisko._cache.update(ceny)
        return ceny

    def _karta(self):
        return snapshot()["sniper"]

    def _wiersze_dziennika(self):
        if not self._dziennik.is_file():
            return []
        with self._dziennik.open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_brak_sygnalu_ponizej_progu(self):
        self.assertEqual(PROG_LUKI, 0.004)
        self._wstaw_ceny(99.7, (100.0, 100.0, 100.0))
        przed_http = stanowisko._liczniki["pobrania"]
        decyzja = stanowisko._cykl_cen()
        self.assertIsNone(decyzja)
        karta = self._karta()
        self.assertEqual(karta["stan"], "CZEKA")
        self.assertIn("Brak okazji", karta["powod"])
        self.assertIn("0,40%", karta["powod"])
        self.assertIsNone(karta["decyzja"])
        self.assertEqual(karta["zapis"]["stan"], "BRAK")
        self.assertEqual(karta["wykonanie"]["stan"], "BRAK")
        self.assertFalse(karta["wykonanie"]["wykonano"])
        self.assertEqual(stanowisko._liczniki["pobrania"], przed_http)
        self.assertEqual(self._wiersze_dziennika(), [])

    def test_granica_progu_0_40_procent(self):
        mediana = 100.0
        jup_granica = mediana * (1.0 - PROG_LUKI)
        self._wstaw_ceny(jup_granica, (mediana, mediana, mediana))
        radar = stanowisko.validator(dict(stanowisko._cache), teraz=time.monotonic())
        self.assertEqual(radar["validator"]["kontrola"], "PRZECHODZI")
        self.assertGreaterEqual(abs(radar["luka"]), PROG_LUKI - 1e-12)
        decyzja = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja)
        self.assertEqual(decyzja["akcja"], "KUP")
        self.assertEqual(decyzja["status"], "ZATWIERDZONA_NIEWYSLANA")
        karta = self._karta()
        self.assertEqual(karta["stan"], "SYGNAŁ")
        self.assertIn("nie oznacza", karta["powod"])
        self.assertEqual(karta["decyzja"]["akcja"], "KUP")
        self.assertEqual(karta["decyzja"]["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertEqual(karta["zapis"]["stan"], "CZEKA")
        self.assertFalse(karta["wykonanie"]["wykonano"])
        self.assertEqual(karta["wyslano_on_chain"], "nie")

        jup_ponizej = mediana * (1.0 - PROG_LUKI + 0.0005)
        stanowisko.reset_sniper()
        stanowisko._cooldown.clear()
        self._wstaw_ceny(jup_ponizej, (mediana, mediana, mediana))
        radar_nizej = stanowisko.validator(dict(stanowisko._cache), teraz=time.monotonic())
        self.assertLess(abs(radar_nizej["luka"]), PROG_LUKI)
        self.assertIsNone(stanowisko._cykl_cen())
        karta_nizej = self._karta()
        self.assertEqual(karta_nizej["stan"], "CZEKA")
        self.assertIn("Brak okazji", karta_nizej["powod"])

    def test_nieswieze_i_bledne_ceny_blokada(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0), wiek=SWIEZOSC_S + 0.6)
        self.assertIsNone(stanowisko._cykl_cen())
        karta = self._karta()
        self.assertEqual(karta["stan"], "BLOKADA")
        self.assertIn("nieświeża", karta["powod"])
        self.assertIsNone(karta["decyzja"])

        for zla in (float("nan"), float("inf"), 0, -1):
            stanowisko.reset_sniper()
            stanowisko._cooldown.clear()
            self._wstaw_ceny(zla, (100.0, 100.0, 100.0))
            self.assertIsNone(stanowisko._cykl_cen())
            zla_karta = self._karta()
            self.assertEqual(zla_karta["stan"], "BLOKADA", zla)
            self.assertIsNone(zla_karta["decyzja"])

        stanowisko.reset_sniper()
        self._wstaw_ceny(
            99.6,
            (100.0, 100.0, 100.0),
            extra={
                "CoinGecko": {
                    "cena": float("nan"),
                    "pobrano": time.monotonic() - 90,
                    "blad": "timeout",
                    "nieudane": True,
                    "host": "pro-api.coingecko.com",
                    "referencyjna": True,
                }
            },
        )
        decyzja = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja)
        self.assertEqual(self._karta()["stan"], "SYGNAŁ")

    def test_shield_i_risk_engine_blokada(self):
        self.assertEqual(_shield_blokada()["werdykt"], "BLOKADA")
        stanowisko._state["monety"][0]["shield"] = _shield_blokada()
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja)
        self.assertEqual(decyzja["status"], "ODRZUCONA")
        karta = self._karta()
        self.assertEqual(karta["stan"], "BLOKADA")
        self.assertIn("Shield", karta["powod"])
        self.assertEqual(karta["decyzja"]["status"], "ODRZUCONA")
        self.assertFalse(karta["wykonanie"]["wykonano"])
        wynik = stanowisko._obsluz_decyzje_sol(decyzja)
        self.assertFalse(wynik["wykonano"])
        po_zapisie = self._karta()
        self.assertEqual(po_zapisie["stan"], "BLOKADA")
        self.assertEqual(po_zapisie["zapis"]["stan"], "ZAPISANO")
        self.assertFalse(po_zapisie["wykonanie"]["wykonano"])
        self.assertEqual(po_zapisie["wyslano_on_chain"], "nie")
        self.assertEqual(po_zapisie["wyplaty"], "ZAKAZANE")

    def test_cooldown_bez_starej_zgody_na_karcie(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        pierwsza = stanowisko._cykl_cen()
        self.assertIsNotNone(pierwsza)
        self.assertEqual(self._karta()["stan"], "SYGNAŁ")
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        druga = stanowisko._cykl_cen()
        self.assertIsNone(druga)
        karta = self._karta()
        self.assertEqual(karta["stan"], "CZEKA")
        self.assertIn("przerwa 2 minuty", karta["powod"])
        self.assertIn("Stara zgoda nie zostaje", karta["powod"])
        self.assertNotEqual(karta["stan"], "SYGNAŁ")
        self.assertIsNone(karta["decyzja"])
        self.assertEqual(karta["zapis"]["stan"], "BRAK")

    def test_brak_podwojnego_zapisu_i_wykonania(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja = stanowisko._cykl_cen()
        self.assertEqual(decyzja["status"], "ZATWIERDZONA_NIEWYSLANA")
        pierwsze = stanowisko._obsluz_decyzje_sol(decyzja)
        self.assertTrue(pierwsze["wykonano"])
        self.assertEqual(pierwsze["wyslano_on_chain"], "nie")
        karta = self._karta()
        self.assertEqual(karta["zapis"]["stan"], "ZAPISANO")
        self.assertTrue(karta["wykonanie"]["wykonano"])
        self.assertEqual(len(self._wiersze_dziennika()), 1)
        ilosc = snapshot()["portfel"]["ilosc_sol"]
        self.assertGreater(ilosc, 0)

        drugie = stanowisko._obsluz_decyzje_sol(decyzja)
        self.assertFalse(drugie["wykonano"])
        self.assertIn("już wykonana", drugie["powod"])
        po = self._karta()
        self.assertEqual(po["zapis"]["stan"], "POMINIETO")
        self.assertIn("drugiego zapisu", po["zapis"]["powod"])
        self.assertFalse(po["wykonanie"]["wykonano"])
        self.assertEqual(len(self._wiersze_dziennika()), 1)
        self.assertAlmostEqual(snapshot()["portfel"]["ilosc_sol"], ilosc)
        self.assertEqual(po["wyslano_on_chain"], "nie")

    def test_brak_nowych_http(self):
        kod_cyklu = inspect.getsource(stanowisko._cykl_cen)
        kod_sniper = inspect.getsource(stanowisko._ustaw_sniper)
        kod_sciezki = inspect.getsource(stanowisko._obsluz_decyzje_sol)
        for kod in (kod_cyklu, kod_sniper, kod_sciezki):
            self.assertNotIn("pobierz_json", kod)
            self.assertNotIn("pobierz_z_naglowkami", kod)
            self.assertNotIn("pobierz_swiece_raz", kod)
            self.assertNotIn("urlopen", kod)
            self.assertNotIn("http.client", kod)
        self.assertNotIn("OHLC", kod_cyklu)
        self.assertIn("decyzja_luki", kod_cyklu)
        self.assertIn("execution_trader", kod_sciezki)
        self.assertIn("_obsluz_decyzje_sol", inspect.getsource(stanowisko._petla_cen))
        self.assertIn("execution_trader", inspect.getsource(stanowisko._petla_cen))

        wywolania = []
        oryginal = stanowisko.pobierz_z_naglowkami

        def szpieg(*args, **kwargs):
            wywolania.append((args, kwargs))
            raise AssertionError("Sniper nie woła HTTP")

        stanowisko.pobierz_z_naglowkami = szpieg
        try:
            przed = stanowisko._liczniki["pobrania"]
            przed_jup = stanowisko._liczniki["jupiter_zapytania"]
            przed_cg = stanowisko._liczniki["coingecko_zapytania"]
            self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
            decyzja = stanowisko._cykl_cen()
            self.assertIsNotNone(decyzja)
            stanowisko._obsluz_decyzje_sol(decyzja)
            self.assertEqual(wywolania, [])
            self.assertEqual(stanowisko._liczniki["pobrania"], przed)
            self.assertEqual(stanowisko._liczniki["jupiter_zapytania"], przed_jup)
            self.assertEqual(stanowisko._liczniki["coingecko_zapytania"], przed_cg)
        finally:
            stanowisko.pobierz_z_naglowkami = oryginal

    def test_quant_candle_kontekst_nie_daje_zgody(self):
        stanowisko._cache_swiec = {
            "zrodlo": "Kraken public REST OHLC",
            "czas_zamkniecia_utc": "2026-12-04T03:00:00+00:00",
            "status": "ok",
            "formacja": "mlot",
            "nie_jest_sygnalem": True,
        }
        self._wstaw_ceny(99.7, (100.0, 100.0, 100.0))
        self.assertIsNone(stanowisko._cykl_cen())
        karta = self._karta()
        self.assertEqual(karta["stan"], "CZEKA")
        self.assertEqual(karta["swiece"]["formacja"], "mlot")
        self.assertEqual(karta["swiece"]["zrodlo"], "Kraken public REST OHLC")
        self.assertEqual(karta["swiece"]["czas_zamkniecia_utc"], "2026-12-04T03:00:00+00:00")
        self.assertEqual(karta["swiece"]["status"], "ok")
        self.assertTrue(karta["swiece"]["nie_jest_sygnalem"])
        html = Path(stanowisko.__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn("Formacja nie jest zgodą na handel", html)
        self.assertIn('id="sniper-karta"', html)
        self.assertIn("function renderSniper", html)

        stanowisko.reset_sniper()
        stanowisko._cache_swiec = {
            "zrodlo": "Kraken public REST OHLC",
            "status": "blad_pobrania",
            "formacja": None,
            "czas_zamkniecia_utc": None,
            "powod": "timeout OHLC",
        }
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja)
        self.assertEqual(decyzja["status"], "ZATWIERDZONA_NIEWYSLANA")
        karta_ok = self._karta()
        self.assertEqual(karta_ok["stan"], "SYGNAŁ")
        self.assertEqual(karta_ok["swiece"]["status"], "blad_pobrania")
        self.assertTrue(karta_ok["swiece"]["nie_jest_sygnalem"])

        stanowisko.reset_sniper()
        stanowisko.reset_quant_candle()
        stanowisko._cooldown.clear()
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        self.assertIsNotNone(stanowisko._cykl_cen())
        karta_brak = self._karta()
        self.assertEqual(karta_brak["stan"], "SYGNAŁ")
        self.assertIn(karta_brak["swiece"]["status"], ("brak_danych", ""))

    def test_scout_nie_uprawnia_innych_tokenow(self):
        ranking = scout_ranking([{
            "nazwa": "BONK",
            "mint": MINT_BONK,
            "bazowy": False,
            "wymiary": {"plynnosc": 90, "dynamika": 80, "przeplywy": 70, "hype": 60},
            "rynek": {"plynnosc_usd": 500_000, "dex": "raydium"},
            "shield": ocen_shield({
                "bazowy": False,
                "sprawdzono_emisje": True,
                "mint_authority": None,
                "freeze_authority": None,
                "holders": [{"udzial": 0.04}],
                "lp_locked_pct": 90,
            }),
        }])
        self.assertEqual(ranking[0]["mint"], MINT_BONK)
        self._wstaw_ceny(99.7, (100.0, 100.0, 100.0))
        self.assertIsNone(stanowisko._cykl_cen())
        karta = self._karta()
        self.assertEqual(karta["stan"], "CZEKA")
        self.assertEqual(karta["moneta"], "SOL")
        wynik = execution_trader(
            {
                "moneta": "BONK",
                "akcja": "KUP",
                "status": "ZATWIERDZONA_NIEWYSLANA",
                "wyslano_on_chain": "nie",
                "udzial_kapitalu": "0.05",
                "kwota_usd": "50.00",
            },
            czytaj_stan=False,
        )
        self.assertFalse(wynik["wykonano"])
        self.assertIn("wyłącznie SOL", wynik["powod"])
        html = Path(stanowisko.__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn("Scout nie uprawnia do handlu innymi tokenami", html)

    def test_sygnal_nie_oznacza_zlecenia_i_dry_run(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja = stanowisko._cykl_cen()
        karta = self._karta()
        self.assertEqual(karta["stan"], "SYGNAŁ")
        self.assertFalse(karta["wykonanie"]["wykonano"])
        self.assertEqual(karta["zapis"]["stan"], "CZEKA")
        self.assertEqual(karta["dry_run"], True)
        self.assertEqual(karta["wyslano_on_chain"], WYSLANO_ON_CHAIN)
        self.assertEqual(karta["wyplaty"], "ZAKAZANE")
        self.assertEqual(len(self._wiersze_dziennika()), 0)
        widok = snapshot()
        self.assertEqual(widok["limity"]["wyslano_on_chain"], "nie")
        nazwy = [agent["nazwa"] for agent in widok["agenci"]]
        self.assertIn("Sniper", nazwy)
        self.assertEqual(nazwy.count("Sniper"), 1)
        self.assertIn("Scout", nazwy)
        self.assertIn("Quant Candle", nazwy)
        self.assertIn("ExecutionTrader", nazwy)
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8") + Path(
            stanowisko.__file__
        ).with_name("app.py").read_text(encoding="utf-8")
        self.assertNotIn("send_transaction", kod)
        self.assertNotIn("sign_transaction", kod)
        self.assertIn('WYSLANO_ON_CHAIN = "nie"', Path(stanowisko.__file__).read_text(encoding="utf-8"))
        self.assertIn("decyzja_luki", inspect.getsource(stanowisko._cykl_cen))
        self.assertNotIn("decyzja_monety", inspect.getsource(stanowisko._cykl_cen))
        wynik = stanowisko._obsluz_decyzje_sol(decyzja)
        self.assertTrue(wynik["wykonano"])
        po = self._karta()
        self.assertEqual(po["decyzja"]["id_decyzji"], decyzja["id_decyzji"])
        self.assertEqual(po["zapis"]["stan"], "ZAPISANO")
        self.assertEqual(po["wykonanie"]["stan"], "WYKONANO")
        self.assertTrue(po["wykonanie"]["wykonano"])
        self.assertEqual(po["wyslano_on_chain"], "nie")

    def test_ograniczenie_portfela_czeka(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        pierwsza = stanowisko._cykl_cen()
        self.assertTrue(stanowisko._obsluz_decyzje_sol(pierwsza)["wykonano"])
        stanowisko._cooldown.clear()
        self._wstaw_ceny(99.5, (100.0, 100.0, 100.0))
        druga = stanowisko._cykl_cen()
        self.assertIsNotNone(druga)
        self.assertEqual(druga["akcja"], "KUP")
        self.assertEqual(self._karta()["stan"], "SYGNAŁ")
        wynik = stanowisko._obsluz_decyzje_sol(druga)
        self.assertFalse(wynik["wykonano"])
        self.assertIn("już otwarta", wynik["powod"])
        karta = self._karta()
        self.assertEqual(karta["stan"], "CZEKA")
        self.assertIn("już otwarta", karta["powod"])
        self.assertEqual(karta["zapis"]["stan"], "ZAPISANO")
        self.assertEqual(karta["wykonanie"]["stan"], "POMINIETO")
        self.assertFalse(karta["wykonanie"]["wykonano"])

    def test_karta_aktualizuje_gdy_strategia_zwraca_none(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        self.assertIsNotNone(stanowisko._cykl_cen())
        self.assertEqual(self._karta()["stan"], "SYGNAŁ")
        self._wstaw_ceny(99.9, (100.0, 100.0, 100.0))
        self.assertIsNone(stanowisko._cykl_cen())
        karta = self._karta()
        self.assertEqual(karta["stan"], "CZEKA")
        self.assertIn("Brak okazji", karta["powod"])
        self.assertIsNone(karta["decyzja"])

    def test_ten_sam_id_w_nowym_procesie_nie_zapisuje_ponownie(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja)
        pierwsze = stanowisko.zapisz_decyzje(decyzja)
        self.assertFalse(pierwsze.get("_zapis_pominiety"))
        self.assertIn("id_decyzji", self._dziennik.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(len(self._wiersze_dziennika()), 1)
        identyfikator = decyzja["id_decyzji"]
        kwota = decyzja["kwota_usd"]

        kod = "\n".join((
            "import json, sys",
            "from pathlib import Path",
            "import stanowisko",
            "sciezka = Path(sys.argv[1])",
            "wiersz = json.loads(sys.argv[2])",
            "wynik = stanowisko.zapisz_decyzje(wiersz, sciezka)",
            "print(json.dumps({",
            "    'pominiety': bool(wynik.get('_zapis_pominiety')),",
            "    'sprzeczny': bool(wynik.get('_zapis_sprzeczny')),",
            "    'id': wynik.get('id_decyzji'),",
            "    'kwota': wynik.get('kwota_usd'),",
            "}))",
        ))
        uruchom = subprocess.run(
            [
                sys.executable,
                "-c",
                kod,
                str(self._dziennik),
                json.dumps(decyzja),
            ],
            cwd=str(Path(stanowisko.__file__).resolve().parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(uruchom.returncode, 0, uruchom.stderr)
        dane = json.loads(uruchom.stdout.strip().splitlines()[-1])
        self.assertTrue(dane["pominiety"])
        self.assertFalse(dane["sprzeczny"])
        self.assertEqual(dane["id"], identyfikator)
        self.assertEqual(dane["kwota"], kwota)
        wiersze = self._wiersze_dziennika()
        self.assertEqual(len(wiersze), 1)
        self.assertEqual(wiersze[0]["id_decyzji"], identyfikator)
        self.assertEqual(wiersze[0]["kwota_usd"], kwota)

        stare_pola = [pole for pole in stanowisko.POLA_DZIENNIKA if pole != "id_decyzji"]
        stary = {
            "czas_utc": "2026-11-01T00:00:00+00:00",
            "moneta": "SOL",
            "akcja": "KUP",
            "udzial_kapitalu": "0.0500",
            "kwota_usd": "50.00",
            "poslizg_max": "0.0150",
            "stop_loss": "-0.0500",
            "status": "ZATWIERDZONA_NIEWYSLANA",
            "wyslano_on_chain": "nie",
            "uzasadnienie": "stary wpis bez id_decyzji",
        }
        archiwum = Path(self._tmp.name) / "stara_historia.csv"
        with archiwum.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=stare_pola, lineterminator="\n")
            writer.writeheader()
            writer.writerow(stary)
        stanowisko.reset_sniper()
        nowa = stanowisko._wiersz_decyzji(
            "SOL", "KUP", 0.05, 50.0, "ZATWIERDZONA", "nowy wpis po migracji",
        )
        stanowisko.zapisz_decyzje(nowa, archiwum)
        tekst = archiwum.read_text(encoding="utf-8")
        self.assertIn("stary wpis bez id_decyzji", tekst)
        self.assertIn("id_decyzji", tekst.splitlines()[0])
        with archiwum.open(encoding="utf-8", newline="") as handle:
            historia = list(csv.DictReader(handle))
        self.assertEqual(len(historia), 2)
        self.assertEqual(historia[0]["uzasadnienie"], "stary wpis bez id_decyzji")
        self.assertEqual(historia[1]["id_decyzji"], nowa["id_decyzji"])
        stanowisko.reset_sniper()
        pominiety = stanowisko.zapisz_decyzje(dict(stary), archiwum)
        self.assertTrue(pominiety.get("_zapis_pominiety"))
        with archiwum.open(encoding="utf-8", newline="") as handle:
            self.assertEqual(len(list(csv.DictReader(handle))), 2)

    def test_sprzeczna_tresc_tego_samego_id_odrzuca_przed_wykonaniem(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja)
        self.assertEqual(decyzja["akcja"], "KUP")
        self.assertEqual(decyzja["kwota_usd"], "50.00")
        self.assertEqual(decyzja["udzial_kapitalu"], "0.0500")
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0), wiek=SWIEZOSC_S + 0.6)
        wywolania = []
        oryginal = stanowisko.execution_trader

        def szpieg(wiersz, *args, **kwargs):
            wywolania.append({
                "id_decyzji": wiersz.get("id_decyzji"),
                "kwota_usd": wiersz.get("kwota_usd"),
                "udzial_kapitalu": wiersz.get("udzial_kapitalu"),
            })
            return oryginal(wiersz, *args, **kwargs)

        stanowisko.execution_trader = szpieg
        try:
            pierwsze = stanowisko._obsluz_decyzje_sol(decyzja)
            self.assertFalse(pierwsze["wykonano"])
            self.assertIn("nieświeża", pierwsze["powod"])
            self.assertEqual(len(wywolania), 1)
            wiersze = self._wiersze_dziennika()
            self.assertEqual(len(wiersze), 1)
            self.assertEqual(wiersze[0]["kwota_usd"], "50.00")
            self.assertAlmostEqual(snapshot()["portfel"]["ilosc_sol"], 0.0)

            self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
            sprzeczna = {
                **decyzja,
                "udzial_kapitalu": "0.1000",
                "kwota_usd": "100.00",
            }
            drugie = stanowisko._obsluz_decyzje_sol(sprzeczna)
            self.assertFalse(drugie["wykonano"])
            self.assertEqual(drugie["kontrola"], "BLOKADA")
            self.assertIn("Sprzeczna treść", drugie["powod"])
            self.assertIn("Odrzucono przed wykonaniem", drugie["powod"])
            self.assertIn("50.00 USD", drugie["powod"])
            self.assertIn("100.00 USD", drugie["powod"])
            self.assertIn("0.0500", drugie["powod"])
            self.assertIn("0.1000", drugie["powod"])
            self.assertEqual(len(wywolania), 1)
            wiersze = self._wiersze_dziennika()
            self.assertEqual(len(wiersze), 1)
            self.assertEqual(wiersze[0]["kwota_usd"], "50.00")
            self.assertEqual(wiersze[0]["udzial_kapitalu"], "0.0500")
            self.assertAlmostEqual(snapshot()["portfel"]["ilosc_sol"], 0.0)
            self.assertAlmostEqual(snapshot()["portfel"]["gotowka_usd"], 1000.0)
            karta = self._karta()
            self.assertEqual(karta["stan"], "BLOKADA")
            self.assertEqual(karta["zapis"]["stan"], "BLOKADA")
            self.assertEqual(karta["wykonanie"]["stan"], "BLOKADA")
            self.assertFalse(karta["wykonanie"]["wykonano"])
            self.assertEqual(karta["decyzja"]["kwota_usd"], "50.00")

            bezposrednio = oryginal(sprzeczna)
            self.assertFalse(bezposrednio["wykonano"])
            self.assertIn("Sprzeczna treść", bezposrednio["powod"])
            self.assertAlmostEqual(snapshot()["portfel"]["ilosc_sol"], 0.0)
        finally:
            stanowisko.execution_trader = oryginal

    def test_identyczne_ponowienie_po_nieswiezych_cenach_wykonuje_zapisane(self):
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja = stanowisko._cykl_cen()
        self.assertEqual(decyzja["kwota_usd"], "50.00")
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0), wiek=SWIEZOSC_S + 0.6)
        wywolania = []
        oryginal = stanowisko.execution_trader

        def szpieg(wiersz, *args, **kwargs):
            wywolania.append({
                "kwota_usd": wiersz.get("kwota_usd"),
                "udzial_kapitalu": wiersz.get("udzial_kapitalu"),
            })
            return oryginal(wiersz, *args, **kwargs)

        stanowisko.execution_trader = szpieg
        try:
            pierwsze = stanowisko._obsluz_decyzje_sol(decyzja)
            self.assertFalse(pierwsze["wykonano"])
            self.assertIn("nieświeża", pierwsze["powod"])
            self.assertEqual(len(self._wiersze_dziennika()), 1)

            self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
            drugie = stanowisko._obsluz_decyzje_sol(decyzja)
            self.assertTrue(drugie["wykonano"])
            self.assertEqual(len(wywolania), 2)
            self.assertEqual(wywolania[-1]["kwota_usd"], "50.00")
            self.assertEqual(wywolania[-1]["udzial_kapitalu"], "0.0500")
            wiersze = self._wiersze_dziennika()
            self.assertEqual(len(wiersze), 1)
            self.assertEqual(wiersze[0]["kwota_usd"], "50.00")
            portfel = snapshot()["portfel"]
            self.assertGreater(portfel["ilosc_sol"], 0.4)
            self.assertLess(portfel["ilosc_sol"], 0.6)
            self.assertGreater(portfel["gotowka_usd"], 940.0)
            self.assertLess(portfel["gotowka_usd"], 960.0)
            karta = self._karta()
            self.assertEqual(karta["zapis"]["stan"], "POMINIETO")
            self.assertTrue(karta["wykonanie"]["wykonano"])

            trzecie = stanowisko._obsluz_decyzje_sol(decyzja)
            self.assertFalse(trzecie["wykonano"])
            self.assertIn("już wykonana", trzecie["powod"])
            self.assertEqual(len(self._wiersze_dziennika()), 1)
            self.assertAlmostEqual(snapshot()["portfel"]["ilosc_sol"], portfel["ilosc_sol"])
        finally:
            stanowisko.execution_trader = oryginal

    def _stare_pola_dziennika(self):
        return [pole for pole in stanowisko.POLA_DZIENNIKA if pole != "id_decyzji"]

    def _stary_wiersz_dziennika(self, uzasadnienie, **nadpisania):
        wiersz = {
            "czas_utc": "2026-11-01T00:00:00+00:00",
            "moneta": "SOL",
            "akcja": "KUP",
            "udzial_kapitalu": "0.0500",
            "kwota_usd": "50.00",
            "poslizg_max": "0.0150",
            "stop_loss": "-0.0500",
            "status": "ZATWIERDZONA_NIEWYSLANA",
            "wyslano_on_chain": "nie",
            "uzasadnienie": uzasadnienie,
        }
        wiersz.update(nadpisania)
        return wiersz

    def _zapisz_stary_dziennik(self, sciezka, wiersze):
        pola = self._stare_pola_dziennika()
        with sciezka.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=pola, lineterminator="\n")
            writer.writeheader()
            for wiersz in wiersze:
                writer.writerow(wiersz)

    def _tmp_migracji(self, sciezka):
        return list(sciezka.parent.glob("." + sciezka.name + ".*.tmp"))

    def test_blad_zapisu_migracji_zostawia_oryginal_bajt_po_bajcie(self):
        stare = [
            self._stary_wiersz_dziennika("pierwszy stary wpis"),
            self._stary_wiersz_dziennika(
                "drugi stary wpis",
                czas_utc="2026-11-01T00:01:00+00:00",
            ),
        ]
        self._zapisz_stary_dziennik(self._dziennik, stare)
        oryginal = self._dziennik.read_bytes()
        self.assertNotIn(b"id_decyzji", oryginal.splitlines()[0])
        nowa = stanowisko._wiersz_decyzji(
            "SOL", "KUP", 0.05, 50.0, "ZATWIERDZONA", "nie powinno wejść",
        )

        def boom(_handle, _tresc):
            raise OSError(errno.ENOSPC, "No space left on device")

        with mock.patch.object(stanowisko, "_zapisz_migracje_dziennika", boom):
            with mock.patch.object(os, "replace") as zastep:
                with self.assertRaises(OSError) as ctx:
                    stanowisko.dopisz_dziennik(nowa, self._dziennik)
                zastep.assert_not_called()
        self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertEqual(self._dziennik.read_bytes(), oryginal)
        self.assertEqual(self._tmp_migracji(self._dziennik), [])

    def test_poprawna_migracja_zachowuje_wpisy_i_dodaje_id_decyzji(self):
        stare = [
            self._stary_wiersz_dziennika("pierwszy stary wpis"),
            self._stary_wiersz_dziennika(
                "drugi stary wpis",
                czas_utc="2026-11-01T00:01:00+00:00",
                kwota_usd="25.00",
                udzial_kapitalu="0.0250",
            ),
        ]
        self._zapisz_stary_dziennik(self._dziennik, stare)
        stare_linie = self._dziennik.read_text(encoding="utf-8").splitlines()
        nowa = stanowisko._wiersz_decyzji(
            "SOL", "KUP", 0.05, 50.0, "ZATWIERDZONA", "nowy wpis po migracji",
        )
        zastepienia = []
        oryg_zastep = stanowisko._zastap_dziennik_atomowo

        def szpieg_zastep(sciezka, tresc):
            zastepienia.append(1)
            return oryg_zastep(sciezka, tresc)

        with mock.patch.object(
            stanowisko, "_zastap_dziennik_atomowo", side_effect=szpieg_zastep,
        ):
            stanowisko.dopisz_dziennik(nowa, self._dziennik)
            self.assertEqual(len(zastepienia), 1)
            druga = stanowisko._wiersz_decyzji(
                "SOL", "SPRZEDAJ", 0.05, 50.0, "ZATWIERDZONA", "dopisanie bez przepisania",
            )
            stanowisko.dopisz_dziennik(druga, self._dziennik)
            self.assertEqual(len(zastepienia), 1)

        linie = self._dziennik.read_text(encoding="utf-8").splitlines()
        self.assertEqual(linie[0], ",".join(stanowisko.POLA_DZIENNIKA))
        self.assertIn("id_decyzji", linie[0])
        self.assertEqual(linie[1:3], stare_linie[1:3])
        wiersze = self._wiersze_dziennika()
        self.assertEqual(len(wiersze), 4)
        self.assertEqual(
            [wiersz["uzasadnienie"] for wiersz in wiersze[:3]],
            ["pierwszy stary wpis", "drugi stary wpis", "nowy wpis po migracji"],
        )
        self.assertEqual(wiersze[2]["id_decyzji"], nowa["id_decyzji"])
        self.assertEqual(wiersze[3]["uzasadnienie"], "dopisanie bez przepisania")
        self.assertEqual(self._tmp_migracji(self._dziennik), [])

    def test_po_migracji_restart_deduplikuje_i_blokuje_sprzeczna_tresc(self):
        stare = [
            self._stary_wiersz_dziennika("historia sprzed id"),
            self._stary_wiersz_dziennika(
                "druga historia sprzed id",
                czas_utc="2026-11-01T00:02:00+00:00",
            ),
        ]
        self._zapisz_stary_dziennik(self._dziennik, stare)
        nowa = stanowisko._wiersz_decyzji(
            "SOL", "KUP", 0.05, 50.0, "ZATWIERDZONA", "zapisana po migracji",
        )
        stanowisko.zapisz_decyzje(nowa, self._dziennik)
        wiersze = self._wiersze_dziennika()
        self.assertEqual(len(wiersze), 3)
        self.assertEqual(wiersze[0]["uzasadnienie"], "historia sprzed id")
        self.assertEqual(wiersze[2]["id_decyzji"], nowa["id_decyzji"])
        self.assertEqual(wiersze[2]["kwota_usd"], "50.00")

        stanowisko.reset_sniper()
        pominiety = stanowisko.zapisz_decyzje(dict(nowa), self._dziennik)
        self.assertTrue(pominiety.get("_zapis_pominiety"))
        self.assertFalse(pominiety.get("_zapis_sprzeczny"))
        self.assertEqual(pominiety.get("kwota_usd"), "50.00")
        self.assertEqual(len(self._wiersze_dziennika()), 3)

        stanowisko.reset_sniper()
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        stanowisko._ustaw_sniper(
            "SYGNAŁ",
            "Ponowienie z inną kwotą.",
            decyzja=stanowisko._widok_decyzji_sniper(nowa),
        )
        wywolania = []
        oryginal = stanowisko.execution_trader

        def szpieg(wiersz, *args, **kwargs):
            wywolania.append(wiersz.get("kwota_usd"))
            return oryginal(wiersz, *args, **kwargs)

        stanowisko.execution_trader = szpieg
        try:
            sprzeczna = {**nowa, "udzial_kapitalu": "0.1000", "kwota_usd": "100.00"}
            wynik = stanowisko._obsluz_decyzje_sol(sprzeczna)
            self.assertFalse(wynik["wykonano"])
            self.assertEqual(wynik["kontrola"], "BLOKADA")
            self.assertIn("Sprzeczna treść", wynik["powod"])
            self.assertIn("50.00 USD", wynik["powod"])
            self.assertIn("100.00 USD", wynik["powod"])
            self.assertEqual(wywolania, [])
        finally:
            stanowisko.execution_trader = oryginal

        wiersze = self._wiersze_dziennika()
        self.assertEqual(len(wiersze), 3)
        self.assertEqual(wiersze[0]["uzasadnienie"], "historia sprzed id")
        self.assertEqual(wiersze[1]["uzasadnienie"], "druga historia sprzed id")
        self.assertEqual(wiersze[2]["kwota_usd"], "50.00")
        self.assertEqual(wiersze[2]["id_decyzji"], nowa["id_decyzji"])
        self.assertAlmostEqual(snapshot()["portfel"]["ilosc_sol"] or 0.0, 0.0)
        karta = self._karta()
        self.assertEqual(karta["stan"], "BLOKADA")
        self.assertEqual(karta["zapis"]["stan"], "BLOKADA")


if __name__ == "__main__":
    unittest.main()
