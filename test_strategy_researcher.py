import inspect
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import URLError

import quant_candle
import stanowisko
import strategy_researcher
from stanowisko import SOL_MINT, SWIEZOSC_S, WYSLANO_ON_CHAIN

T0 = 1_700_000_100
DT = quant_candle.INTERWAL_SWIECY_S


def _wiersz(t, o, h, l, c, vwap="0", vol="1", count=1):
    return [t, str(o), str(h), str(l), str(c), str(vwap), str(vol), count]


def _payload(*swiece, last=None):
    wiersze = list(swiece)
    return {
        "error": [],
        "result": {
            "SOLUSD": wiersze,
            "last": last if last is not None else wiersze[-1][0],
        },
    }


def _otwarta(t=None):
    start = T0 + 20 * DT if t is None else t
    return _wiersz(start, 100, 101, 99, 100.5, "100.2", "3", 4)


def _doji(t, close=100.0):
    return _wiersz(t, close, close + 0.2, close - 0.2, close + 0.01)


def _mlot(t, close=100.0):
    return _wiersz(t, close, close + 0.1, close - 2.0, close + 0.1)


def _objecie_wzrost(t):
    poprzednia = _wiersz(t, 12, 12.2, 10.0, 10.5)
    biezaca = _wiersz(t + DT, 10.4, 13.0, 10.3, 12.6)
    return poprzednia, biezaca


def _objecie_spadek(t):
    poprzednia = _wiersz(t, 10.0, 12.0, 9.9, 11.5)
    biezaca = _wiersz(t + DT, 11.6, 11.7, 9.5, 9.8)
    return poprzednia, biezaca


def _normalna(t, close):
    return _wiersz(t, close - 0.4, close + 0.6, close - 0.5, close)


def _star(t, close=100.0):
    return _wiersz(t, close, close + 0.5, close, close + 0.1)


def _inside_po(t):
    poprzednia = _wiersz(t, 10, 12, 8, 10)
    biezaca = _wiersz(t + DT, 10, 11, 9, 10.2)
    return poprzednia, biezaca


def _outside_po(t):
    poprzednia = _wiersz(t, 10, 12, 8, 10)
    biezaca = _wiersz(t + DT, 10, 13, 7, 10.2)
    return poprzednia, biezaca


def _zamkniete(wiersze, teraz=None):
    teraz = T0 + 40 * DT if teraz is None else teraz
    return quant_candle.przygotuj_zamkniete(wiersze, teraz=teraz, usun_ostatnia=False)["swiece"]


class TestStrategyResearcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        os.environ["PANEL_DZIENNIK"] = str(Path(cls._tmp.name) / "uzasadnienia.csv")
        os.environ["PANEL_PORTFEL"] = str(Path(cls._tmp.name) / "portfel.json")
        stanowisko._dziennik_gotowy = False
        stanowisko._dziennik.clear()
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""

    @classmethod
    def tearDownClass(cls):
        stanowisko.stop()
        cls._tmp.cleanup()

    def setUp(self):
        stanowisko.reset_quant_candle()
        stanowisko.reset_strategy_researcher()
        stanowisko.reset_sniper()
        stanowisko._zamknij_utrzymane()
        stanowisko._ostatnie_zadanie_kraken = None
        stanowisko._cooldown.clear()

    def _cztery(self, url, timeout=1):
        if "OHLC" in url:
            raise AssertionError("porównanie cen nie woła OHLC: " + url)
        if "jup.ag" in url:
            return {SOL_MINT: {"usdPrice": 100}}
        if "binance" in url:
            return {"price": "101"}
        if "okx.com" in url:
            return {"data": [{"last": "102"}]}
        if "kraken.com" in url:
            return {"error": [], "result": {"SOLUSD": {"c": ["103", "1"]}}}
        raise AssertionError(url)

    def _wstaw_ceny(self, jup, cex, wiek=0.1):
        teraz = time.monotonic()
        ceny = {
            "Jupiter": {
                "cena": jup,
                "pobrano": teraz - wiek,
                "blad": "",
                "nieudane": False,
                "host": "lite-api.jup.ag",
            },
        }
        for nazwa, cena in zip(("Binance", "OKX", "Kraken"), cex):
            ceny[nazwa] = {
                "cena": cena,
                "pobrano": teraz - wiek,
                "blad": "",
                "nieudane": False,
                "host": nazwa.lower(),
            }
        stanowisko._cache.clear()
        stanowisko._cache.update(ceny)
        return ceny

    def test_rozpoznawanie_nie_korzysta_z_przyszlych_danych(self):
        wiersze = [
            _doji(T0, 100),
            _mlot(T0 + DT, 101),
            _normalna(T0 + 2 * DT, 102),
            _normalna(T0 + 3 * DT, 103),
        ]
        swiece = _zamkniete(wiersze)
        self.assertEqual(quant_candle.rozpoznaj_formacje(swiece)["formacja"], "brak")
        self.assertEqual(quant_candle.rozpoznaj_formacje(swiece[:2])["formacja"], "mlot")
        w_chwili_0 = strategy_researcher.rozpoznaj_w_chwili(swiece, 0)
        self.assertEqual(w_chwili_0["formacja"], "doji")
        self.assertNotEqual(w_chwili_0["formacja"], "mlot")
        w_chwili_1 = strategy_researcher.rozpoznaj_w_chwili(swiece, 1)
        self.assertEqual(w_chwili_1["formacja"], "mlot")

        widziane = []
        oryginal = quant_candle.rozpoznaj_formacje

        def szpieg(prefiks, interwal_s=DT):
            widziane.append([item["czas"] for item in prefiks])
            return oryginal(prefiks, interwal_s)

        quant_candle.rozpoznaj_formacje = szpieg
        try:
            strategy_researcher.zbadaj_formacje(swiece)
        finally:
            quant_candle.rozpoznaj_formacje = oryginal
        self.assertEqual(len(widziane), len(swiece))
        for indeks, czasy in enumerate(widziane):
            self.assertEqual(czasy, [item["czas"] for item in swiece[: indeks + 1]])
            self.assertLessEqual(max(czasy), swiece[indeks]["czas"])

    def test_wyklucza_otwarte_swiece(self):
        zamkniete = [
            _normalna(T0, 100),
            _normalna(T0 + DT, 101),
            _normalna(T0 + 2 * DT, 102),
        ]
        otwarta = _otwarta(T0 + 3 * DT)
        przygotowane = quant_candle.przygotuj_zamkniete(
            zamkniete + [otwarta], teraz=T0 + 3 * DT + 10, usun_ostatnia=True
        )
        self.assertEqual(len(przygotowane["swiece"]), 3)
        self.assertTrue(all(item["czas"] <= T0 + 2 * DT for item in przygotowane["swiece"]))
        widok = strategy_researcher.zbadaj_formacje(przygotowane["swiece"])
        self.assertEqual(widok["liczba_swiec"], 3)
        self.assertNotIn(T0 + 3 * DT, [T0, T0 + DT, T0 + 2 * DT])

        wywolania = []

        def otwieracz(url, timeout=1):
            wywolania.append(url)
            return _payload(*(zamkniete + [otwarta]))

        stanowisko.pobierz_swiece_raz(otwieracz=otwieracz, wymus=True, teraz=T0 + 3 * DT)
        historia = list(stanowisko._historia_swiec)
        self.assertEqual(len(historia), 3)
        self.assertTrue(all(item["czas"] < T0 + 3 * DT for item in historia))
        self.assertEqual(len(wywolania), 1)

    def test_horyzonty_1_3_6_to_5_15_30_minut(self):
        self.assertEqual(strategy_researcher.HORYZONTY_SWIEC, (1, 3, 6))
        self.assertEqual(strategy_researcher.minuty_horyzontu(1), 5)
        self.assertEqual(strategy_researcher.minuty_horyzontu(3), 15)
        self.assertEqual(strategy_researcher.minuty_horyzontu(6), 30)
        wiersze = [_doji(T0, 100)] + [
            _normalna(T0 + i * DT, 100 + i) for i in range(1, 8)
        ]
        swiece = _zamkniete(wiersze)
        start = swiece[0]["close"]
        widok = strategy_researcher.zbadaj_formacje(swiece)
        doji = widok["formacje"]["doji"]["horyzonty"]
        self.assertEqual(doji["1"]["horyzont_minuty"], 5)
        self.assertEqual(doji["3"]["horyzont_minuty"], 15)
        self.assertEqual(doji["6"]["horyzont_minuty"], 30)
        self.assertEqual(doji["1"]["obserwacje"], 1)
        self.assertEqual(doji["3"]["obserwacje"], 1)
        self.assertEqual(doji["6"]["obserwacje"], 1)
        self.assertAlmostEqual(doji["1"]["srednia"], (swiece[1]["close"] - start) / start)
        self.assertAlmostEqual(doji["3"]["srednia"], (swiece[3]["close"] - start) / start)
        self.assertAlmostEqual(doji["6"]["srednia"], (swiece[6]["close"] - start) / start)
        self.assertEqual(doji["1"]["porownanie"]["obserwacje_bazy"], 7)

    def test_luka_czasu_wyklucza_obserwacje(self):
        wiersze = [
            _doji(T0, 100),
            _normalna(T0 + DT, 101),
            _normalna(T0 + 3 * DT, 103),
            _normalna(T0 + 4 * DT, 104),
        ]
        swiece = _zamkniete(wiersze)
        self.assertEqual(len(swiece), 4)
        self.assertTrue(strategy_researcher.horyzont_kompletny(swiece, 0, 1))
        self.assertFalse(strategy_researcher.horyzont_kompletny(swiece, 1, 1))
        self.assertFalse(strategy_researcher.horyzont_kompletny(swiece, 0, 3))
        widok = strategy_researcher.zbadaj_formacje(swiece)
        doji_h1 = widok["formacje"]["doji"]["horyzonty"]["1"]
        self.assertEqual(doji_h1["obserwacje"], 1)
        start = swiece[0]["close"]
        self.assertAlmostEqual(doji_h1["srednia"], (swiece[1]["close"] - start) / start)
        baza_h1 = widok["baza"]["1"]
        self.assertEqual(baza_h1["obserwacje"], 2)
        self.assertIsNone(widok["formacje"]["doji"]["horyzonty"]["3"]["srednia"])
        self.assertEqual(widok["formacje"]["doji"]["horyzonty"]["3"]["obserwacje"], 0)

    def test_statystyki_star_inside_outside_5_15_30(self):
        star_t = T0
        inside_a, inside_b = _inside_po(T0 + 8 * DT)
        outside_a, outside_b = _outside_po(T0 + 16 * DT)
        wiersze = (
            [_star(star_t, 100)]
            + [_normalna(T0 + i * DT, 100 + i) for i in range(1, 8)]
            + [inside_a, inside_b]
            + [_normalna(T0 + (10 + i) * DT, 110 + i) for i in range(6)]
            + [outside_a, outside_b]
            + [_normalna(T0 + (18 + i) * DT, 120 + i) for i in range(6)]
        )
        swiece = _zamkniete(wiersze)
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece, 0)["oznaczenia"], ["star"])
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece, 0)["formacja"], "brak")
        self.assertIn("inside", strategy_researcher.rozpoznaj_w_chwili(swiece, 9)["oznaczenia"])
        self.assertIn("outside", strategy_researcher.rozpoznaj_w_chwili(swiece, 17)["oznaczenia"])
        self.assertEqual(
            strategy_researcher.rozpoznaj_w_chwili(swiece, 9),
            quant_candle.rozpoznaj_formacje(swiece[:10]),
        )
        widok = strategy_researcher.zbadaj_formacje(swiece)
        for nazwa in ("star", "inside", "outside"):
            self.assertIn(nazwa, widok["formacje"])
            for horyzont, minuty in (("1", 5), ("3", 15), ("6", 30)):
                stats = widok["formacje"][nazwa]["horyzonty"][horyzont]
                self.assertEqual(stats["horyzont_minuty"], minuty)
                self.assertEqual(stats["obserwacje"], 1)
                self.assertTrue(stats["mala_proba"])
                self.assertIsNotNone(stats["srednia"])
                self.assertIn("porownanie", stats)
                self.assertEqual(stats["porownanie"]["obserwacje_bazy"], widok["baza"][horyzont]["obserwacje"])
        start_star = swiece[0]["close"]
        self.assertAlmostEqual(
            widok["formacje"]["star"]["horyzonty"]["1"]["srednia"],
            (swiece[1]["close"] - start_star) / start_star,
        )
        self.assertAlmostEqual(
            widok["formacje"]["star"]["horyzonty"]["6"]["srednia"],
            (swiece[6]["close"] - start_star) / start_star,
        )

    def test_nakladanie_liczy_obie_formacje_w_researcherze(self):
        wiersze = [
            _wiersz(T0, 10, 11.05, 10.0, 10.05),
        ] + [_normalna(T0 + i * DT, 10 + i) for i in range(1, 8)]
        swiece = _zamkniete(wiersze)
        rozpoznana = strategy_researcher.rozpoznaj_w_chwili(swiece, 0)
        self.assertEqual(rozpoznana["formacja"], "doji")
        self.assertEqual(rozpoznana["oznaczenia"], ["star"])
        self.assertEqual(strategy_researcher.klucze_statystyk(rozpoznana), ["doji", "star"])
        widok = strategy_researcher.zbadaj_formacje(swiece)
        self.assertEqual(widok["formacje"]["doji"]["horyzonty"]["1"]["obserwacje"], 1)
        self.assertEqual(widok["formacje"]["star"]["horyzonty"]["1"]["obserwacje"], 1)
        self.assertAlmostEqual(
            widok["formacje"]["doji"]["horyzonty"]["1"]["srednia"],
            widok["formacje"]["star"]["horyzonty"]["1"]["srednia"],
        )

    def test_luka_czasu_nie_liczy_inside_outside(self):
        wiersze = [
            _wiersz(T0, 10, 12, 8, 10),
            _wiersz(T0 + 2 * DT, 10, 11, 9, 10.2),
            _normalna(T0 + 3 * DT, 11),
            _normalna(T0 + 4 * DT, 12),
            _normalna(T0 + 5 * DT, 13),
            _normalna(T0 + 6 * DT, 14),
            _normalna(T0 + 7 * DT, 15),
            _normalna(T0 + 8 * DT, 16),
        ]
        swiece = _zamkniete(wiersze)
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece, 1)["oznaczenia"], [])
        widok = strategy_researcher.zbadaj_formacje(swiece)
        self.assertEqual(widok["formacje"]["inside"]["horyzonty"]["1"]["obserwacje"], 0)
        self.assertIsNone(widok["formacje"]["inside"]["horyzonty"]["1"]["srednia"])
        self.assertEqual(widok["formacje"]["outside"]["horyzonty"]["1"]["obserwacje"], 0)

        gwiazda_luka = [
            _wiersz(T0, 10, 12, 8, 10),
            _star(T0 + 2 * DT, 100),
        ] + [_normalna(T0 + (3 + i) * DT, 101 + i) for i in range(7)]
        swiece_g = _zamkniete(gwiazda_luka)
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece_g, 1)["oznaczenia"], ["star"])
        widok_g = strategy_researcher.zbadaj_formacje(swiece_g)
        self.assertEqual(widok_g["formacje"]["star"]["horyzonty"]["1"]["obserwacje"], 1)
        self.assertTrue(widok_g["formacje"]["star"]["horyzonty"]["1"]["mala_proba"])

    def test_niepelny_horyzont_oznaczen_to_brak_nie_zero(self):
        poprzednia, biezaca = _inside_po(T0)
        swiece = _zamkniete([poprzednia, biezaca, _normalna(T0 + 2 * DT, 11)])
        widok = strategy_researcher.zbadaj_formacje(swiece)
        h1 = widok["formacje"]["inside"]["horyzonty"]["1"]
        h6 = widok["formacje"]["inside"]["horyzonty"]["6"]
        self.assertEqual(h1["obserwacje"], 1)
        self.assertIsNotNone(h1["srednia"])
        self.assertEqual(h6["obserwacje"], 0)
        self.assertIsNone(h6["srednia"])
        self.assertIsNone(h6["udzial_wzrostow"])
        self.assertNotEqual(h6["srednia"], 0)
        self.assertTrue(h1["mala_proba"])
        self.assertTrue(h6["mala_proba"])

    def test_niepelny_horyzont_to_brak_nie_zero(self):
        wiersze = [_doji(T0 + i * DT, 100) for i in range(3)]
        swiece = _zamkniete(wiersze)
        widok = strategy_researcher.zbadaj_formacje(swiece)
        h1 = widok["formacje"]["doji"]["horyzonty"]["1"]
        h6 = widok["formacje"]["doji"]["horyzonty"]["6"]
        self.assertEqual(h1["obserwacje"], 2)
        self.assertIsNotNone(h1["srednia"])
        self.assertEqual(h6["obserwacje"], 0)
        self.assertIsNone(h6["srednia"])
        self.assertIsNone(h6["mediana"])
        self.assertIsNone(h6["udzial_wzrostow"])
        self.assertIsNone(h6["porownanie"]["srednia_formacji"])
        self.assertIsNone(h6["porownanie"]["roznica_srednich"])
        self.assertNotEqual(h6["srednia"], 0)
        self.assertNotEqual(h6["udzial_spadkow"], 0)

    def test_zero_versus_brak(self):
        puste = strategy_researcher.statystyki_zmian([])
        self.assertEqual(puste["obserwacje"], 0)
        self.assertIsNone(puste["srednia"])
        self.assertIsNone(puste["mediana"])
        self.assertIsNone(puste["udzial_wzrostow"])
        self.assertIsNone(puste["udzial_spadkow"])
        self.assertIsNone(puste["udzial_bez_zmiany"])
        self.assertNotEqual(puste["srednia"], 0.0)

        zero = strategy_researcher.statystyki_zmian([0.0, 0.0])
        self.assertEqual(zero["obserwacje"], 2)
        self.assertEqual(zero["srednia"], 0.0)
        self.assertEqual(zero["udzial_bez_zmiany"], 1.0)
        self.assertEqual(zero["udzial_wzrostow"], 0.0)
        self.assertEqual(zero["udzial_spadkow"], 0.0)

        wiersze = [_normalna(T0 + i * DT, 100.0) for i in range(4)]
        swiece = _zamkniete(wiersze)
        widok = strategy_researcher.zbadaj_formacje(swiece)
        h1 = widok["baza"]["1"]
        self.assertGreater(h1["obserwacje"], 0)
        self.assertEqual(h1["srednia"], 0.0)
        self.assertEqual(h1["udzial_bez_zmiany"], 1.0)
        h6 = widok["baza"]["6"]
        self.assertEqual(h6["obserwacje"], 0)
        self.assertIsNone(h6["srednia"])
        self.assertIsNone(h6["udzial_bez_zmiany"])

    def test_mala_proba_ponizej_20(self):
        self.assertTrue(strategy_researcher.statystyki_zmian([0.01] * 19)["mala_proba"])
        self.assertFalse(strategy_researcher.statystyki_zmian([0.01] * 20)["mala_proba"])
        wiersze = [_doji(T0 + i * DT, 100 + i) for i in range(10)]
        widok = strategy_researcher.zbadaj_formacje(_zamkniete(wiersze))
        for horyzont in ("1", "3", "6"):
            self.assertTrue(widok["formacje"]["doji"]["horyzonty"][horyzont]["mala_proba"])
            self.assertLess(widok["formacje"]["doji"]["horyzonty"][horyzont]["obserwacje"], 20)

    def test_inwentaryzacja_oddziela_formacje_od_luk(self):
        swiece = _zamkniete([_doji(T0, 100), _normalna(T0 + DT, 101)])
        inw = strategy_researcher.inwentaryzacja_danych(
            swiece,
            kwotowania_zsynchronizowane=None,
            ticker_ostatnie={"Jupiter": {"cena": 100}, "Binance": {"cena": 101}},
            diagnostyka_prob=[{"zrodlo": "Jupiter", "udane": True}],
        )
        self.assertTrue(inw["formacje_swiece"]["dostepne"])
        self.assertTrue(inw["formacje_swiece"]["to_nie_jest_test_luk"])
        self.assertIn("nie przedstawiam jako testu strategii luk", inw["formacje_swiece"]["uwaga"])
        self.assertFalse(inw["strategia_luk"]["dostepne"])
        self.assertIn("zsynchronizowanych kwotowań", inw["strategia_luk"]["powod"])
        self.assertEqual(inw["strategia_luk"]["wymagane_zrodla"], ["Jupiter", "Binance", "OKX", "Kraken"])
        tekst_brakow = " ".join(inw["strategia_luk"]["braki"])
        self.assertIn("Jupiter", tekst_brakow)
        self.assertIn("OHLC", tekst_brakow)
        self.assertIn("diagnostyka", tekst_brakow)
        widok = strategy_researcher.zbadaj_formacje(swiece, ticker_ostatnie={"Kraken": {"cena": 1}})
        self.assertTrue(widok["to_nie_jest_test_luk"])
        self.assertIsNone(widok["najlepsza_strategia"])
        self.assertNotIn("najlepsza strategia", str(widok).lower())

    def test_statusy_braku_bledu_i_nieaktualnych(self):
        brak = strategy_researcher.zbadaj_formacje(
            [], widok_swiec={"status": "brak_danych", "powod": "brak zamkniętej świecy"}
        )
        self.assertEqual(brak["status"], "brak_danych")
        blad = strategy_researcher.zbadaj_formacje(
            [], widok_swiec={"status": "blad_pobrania", "powod": "timeout OHLC"}
        )
        self.assertEqual(blad["status"], "blad_pobrania")
        self.assertIn("timeout", blad["powod"])
        bledne = strategy_researcher.zbadaj_formacje(
            [], widok_swiec={"status": "bledne_dane", "powod": "błędne OHLC"}
        )
        self.assertEqual(bledne["status"], "bledne_dane")
        nieaktualne = strategy_researcher.zbadaj_formacje(
            _zamkniete([_doji(T0, 100)] + [_normalna(T0 + i * DT, 100 + i) for i in range(1, 8)]),
            widok_swiec={"status": "nieaktualne", "powod": "minął kolejny interwał 5 min"},
        )
        self.assertEqual(nieaktualne["status"], "nieaktualne")
        self.assertGreater(nieaktualne["liczba_swiec"], 0)
        self.assertNotEqual(brak["status"], blad["status"])
        self.assertNotEqual(blad["status"], nieaktualne["status"])
        self.assertNotEqual(brak["status"], nieaktualne["status"])
        stan_brak, _tekst = strategy_researcher.stan_agenta(brak)
        stan_blad, _tekst_b = strategy_researcher.stan_agenta(blad)
        stan_stare, tekst_stare = strategy_researcher.stan_agenta(nieaktualne)
        self.assertEqual(stan_brak, "CZEKA")
        self.assertEqual(stan_blad, "BLAD")
        self.assertEqual(stan_stare, "CZEKA")
        self.assertIn("Nieaktualne", tekst_stare)

    def test_formacje_quant_candle_i_porownanie_z_baza(self):
        wzrost_a, wzrost_b = _objecie_wzrost(T0)
        spad_a, spad_b = _objecie_spadek(T0 + 8 * DT)
        wiersze = [
            wzrost_a,
            wzrost_b,
            _normalna(T0 + 2 * DT, 13.0),
            _normalna(T0 + 3 * DT, 13.3),
            _normalna(T0 + 4 * DT, 13.6),
            _normalna(T0 + 5 * DT, 13.9),
            _normalna(T0 + 6 * DT, 14.2),
            _normalna(T0 + 7 * DT, 14.5),
            spad_a,
            spad_b,
            _mlot(T0 + 10 * DT, 9.5),
            _doji(T0 + 11 * DT, 9.6),
            _normalna(T0 + 12 * DT, 9.7),
            _normalna(T0 + 13 * DT, 9.8),
            _normalna(T0 + 14 * DT, 9.9),
            _normalna(T0 + 15 * DT, 10.0),
            _normalna(T0 + 16 * DT, 10.1),
        ]
        swiece = _zamkniete(wiersze)
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece, 1)["formacja"], "objecie_wzrostowe")
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece, 9)["formacja"], "objecie_spadkowe")
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece, 10)["formacja"], "mlot")
        self.assertEqual(strategy_researcher.rozpoznaj_w_chwili(swiece, 11)["formacja"], "doji")
        widok = strategy_researcher.zbadaj_formacje(swiece)
        for nazwa in ("doji", "mlot", "objecie_wzrostowe", "objecie_spadkowe"):
            self.assertIn(nazwa, widok["formacje"])
            h1 = widok["formacje"][nazwa]["horyzonty"]["1"]
            self.assertGreaterEqual(h1["obserwacje"], 1)
            self.assertIn("porownanie", h1)
            self.assertEqual(h1["porownanie"]["obserwacje_bazy"], widok["baza"]["1"]["obserwacje"])
        self.assertTrue(widok["nie_jest_sygnalem"])
        self.assertTrue(widok["nie_steruje_sniperem"])
        self.assertEqual(widok["wyslano_on_chain"], "nie")
        self.assertTrue(widok["dry_run"])

    def test_sprzeczne_duplikaty_nie_sa_uzupelniane(self):
        a = _normalna(T0, 100)
        sprzeczny = _wiersz(T0, 100, 120, 90, 110, "105", "3", 5)
        pozniej = [_normalna(T0 + i * DT, 100 + i) for i in range(1, 4)]
        przygotowane = quant_candle.przygotuj_zamkniete(
            [a, sprzeczny, *pozniej], teraz=T0 + 5 * DT, usun_ostatnia=False
        )
        self.assertEqual(przygotowane["sprzeczne"], 1)
        czasy = [item["czas"] for item in przygotowane["swiece"]]
        self.assertNotIn(T0, czasy)
        widok = strategy_researcher.zbadaj_formacje(przygotowane["swiece"])
        self.assertEqual(widok["poczatek_utc"], przygotowane["swiece"][0]["czas_utc"])
        self.assertFalse(strategy_researcher.horyzont_kompletny(przygotowane["swiece"], 0, 3))

    def test_brak_dodatkowych_http_i_wplywu_na_snipera(self):
        kod_cyklu = inspect.getsource(stanowisko._cykl_cen)
        kod_sniper = inspect.getsource(stanowisko._ustaw_sniper)
        kod_badacz = Path(strategy_researcher.__file__).read_text(encoding="utf-8")
        self.assertNotIn("zbadaj_formacje", kod_cyklu)
        self.assertNotIn("pobierz_swiece_raz", kod_cyklu)
        self.assertNotIn("OHLC", kod_cyklu)
        self.assertIn("decyzja_luki", kod_cyklu)
        self.assertNotIn("urlopen", kod_badacz)
        self.assertNotIn("http.client", kod_badacz)
        self.assertNotIn("pobierz_json", kod_badacz)
        self.assertNotIn("execution_trader", kod_badacz)
        self.assertNotIn("decyzja_luki", kod_badacz)
        self.assertNotIn("zapisz_decyzje", kod_badacz)
        for kod in (kod_cyklu, kod_sniper):
            self.assertNotIn("zbadaj_formacje", kod)

        wiersze = [_doji(T0 + i * DT, 100 + i) for i in range(8)] + [_otwarta(T0 + 8 * DT)]
        payload = _payload(*wiersze)
        wywolania = []

        def otwieracz(url, timeout=1):
            wywolania.append(url)
            self.assertIn("OHLC", url)
            return payload

        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        stanowisko._state["monety"] = [{
            "bazowy": True,
            "nazwa": "SOL",
            "mint": SOL_MINT,
            "shield": stanowisko.ocen_shield({
                "bazowy": True,
                "sprawdzono_emisje": True,
                "mint_authority": None,
                "freeze_authority": None,
                "holders": [],
                "lp_locked_pct": None,
            }),
            "rynek": {},
            "wymiary": {},
        }]
        decyzja_przed = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja_przed)
        self.assertEqual(decyzja_przed["status"], "ZATWIERDZONA_NIEWYSLANA")
        karta_przed = dict(stanowisko._state["sniper"])

        przed_http = stanowisko._liczniki["pobrania"]
        przed_jup = stanowisko._liczniki["jupiter_zapytania"]
        wynik = stanowisko.pobierz_swiece_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0 + 8 * DT
        )
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(wynik["status"], "ok")
        self.assertEqual(stanowisko._liczniki["pobrania"], przed_http)
        self.assertEqual(stanowisko._liczniki["jupiter_zapytania"], przed_jup)

        karta_po = dict(stanowisko._state["sniper"])
        self.assertEqual(karta_po["stan"], karta_przed["stan"])
        self.assertEqual(karta_po["powod"], karta_przed["powod"])
        self.assertEqual(
            (karta_po.get("decyzja") or {}).get("akcja"),
            (karta_przed.get("decyzja") or {}).get("akcja"),
        )

        stanowisko._cooldown.clear()
        self._wstaw_ceny(99.6, (100.0, 100.0, 100.0))
        decyzja_po = stanowisko._cykl_cen()
        self.assertIsNotNone(decyzja_po)
        self.assertEqual(decyzja_po["akcja"], decyzja_przed["akcja"])
        self.assertEqual(decyzja_po["status"], decyzja_przed["status"])
        self.assertEqual(len(wywolania), 1)

        snapshot_przed = list(wywolania)
        widok = stanowisko.snapshot()
        self.assertEqual(wywolania, snapshot_przed)
        self.assertNotIn("swiece", widok["strategy_researcher"])
        self.assertNotIn("_historia", widok["strategy_researcher"])
        self.assertEqual(widok["strategy_researcher"]["liczba_swiec"], 8)
        self.assertGreater(len(stanowisko._historia_swiec), 0)
        self.assertNotEqual(widok["strategy_researcher"].get("swiece"), stanowisko._historia_swiec)
        nazwy = [agent["nazwa"] for agent in widok["agenci"]]
        self.assertIn("Strategy Researcher", nazwy)
        self.assertEqual(nazwy.count("Strategy Researcher"), 1)
        self.assertIn("Scout", nazwy)
        self.assertIn("Quant Candle", nazwy)
        self.assertIn("Sniper", nazwy)
        self.assertEqual(widok["limity"]["wyslano_on_chain"], "nie")
        self.assertEqual(widok["strategy_researcher"]["wyslano_on_chain"], "nie")
        self.assertTrue(widok["strategy_researcher"]["to_nie_jest_test_luk"])
        self.assertFalse(widok["strategy_researcher"]["inwentaryzacja"]["strategia_luk"]["dostepne"])
        self.assertEqual(SWIEZOSC_S, 2.5)
        self.assertEqual(WYSLANO_ON_CHAIN, "nie")

    def test_panel_ma_karte_i_nie_zmienia_strategii(self):
        html = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="strategy-researcher-karta"', html)
        self.assertIn('id="strategy-researcher-sekcja"', html)
        self.assertIn("function renderStrategyResearcher", html)
        self.assertIn('"star"', html)
        self.assertIn('"inside"', html)
        self.assertIn('"outside"', html)
        self.assertIn("To nie jest test strategii luk", html)
        self.assertIn("mała próba", html)
        self.assertNotIn("najlepsza strategia", html.lower())
        self.assertIn("DRY_RUN", html)
        self.assertIn("WYSLANO_ON_CHAIN=nie", html)
        self.assertIn('id="scout-karta"', html)
        self.assertIn('id="sniper-karta"', html)
        self.assertIn('id="quant-candle-karta"', html)
        self.assertIn('id="strategy-researcher-tabela"', html)
        self.assertIn('id="strategy-researcher-komunikat"', html)
        self.assertIn("Formacja / oznaczenie", html)
        self.assertIn("Liczba obserwacji", html)
        self.assertIn("Wzrosty / spadki / brak zmiany", html)
        self.assertIn("Porównanie z bazą", html)
        self.assertIn("Mała próba", html)
        self.assertIn("0 (brak, nie zero)", html)
        self.assertIn("Błąd pobrania:", html)
        self.assertIn("Błędne dane:", html)
        self.assertIn("Brak danych:", html)
        self.assertIn("#strategy-researcher-tabela{min-width:1080px}", html)
        self.assertIn("overflow-x:auto", html)
        self.assertIn(
            '["doji", "mlot", "objecie_wzrostowe", "objecie_spadkowe", "star", "inside", "outside"]',
            html,
        )
        self.assertIn('for(const h of ["1", "3", "6"])', html)
        self.assertIn("formacje[klucz] || oznaczenia[klucz]", html)
        self.assertIn("stats.udzial_wzrostow", html)
        self.assertIn("stats.udzial_spadkow", html)
        self.assertIn("stats.udzial_bez_zmiany", html)
        self.assertNotIn("function liniaHoryzontu", html)
        self.assertIn("wrap.hidden = !!brakWynikow", html)
        self.assertIn("nakładać", html)
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8") + html
        self.assertNotIn("send_transaction", kod)
        self.assertNotIn("sign_transaction", kod)
        self.assertIn('WYSLANO_ON_CHAIN = "nie"', Path(stanowisko.__file__).read_text(encoding="utf-8"))
        self.assertIn("zbadaj_formacje", inspect.getsource(stanowisko.pobierz_swiece_raz))
        self.assertNotIn("zbadaj_formacje", inspect.getsource(stanowisko._cykl_cen))
        self.assertNotIn("pobierz_swiece_raz", inspect.getsource(stanowisko._cykl_cen))
        self.assertIn("Strategy Researcher", stanowisko.AGENCI)
        self.assertNotIn("Strategy Researcher", [item[0] for item in stanowisko.SPECYFIKACJE])

    def test_tabela_badacza_ma_21_wierszy_i_rozroznia_zero_od_braku(self):
        html = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        formacje = [
            "doji",
            "mlot",
            "objecie_wzrostowe",
            "objecie_spadkowe",
            "star",
            "inside",
            "outside",
        ]
        horyzonty = ["1", "3", "6"]
        self.assertEqual(len(formacje) * len(horyzonty), 21)
        self.assertIn("[" + ", ".join(f'"{item}"' for item in formacje) + "]", html)
        self.assertIn("[" + ", ".join(f'"{item}"' for item in horyzonty) + "]", html)
        self.assertIn("function komorkaObserwacji", html)
        self.assertIn('if(n === 0) return "0 (brak, nie zero)"', html)
        self.assertIn('if(n == null) return "brak"', html)
        self.assertIn("function komorkaKierunkow", html)
        self.assertIn("if(!(stats && stats.obserwacje)) return \"brak\"", html)
        self.assertIn("blad_pobrania", html)
        self.assertIn("bledne_dane", html)
        self.assertIn("brak_danych", html)
        self.assertIn('id="strategy-researcher-tabela-wrap"', html)
        self.assertIn("class=\"scroll\"", html)

    def test_awaria_ohlc_nie_wchodzi_w_petle_cen(self):
        bramka = threading.Event()

        def wolne_ohlc(url, timeout=1):
            bramka.wait(2.0)
            raise URLError("wolne ohlc")

        watek = threading.Thread(
            target=stanowisko.pobierz_swiece_raz,
            kwargs={"otwieracz": wolne_ohlc, "timeout": 1.5, "wymus": True},
        )
        watek.start()
        try:
            t0 = time.monotonic()
            ceny = stanowisko.pobierz_ceny_raz(otwieracz=self._cztery, timeout=0.8)
            self.assertLess(time.monotonic() - t0, 0.4)
        finally:
            bramka.set()
            watek.join(timeout=3)
        self.assertFalse(watek.is_alive())
        self.assertEqual(set(ceny), {"Jupiter", "Binance", "OKX", "Kraken"})
        badacz = stanowisko.widok_strategy_researcher()
        self.assertEqual(badacz["status"], "blad_pobrania")
        self.assertEqual(badacz["formacje"], {})
        self.assertIsNone(badacz["baza"].get("1", {}).get("srednia") if badacz["baza"] else None)


if __name__ == "__main__":
    unittest.main()
