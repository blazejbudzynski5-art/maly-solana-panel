import csv
import inspect
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

import stanowisko
from stanowisko import (
    MAX_POSLIZG,
    STOP_LOSS,
    SWIEZOSC_S,
    WYSLANO_ON_CHAIN,
    decyzja_luki,
    execution_trader,
    ocen_shield,
    snapshot,
    zlecenie_probne,
)


def _swieze(cena, host, teraz, wiek=0.2):
    return {
        "cena": cena,
        "pobrano": teraz - wiek,
        "blad": "",
        "host": host,
        "nieudane": False,
    }


def _wypelnij_cache(teraz, wiek=0.2, cena=100.0):
    for nazwa, host in (
        ("Jupiter", "lite-api.jup.ag"),
        ("Binance", "binance"),
        ("OKX", "okx"),
        ("Kraken", "kraken"),
    ):
        stanowisko._cache[nazwa] = _swieze(cena, host, teraz, wiek)


def _radar_ok(jup=100.0, cex=(100.2, 100.2, 100.2), teraz=20_000.0, wiek=0.2):
    ceny = {"Jupiter": _swieze(jup, "lite-api.jup.ag", teraz, wiek)}
    for nazwa, cena in zip(("Binance", "OKX", "Kraken"), cex):
        ceny[nazwa] = _swieze(cena, nazwa.lower(), teraz, wiek)
    return stanowisko.validator(ceny, teraz=teraz)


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


def _decyzja(akcja="KUP", udzial=0.05, kapital=1000.0, uzasadnienie="decyzja testowa ExecutionTrader"):
    return stanowisko._wiersz_decyzji(
        "SOL",
        akcja,
        udzial,
        udzial * kapital,
        "ZATWIERDZONA",
        uzasadnienie,
    )


class TestExecutionTraderPortfel(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._sciezka = Path(self._tmp.name) / "portfel.json"
        self._dziennik = Path(self._tmp.name) / "uzasadnienia.csv"
        self._saved = {}
        for nazwa in (
            "PANEL_PORTFEL",
            "PANEL_PROWIZJA",
            "PANEL_POSLIZG_SYMULACJI",
            "PANEL_KAPITAL_USD",
            "PANEL_DZIENNIK",
        ):
            self._saved[nazwa] = os.environ.get(nazwa)
        os.environ["PANEL_PORTFEL"] = str(self._sciezka)
        os.environ["PANEL_PROWIZJA"] = "0"
        os.environ["PANEL_POSLIZG_SYMULACJI"] = "0"
        os.environ["PANEL_KAPITAL_USD"] = "1000"
        os.environ["PANEL_DZIENNIK"] = str(self._dziennik)
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        stanowisko._state.pop("execution", None)
        stanowisko._cooldown.clear()

    def tearDown(self):
        for nazwa, wartosc in self._saved.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        self._tmp.cleanup()

    def _wykonaj(self, wiersz, radar=None, shield=None, **kwargs):
        return execution_trader(
            wiersz,
            radar=radar if radar is not None else _radar_ok(),
            shield=shield if shield is not None else _shield_bazowy(),
            kapital=1000.0,
            sciezka=self._sciezka,
            czytaj_stan=False,
            **kwargs,
        )

    def test_kup_otwiera_jedna_pozycje_sol(self):
        przed_http = stanowisko._liczniki["pobrania"]
        przed_cg = stanowisko._liczniki["coingecko_zapytania"]
        wiersz = _decyzja("KUP", 0.05)
        wynik = self._wykonaj(wiersz)
        self.assertTrue(wynik["wykonano"])
        self.assertEqual(wynik["wyslano_on_chain"], "nie")
        self.assertEqual(wynik["akcja"], "KUP")
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertFalse(widok["blokada"])
        self.assertAlmostEqual(widok["gotowka_usd"], 950.0)
        self.assertAlmostEqual(widok["ilosc_sol"], 0.5)
        self.assertAlmostEqual(widok["cena_wejscia"], 100.0)
        self.assertAlmostEqual(widok["wartosc_pozycji_usd"], 50.0)
        self.assertAlmostEqual(widok["wynik_niezrealizowany_usd"], 0.0)
        self.assertAlmostEqual(widok["wynik_zrealizowany_usd"], 0.0)
        self.assertAlmostEqual(widok["koszty_usd"], 0.0)
        self.assertAlmostEqual(widok["gotowka_usd"], 950.0)
        self.assertGreaterEqual(widok["gotowka_usd"], 0.0)
        self.assertEqual(stanowisko._liczniki["pobrania"], przed_http)
        self.assertEqual(stanowisko._liczniki["coingecko_zapytania"], przed_cg)
        self.assertEqual(WYSLANO_ON_CHAIN, "nie")

        drugie = self._wykonaj(_decyzja("KUP", 0.10))
        self.assertFalse(drugie["wykonano"])
        self.assertIn("już otwarta", drugie["powod"])
        po = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(po["ilosc_sol"], 0.5)
        self.assertAlmostEqual(po["gotowka_usd"], 950.0)

    def test_sprzedaj_zamyka_posiadane_sol(self):
        self._wykonaj(_decyzja("KUP", 0.05))
        duza_sprzedaz = _decyzja("SPRZEDAJ", 0.35)
        wynik = self._wykonaj(duza_sprzedaz)
        self.assertTrue(wynik["wykonano"])
        self.assertEqual(wynik["wyslano_on_chain"], "nie")
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        self.assertIsNone(widok["cena_wejscia"])
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)
        self.assertAlmostEqual(widok["wynik_zrealizowany_usd"], 0.0)
        self.assertGreaterEqual(widok["gotowka_usd"], 0.0)

    def test_koszty_prowizji_i_poslizgu(self):
        os.environ["PANEL_PROWIZJA"] = "0.01"
        os.environ["PANEL_POSLIZG_SYMULACJI"] = "0.01"
        stanowisko._portfel_gotowy = False
        wynik = self._wykonaj(_decyzja("KUP", 0.05))
        self.assertTrue(wynik["wykonano"])
        self.assertAlmostEqual(wynik["cena_fill"], 101.0)
        widok = stanowisko.widok_portfela(_radar_ok())
        # qty = 50 / 100 = 0.5; fill 101; notional 50.5; prowizja 0.505
        self.assertAlmostEqual(widok["ilosc_sol"], 0.5)
        self.assertAlmostEqual(widok["gotowka_usd"], 948.995, places=6)
        self.assertAlmostEqual(widok["cena_wejscia"], 101.0)
        self.assertGreater(widok["koszty_usd"], 0.0)
        self.assertGreaterEqual(widok["gotowka_usd"], 0.0)
        sprzedaz = self._wykonaj(_decyzja("SPRZEDAJ", 0.05))
        self.assertTrue(sprzedaz["wykonano"])
        po = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(po["ilosc_sol"], 0.0)
        self.assertAlmostEqual(po["gotowka_usd"], 998.0, places=6)
        self.assertGreaterEqual(po["gotowka_usd"], 0.0)
        self.assertAlmostEqual(po["wynik_zrealizowany_usd"], -2.0, places=6)
        self.assertGreater(po["koszty_usd"], widok["koszty_usd"])

    def test_brak_konfiguracji_kosztow_blokuje_otwarcie(self):
        os.environ.pop("PANEL_PROWIZJA", None)
        os.environ.pop("PANEL_POSLIZG_SYMULACJI", None)
        wynik = self._wykonaj(_decyzja("KUP", 0.05))
        self.assertFalse(wynik["wykonano"])
        self.assertIn("konfiguracji", wynik["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        self.assertFalse(widok["koszty_skonfigurowane"])

    def test_sprzedaj_bez_pozycji_nie_otwiera_shorta(self):
        wynik = self._wykonaj(_decyzja("SPRZEDAJ", 0.05))
        self.assertFalse(wynik["wykonano"])
        self.assertIn("short", wynik["powod"].lower())
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)

    def test_brak_gotowki_nie_otwiera_i_nie_idzie_ponizej_zera(self):
        stanowisko._laduj_portfel(self._sciezka, wymus=True)
        stanowisko._portfel["gotowka_usd"] = 10.0
        wynik = self._wykonaj(_decyzja("KUP", 0.05))
        self.assertFalse(wynik["wykonano"])
        self.assertIn("gotówk", wynik["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["gotowka_usd"], 10.0)
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        self.assertGreaterEqual(widok["gotowka_usd"], 0.0)

    def test_blokada_validatora(self):
        teraz = 30_000.0
        radar = _radar_ok(teraz=teraz, wiek=SWIEZOSC_S + 0.8)
        self.assertEqual(radar["validator"]["kontrola"], "BLOKADA")
        przed_http = stanowisko._liczniki["pobrania"]
        wynik = self._wykonaj(_decyzja("KUP", 0.05), radar=radar)
        self.assertFalse(wynik["wykonano"])
        self.assertIn("nieświeża", wynik["powod"])
        self.assertEqual(stanowisko._liczniki["pobrania"], przed_http)
        widok = stanowisko.widok_portfela(radar)
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)

    def test_blokada_risk_engine_i_shield(self):
        honeypot = _shield_blokada()
        self.assertEqual(honeypot["werdykt"], "BLOKADA")
        wynik = self._wykonaj(_decyzja("KUP", 0.05), shield=honeypot)
        self.assertFalse(wynik["wykonano"])
        self.assertIn("Shield", wynik["powod"])
        za_duzy = _decyzja("KUP", 0.5)
        limit = self._wykonaj(za_duzy)
        self.assertFalse(limit["wykonano"])
        self.assertIn("35%", limit["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)

    def test_powtorzona_decyzja_nie_wykonuje_ponownie(self):
        wiersz = _decyzja("KUP", 0.05)
        pierwsze = self._wykonaj(wiersz)
        self.assertTrue(pierwsze["wykonano"])
        self._wykonaj(_decyzja("SPRZEDAJ", 0.05))
        powtorzone = self._wykonaj(wiersz)
        self.assertFalse(powtorzone["wykonano"])
        self.assertIn("już wykonana", powtorzone["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)

    def test_restart_zachowuje_stan_i_identyfikatory(self):
        wiersz = _decyzja("KUP", 0.05)
        wynik = self._wykonaj(wiersz)
        self.assertTrue(wynik["wykonano"])
        self.assertTrue(self._sciezka.is_file())
        identyfikator = wynik["id_decyzji"]
        gotowka = stanowisko.widok_portfela(_radar_ok())["gotowka_usd"]
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        stanowisko._laduj_portfel(self._sciezka, wymus=True)
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["gotowka_usd"], gotowka)
        self.assertAlmostEqual(widok["ilosc_sol"], 0.5)
        self.assertIn(identyfikator, stanowisko._portfel["wykonane_id"])
        powtorzone = self._wykonaj(wiersz)
        self.assertFalse(powtorzone["wykonano"])
        self.assertIn("już wykonana", powtorzone["powod"])

    def test_uszkodzony_stan_blokuje_zamiast_resetowac_saldo(self):
        self._wykonaj(_decyzja("KUP", 0.05))
        self._sciezka.write_text("{to nie jest portfel", encoding="utf-8")
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        stanowisko._laduj_portfel(self._sciezka, wymus=True)
        self.assertTrue(stanowisko._portfel_blad)
        self.assertIsNone(stanowisko._portfel)
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertTrue(widok["blokada"])
        self.assertIsNone(widok["gotowka_usd"])
        self.assertNotEqual(widok["gotowka_usd"], 1000.0)
        wynik = self._wykonaj(_decyzja("KUP", 0.10))
        self.assertFalse(wynik["wykonano"])
        self.assertIn("zablokowane", wynik["powod"])
        self.assertIsNone(stanowisko._portfel)

    def test_zlecenie_probne_nie_zmienia_portfela(self):
        sciezka = Path(self._tmp.name) / "probne.csv"
        wiersz = zlecenie_probne(
            akcja="KUP",
            udzial=0.05,
            sciezka=sciezka,
            shield=_shield_bazowy(),
            radar=_radar_ok(),
            kapital=1000.0,
            czytaj_stan=False,
        )
        self.assertEqual(wiersz["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertTrue(wiersz["_probne"])
        wynik = self._wykonaj(wiersz)
        self.assertFalse(wynik["wykonano"])
        self.assertIn("nie zmienia portfela", wynik["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        with sciezka.open(encoding="utf-8", newline="") as handle:
            zapis = list(csv.DictReader(handle))
        self.assertEqual(len(zapis), 1)
        self.assertEqual(zapis[0]["wyslano_on_chain"], "nie")
        self.assertNotIn("execution_trader", inspect.getsource(zlecenie_probne))

    def test_historyczne_wpisy_dziennika_nie_otwieraja_pozycji(self):
        historyczna = _decyzja("KUP", 0.05)
        stanowisko.dopisz_dziennik(historyczna, self._dziennik)
        stanowisko._dziennik_gotowy = False
        stanowisko._dziennik.clear()
        stanowisko._laduj_dziennik()
        self.assertTrue(stanowisko._dziennik)
        widok = snapshot()["portfel"]
        self.assertAlmostEqual(widok["ilosc_sol"] or 0.0, 0.0)
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)
        self.assertNotIn("execution_trader", inspect.getsource(stanowisko._laduj_dziennik))

    def test_panel_pokazuje_obie_role(self):
        html = Path(stanowisko.__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="execution-karta"', html)
        self.assertIn('id="portfel-karta"', html)
        self.assertIn('id="portfel-tabela"', html)
        self.assertIn("ExecutionTrader:", html)
        self.assertIn("Portfolio Manager:", html)
        self.assertIn("Gotówka USD", html)
        self.assertIn("WYSLANO_ON_CHAIN=nie", html)
        widok = snapshot()
        nazwy = [agent["nazwa"] for agent in widok["agenci"]]
        self.assertIn("ExecutionTrader", nazwy)
        self.assertIn("Portfolio Manager", nazwy)
        self.assertIn("Validator", nazwy)
        self.assertIn("Risk Engine", nazwy)
        self.assertEqual(widok["execution"]["wyslano_on_chain"], "nie")
        self.assertEqual(widok["portfel"]["wyslano_on_chain"], "nie")
        self.assertEqual(widok["portfel"]["wyplaty"], "ZAKAZANE")
        self.assertIn("execution_trader", inspect.getsource(stanowisko._petla_cen))
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8")
        self.assertIn('WYSLANO_ON_CHAIN = "nie"', kod)
        self.assertNotIn("send_transaction", kod)
        self.assertNotIn('wyslano_on_chain = "tak"', kod)
        self.assertEqual(MAX_POSLIZG, 0.015)
        self.assertEqual(STOP_LOSS, -0.05)

    def test_cykl_cen_po_zapisie_idzie_do_execution_trader(self):
        radar = _radar_ok(jup=100.0, cex=(102.0, 102.0, 102.0), teraz=40_000.0)
        wiersz = decyzja_luki(radar, _shield_bazowy(), 1000.0, teraz=40_000.0)
        self.assertIsNotNone(wiersz)
        self.assertEqual(wiersz["status"], "ZATWIERDZONA_NIEWYSLANA")
        self.assertEqual(wiersz["wyslano_on_chain"], "nie")
        wynik = self._wykonaj(wiersz, radar=radar)
        self.assertTrue(wynik["wykonano"])
        self.assertEqual(wiersz["akcja"], "KUP")
        widok = stanowisko.widok_portfela(radar)
        self.assertGreater(widok["ilosc_sol"], 0.0)
        self.assertGreaterEqual(widok["gotowka_usd"], 0.0)
        self.assertLess(widok["gotowka_usd"], 1000.0)
        self.assertTrue(self._sciezka.is_file())
        self.assertNotIn(str(self._sciezka.resolve()), Path(stanowisko.__file__).resolve().parts)

    def test_czesciowa_sprzedaz_liczy_koszt_wejscia(self):
        os.environ["PANEL_PROWIZJA"] = "0.01"
        os.environ["PANEL_POSLIZG_SYMULACJI"] = "0.01"
        stanowisko._portfel_gotowy = False
        self.assertTrue(self._wykonaj(_decyzja("KUP", 0.05))["wykonano"])
        czesc = self._wykonaj(_decyzja("SPRZEDAJ", 0.025))
        self.assertTrue(czesc["wykonano"])
        po = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(po["ilosc_sol"], 0.25)
        self.assertAlmostEqual(po["wynik_zrealizowany_usd"], -1.0, places=6)
        self.assertAlmostEqual(po["gotowka_usd"], 973.4975, places=6)
        self.assertGreaterEqual(po["gotowka_usd"], 0.0)
        reszta = self._wykonaj(_decyzja("SPRZEDAJ", 0.05))
        self.assertTrue(reszta["wykonano"])
        koniec = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(koniec["ilosc_sol"], 0.0)
        self.assertAlmostEqual(koniec["gotowka_usd"], 998.0, places=6)
        self.assertAlmostEqual(koniec["wynik_zrealizowany_usd"], -2.0, places=6)

    def test_kwota_niezgodna_z_udzialem_i_kapitalem(self):
        wiersz = _decyzja("KUP", 0.05)
        wiersz["kwota_usd"] = "900"
        wynik = self._wykonaj(wiersz)
        self.assertFalse(wynik["wykonano"])
        self.assertIn("udziałem", wynik["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)

    def test_zastosowany_poslizg_nie_moze_przekroczyc_limitu(self):
        os.environ["PANEL_PROWIZJA"] = "0"
        os.environ["PANEL_POSLIZG_SYMULACJI"] = "0.02"
        wiersz = _decyzja("KUP", 0.05)
        self.assertAlmostEqual(float(wiersz["poslizg_max"]), 0.015)
        wynik = self._wykonaj(wiersz)
        self.assertFalse(wynik["wykonano"])
        self.assertIn("1,5%", wynik["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)

    def test_stare_przechodzi_nie_wykonuje_po_dziesieciu_sekundach(self):
        teraz = time.monotonic()
        stare = _radar_ok(teraz=teraz, wiek=0.2)
        self.assertEqual(stare["validator"]["kontrola"], "PRZECHODZI")
        zapis_cache = dict(stanowisko._cache)
        _wypelnij_cache(teraz, wiek=10.0)
        try:
            przed_http = stanowisko._liczniki["pobrania"]
            wynik = execution_trader(
                _decyzja("KUP", 0.05),
                radar=stare,
                shield=_shield_bazowy(),
                kapital=1000.0,
                sciezka=self._sciezka,
                czytaj_stan=True,
            )
            self.assertFalse(wynik["wykonano"])
            self.assertIn("nieświeża", wynik["powod"])
            self.assertEqual(stanowisko._liczniki["pobrania"], przed_http)
            widok = stanowisko.widok_portfela(_radar_ok())
            self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
        finally:
            stanowisko._cache.clear()
            stanowisko._cache.update(zapis_cache)

    def test_swieze_przed_oczekiwaniem_nieswieze_po_blokadzie(self):
        teraz = time.monotonic()
        zapis_cache = dict(stanowisko._cache)
        _wypelnij_cache(teraz, wiek=0.2)
        swiezy = stanowisko.validator(dict(stanowisko._cache), teraz=teraz)
        self.assertEqual(swiezy["validator"]["kontrola"], "PRZECHODZI")
        trzymam = threading.Event()
        zwolnij = threading.Event()
        wynik_box = []

        def blokuj():
            with stanowisko._portfel_lock:
                trzymam.set()
                zwolnij.wait(timeout=5)

        def run():
            wynik_box.append(
                execution_trader(
                    _decyzja("KUP", 0.05),
                    radar=swiezy,
                    shield=_shield_bazowy(),
                    kapital=1000.0,
                    sciezka=self._sciezka,
                    czytaj_stan=True,
                )
            )

        straznik = threading.Thread(target=blokuj)
        watek = threading.Thread(target=run)
        straznik.start()
        try:
            self.assertTrue(trzymam.wait(timeout=2))
            przed_http = stanowisko._liczniki["pobrania"]
            watek.start()
            time.sleep(0.05)
            self.assertTrue(watek.is_alive())
            _wypelnij_cache(time.monotonic(), wiek=10.0)
            zwolnij.set()
            watek.join(timeout=5)
            self.assertFalse(watek.is_alive())
            self.assertEqual(len(wynik_box), 1)
            wynik = wynik_box[0]
            self.assertFalse(wynik["wykonano"])
            self.assertIn("nieświeża", wynik["powod"])
            self.assertEqual(stanowisko._liczniki["pobrania"], przed_http)
            widok = stanowisko.widok_portfela(_radar_ok())
            self.assertAlmostEqual(widok["gotowka_usd"], 1000.0)
            self.assertAlmostEqual(widok["ilosc_sol"], 0.0)
            self.assertGreaterEqual(widok["gotowka_usd"], 0.0)
        finally:
            zwolnij.set()
            straznik.join(timeout=5)
            if watek.is_alive():
                watek.join(timeout=5)
            stanowisko._cache.clear()
            stanowisko._cache.update(zapis_cache)

    def test_niepelny_stan_bez_wykonane_id_blokuje(self):
        self.assertTrue(self._wykonaj(_decyzja("KUP", 0.05))["wykonano"])
        dane = json.loads(self._sciezka.read_text(encoding="utf-8"))
        self.assertIn("wykonane_id", dane)
        del dane["wykonane_id"]
        self._sciezka.write_text(json.dumps(dane), encoding="utf-8")
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        stanowisko._laduj_portfel(self._sciezka, wymus=True)
        self.assertTrue(stanowisko._portfel_blad)
        self.assertIsNone(stanowisko._portfel)
        wynik = self._wykonaj(_decyzja("KUP", 0.10))
        self.assertFalse(wynik["wykonano"])
        self.assertIn("zablokowane", wynik["powod"])

    def test_niepelny_stan_bez_wersji_blokuje(self):
        self.assertTrue(self._wykonaj(_decyzja("KUP", 0.05))["wykonano"])
        dane = json.loads(self._sciezka.read_text(encoding="utf-8"))
        del dane["wersja"]
        self._sciezka.write_text(json.dumps(dane), encoding="utf-8")
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        wynik = self._wykonaj(_decyzja("SPRZEDAJ", 0.05))
        self.assertFalse(wynik["wykonano"])
        self.assertIn("zablokowane", wynik["powod"])
        self.assertIsNone(stanowisko._portfel)

    def test_dwa_rowoczesne_wywolania_tego_samego_id(self):
        wiersz = _decyzja("KUP", 0.05)
        wyniki = [None, None]
        bariera = threading.Barrier(2)

        def run(indeks):
            bariera.wait(timeout=2)
            wyniki[indeks] = self._wykonaj(wiersz)

        watki = [
            threading.Thread(target=run, args=(0,)),
            threading.Thread(target=run, args=(1,)),
        ]
        for watek in watki:
            watek.start()
        for watek in watki:
            watek.join(timeout=5)
            self.assertFalse(watek.is_alive())
        self.assertTrue(all(item is not None for item in wyniki))
        wykonane = [item for item in wyniki if item["wykonano"]]
        pominiete = [item for item in wyniki if not item["wykonano"]]
        self.assertEqual(len(wykonane), 1)
        self.assertEqual(len(pominiete), 1)
        self.assertIn("już wykonana", pominiete[0]["powod"])
        widok = stanowisko.widok_portfela(_radar_ok())
        self.assertAlmostEqual(widok["ilosc_sol"], 0.5)
        self.assertAlmostEqual(widok["gotowka_usd"], 950.0)
        dane = json.loads(self._sciezka.read_text(encoding="utf-8"))
        self.assertEqual(dane["wykonane_id"].count(wiersz["id_decyzji"]), 1)


if __name__ == "__main__":
    unittest.main()
