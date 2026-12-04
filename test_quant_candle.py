import inspect
import math
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import URLError

import quant_candle
import stanowisko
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
    start = T0 + 3 * DT if t is None else t
    return _wiersz(start, 100, 101, 99, 100.5, "100.2", "3", 4)


class TestQuantCandle(unittest.TestCase):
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
        stanowisko._zamknij_utrzymane()
        stanowisko._ostatnie_zadanie_kraken = None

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

    def test_zrodlo_to_publiczny_ohlc_krakena_nie_dex(self):
        self.assertEqual(quant_candle.PARA, "SOL/USD")
        self.assertEqual(quant_candle.INTERWAL_SWIECY_MIN, 5)
        self.assertIn("pair=SOLUSD", quant_candle.URL_KRAKEN_OHLC)
        self.assertIn("interval=5", quant_candle.URL_KRAKEN_OHLC)
        self.assertIn("/0/public/OHLC", quant_candle.URL_KRAKEN_OHLC)
        self.assertIn("api.kraken.com", quant_candle.URL_KRAKEN_OHLC)
        self.assertIn("nie są świece puli DEX", quant_candle.ZRODLO_OPIS)
        self.assertFalse(quant_candle.pusty_widok()["dex"])
        self.assertNotIn("Quant Candle", [item[0] for item in stanowisko.SPECYFIKACJE])
        self.assertNotIn("OHLC", [item[1] for item in stanowisko.SPECYFIKACJE])
        self.assertEqual(stanowisko.ZRODLA_DECYZJI, ("Jupiter", "Binance", "OKX", "Kraken"))
        self.assertEqual(SWIEZOSC_S, 2.5)
        self.assertEqual(stanowisko.INTERWAL_S, 0.4)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_S, 1.0)
        self.assertEqual(stanowisko.INTERWAL_JUPITER_S, 2.0)
        self.assertEqual(stanowisko.INTERWAL_POBRANIA_SWIEC_S, 60.0)
        self.assertEqual(WYSLANO_ON_CHAIN, "nie")

    def test_wyklucza_otwarta_swiece_krakena(self):
        zamknieta = _wiersz(T0, 10, 11, 9, 10.5, "10.2", "2", 8)
        otwarta = _wiersz(T0 + DT, 20, 21, 19, 20.5, "20.2", "9", 12)
        przyszlosc = T0 + 10 * DT
        przygotowane = quant_candle.przygotuj_zamkniete(
            [zamknieta, otwarta], teraz=przyszlosc, usun_ostatnia=True
        )
        self.assertEqual(len(przygotowane["swiece"]), 1)
        self.assertEqual(przygotowane["swiece"][0]["open"], 10.0)
        self.assertEqual(przygotowane["swiece"][0]["close"], 10.5)
        widok = quant_candle.analizuj_swiece(
            _payload(zamknieta, otwarta), teraz=T0 + DT
        )
        self.assertEqual(widok["status"], "ok")
        self.assertEqual(widok["ohlcv"]["open"], 10.0)
        self.assertNotEqual(widok["ohlcv"]["open"], 20.0)

    def test_granica_zamkniecia(self):
        wiersz = _wiersz(T0, 10, 11, 9, 10.5)
        self.assertTrue(quant_candle.swieca_zamknieta(T0, T0 + DT))
        self.assertFalse(quant_candle.swieca_zamknieta(T0, T0 + DT - 1))
        na_granicy = quant_candle.przygotuj_zamkniete(
            [wiersz], teraz=T0 + DT, usun_ostatnia=False
        )
        self.assertEqual(len(na_granicy["swiece"]), 1)
        przed = quant_candle.przygotuj_zamkniete(
            [wiersz], teraz=T0 + DT - 1, usun_ostatnia=False
        )
        self.assertEqual(przed["swiece"], [])
        self.assertIn("nie zamknęła", " ".join(przed["odrzucone"]))

    def test_bledne_ohlc_odrzuca_nieskonczone_i_sprzeczne_ceny(self):
        teraz = T0 + DT
        przypadki = [
            _wiersz(T0, "inf", 11, 9, 10),
            _wiersz(T0, 10, "nan", 9, 10),
            _wiersz(T0, -1, 11, 9, 10),
            _wiersz(T0, 10, 9, 11, 10),
            _wiersz(T0, 10, 10.5, 9.8, 11),
            _wiersz(T0, 10, 11, 9.6, 9.5),
        ]
        for wiersz in przypadki:
            swieca, powod = quant_candle.waliduj_wiersz(wiersz)
            self.assertIsNone(swieca, wiersz)
            self.assertTrue(powod)
        widok = quant_candle.analizuj_swiece(
            _payload(_wiersz(T0, "inf", 11, 9, 10), _otwarta()),
            teraz=T0 + 2 * DT,
        )
        self.assertEqual(widok["status"], "bledne_dane")
        self.assertIn("OHLC", widok["powod"])

    def test_zero_wolumenu_zostaje_zerem(self):
        wiersz = _wiersz(T0, 10, 10, 10, 10, "0.0", "0.00000000", 0)
        swieca, powod = quant_candle.waliduj_wiersz(wiersz)
        self.assertIsNone(powod)
        self.assertEqual(swieca["volume"], 0.0)
        self.assertTrue(math.isfinite(swieca["volume"]))
        widok = quant_candle.analizuj_swiece(
            _payload(wiersz, _otwarta()), teraz=T0 + 2 * DT
        )
        self.assertEqual(widok["ohlcv"]["volume"], 0.0)
        self.assertIsNotNone(widok["ohlcv"]["volume"])

    def test_identyczne_duplikaty_zostaja_jednym_sprzeczne_odpadaja(self):
        a = _wiersz(T0, 10, 11, 9, 10.5, "10.2", "2", 4)
        ten_sam = _wiersz(T0, 10, 11, 9, 10.5, "10.2", "2", 4)
        sprzeczny = _wiersz(T0, 10, 12, 9, 11, "10.5", "3", 5)
        pozniej = _wiersz(T0 + DT, 11, 12, 10, 11.5, "11.2", "1", 2)
        identyczne = quant_candle.przygotuj_zamkniete(
            [a, ten_sam, pozniej], teraz=T0 + 2 * DT, usun_ostatnia=False
        )
        self.assertEqual(len(identyczne["swiece"]), 2)
        self.assertEqual(identyczne["sprzeczne"], 0)
        konflikt = quant_candle.przygotuj_zamkniete(
            [a, sprzeczny, pozniej], teraz=T0 + 2 * DT, usun_ostatnia=False
        )
        self.assertEqual(konflikt["sprzeczne"], 1)
        self.assertEqual([item["czas"] for item in konflikt["swiece"]], [T0 + DT])
        self.assertTrue(any("duplikat" in item for item in konflikt["odrzucone"]))

    def test_luka_czasu_blokuje_objecie(self):
        poprzednia = _wiersz(T0, 12, 12.2, 10, 10.5)
        biezaca = _wiersz(T0 + 2 * DT, 10.4, 13, 10.3, 12.5)
        przygotowane = quant_candle.przygotuj_zamkniete(
            [poprzednia, biezaca], teraz=T0 + 3 * DT, usun_ostatnia=False
        )
        self.assertEqual(przygotowane["luki"], 1)
        formacja = quant_candle.rozpoznaj_formacje(przygotowane["swiece"])
        self.assertEqual(formacja["formacja"], "brak")
        self.assertFalse(formacja["ciagle"])
        self.assertIn("luka", formacja["uzasadnienie"])
        self.assertIn("gwarancją", formacja["uzasadnienie"])

    def test_luka_czasu_nie_blokuje_mlota(self):
        poprzednia = _wiersz(T0, 10, 10.2, 8.9, 9)
        biezaca = _wiersz(T0 + 2 * DT, 8.9, 10.1, 6, 10.1)
        przygotowane = quant_candle.przygotuj_zamkniete(
            [poprzednia, biezaca], teraz=T0 + 3 * DT, usun_ostatnia=False
        )
        self.assertEqual(przygotowane["luki"], 1)
        swiece = przygotowane["swiece"]
        self.assertTrue(quant_candle.jest_objeciem_wzrostowym(swiece[0], swiece[1]))
        self.assertTrue(quant_candle.jest_mlotem(swiece[1]))
        formacja = quant_candle.rozpoznaj_formacje(swiece)
        self.assertEqual(formacja["formacja"], "mlot")
        self.assertFalse(formacja["ciagle"])
        self.assertIn("Młot", formacja["uzasadnienie"])
        self.assertIn("gwarancją", formacja["uzasadnienie"])
        widok = quant_candle.analizuj_swiece(
            _payload(poprzednia, biezaca, _otwarta(T0 + 3 * DT)),
            teraz=T0 + 3 * DT,
        )
        self.assertEqual(widok["formacja"], "mlot")
        self.assertEqual(widok["status"], "ok")

    def test_wykrywa_doji_mlot_i_objecia(self):
        teraz = T0 + 4 * DT
        doji = quant_candle.analizuj_swiece(
            _payload(_wiersz(T0, 10, 10.2, 9.8, 10.01), _otwarta(T0 + DT)),
            teraz=teraz,
        )
        self.assertEqual(doji["formacja"], "doji")
        self.assertIn("Doji", doji["uzasadnienie"])
        self.assertIn("gwarancją", doji["uzasadnienie"])

        mlot = quant_candle.analizuj_swiece(
            _payload(_wiersz(T0, 10.0, 10.1, 8.0, 10.1), _otwarta(T0 + DT)),
            teraz=T0 + DT,
        )
        self.assertEqual(mlot["formacja"], "mlot")
        self.assertIn("Młot", mlot["uzasadnienie"])

        wzrost = quant_candle.analizuj_swiece(
            _payload(
                _wiersz(T0, 12, 12.2, 10.0, 10.5),
                _wiersz(T0 + DT, 10.4, 13.0, 10.3, 12.6),
                _otwarta(T0 + 2 * DT),
            ),
            teraz=teraz,
        )
        self.assertEqual(wzrost["formacja"], "objecie_wzrostowe")
        self.assertTrue(wzrost["ciagle"])

        spadek = quant_candle.analizuj_swiece(
            _payload(
                _wiersz(T0, 10.0, 12.0, 9.9, 11.5),
                _wiersz(T0 + DT, 11.6, 11.7, 9.5, 9.8),
                _otwarta(T0 + 2 * DT),
            ),
            teraz=teraz,
        )
        self.assertEqual(spadek["formacja"], "objecie_spadkowe")
        for widok in (doji, mlot, wzrost, spadek):
            self.assertTrue(widok["nie_jest_sygnalem"])
            self.assertEqual(widok["wyslano_on_chain"], "nie")
            self.assertIn("zgodą na handel", widok["uzasadnienie"])
            self.assertIsInstance(widok["oznaczenia"], list)
        self.assertNotIn("star", doji["oznaczenia"])
        self.assertNotIn("star", mlot["oznaczenia"])
        self.assertNotIn("inside", wzrost["oznaczenia"])
        self.assertNotIn("outside", wzrost["oznaczenia"])
        self.assertNotIn("inside", spadek["oznaczenia"])
        self.assertNotIn("outside", spadek["oznaczenia"])

    def test_granice_star_inside_outside(self):
        teraz = T0 + 3 * DT
        zero_korpus = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 12, 10, 10)], teraz=teraz, usun_ostatnia=False
        )["swiece"][0]
        self.assertFalse(quant_candle.jest_gwiazda(zero_korpus))

        gorny_rowny = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 13, 10, 11)], teraz=teraz, usun_ostatnia=False
        )["swiece"][0]
        self.assertTrue(quant_candle.jest_gwiazda(gorny_rowny))
        gorny_ponizej = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 12.99, 10, 11)], teraz=teraz, usun_ostatnia=False
        )["swiece"][0]
        self.assertFalse(quant_candle.jest_gwiazda(gorny_ponizej))

        dolny_rowny = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 13, 9, 11)], teraz=teraz, usun_ostatnia=False
        )["swiece"][0]
        self.assertTrue(quant_candle.jest_gwiazda(dolny_rowny))
        dolny_powyzej = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 13, 8.9, 11)], teraz=teraz, usun_ostatnia=False
        )["swiece"][0]
        self.assertFalse(quant_candle.jest_gwiazda(dolny_powyzej))

        para = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + DT, 10, 11.9, 8.1, 10.2)],
            teraz=teraz,
            usun_ostatnia=False,
        )["swiece"]
        self.assertTrue(quant_candle.jest_inside(para[0], para[1]))
        rowne_high = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + DT, 10, 12, 8.1, 10.2)],
            teraz=teraz,
            usun_ostatnia=False,
        )["swiece"]
        self.assertFalse(quant_candle.jest_inside(rowne_high[0], rowne_high[1]))
        rowne_low = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + DT, 10, 11.9, 8, 10.2)],
            teraz=teraz,
            usun_ostatnia=False,
        )["swiece"]
        self.assertFalse(quant_candle.jest_inside(rowne_low[0], rowne_low[1]))

        poza = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + DT, 10, 12.1, 7.9, 10.2)],
            teraz=teraz,
            usun_ostatnia=False,
        )["swiece"]
        self.assertTrue(quant_candle.jest_outside(poza[0], poza[1]))
        poza_rowne_high = quant_candle.przygotuj_zamkniete(
            [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + DT, 10, 12, 7.9, 10.2)],
            teraz=teraz,
            usun_ostatnia=False,
        )["swiece"]
        self.assertFalse(quant_candle.jest_outside(poza_rowne_high[0], poza_rowne_high[1]))

        samotna = quant_candle.rozpoznaj_formacje([gorny_rowny])
        self.assertEqual(samotna["formacja"], "brak")
        self.assertEqual(samotna["oznaczenia"], ["star"])
        self.assertIn("geometria", samotna["uzasadnienie"])
        self.assertIn("nie deklaracja odwrócenia", samotna["uzasadnienie"])
        self.assertNotIn("inside", samotna["oznaczenia"])
        self.assertNotIn("outside", samotna["oznaczenia"])

    def test_nakladajace_sie_formacje(self):
        teraz = T0 + 4 * DT
        doji_star = quant_candle.analizuj_swiece(
            _payload(_wiersz(T0, 10, 11.05, 10.0, 10.05), _otwarta(T0 + DT)),
            teraz=T0 + DT,
        )
        self.assertEqual(doji_star["formacja"], "doji")
        self.assertEqual(doji_star["oznaczenia"], ["star"])
        self.assertIn("Doji", doji_star["uzasadnienie"])
        self.assertIn("Gwiazda", doji_star["uzasadnienie"])
        self.assertIn("nie deklaracja odwrócenia", doji_star["uzasadnienie"])

        wzrost_inside = quant_candle.analizuj_swiece(
            _payload(
                _wiersz(T0, 12, 14, 8, 10.5),
                _wiersz(T0 + DT, 10.4, 13.5, 9.0, 12.6),
                _otwarta(T0 + 2 * DT),
            ),
            teraz=teraz,
        )
        self.assertEqual(wzrost_inside["formacja"], "objecie_wzrostowe")
        self.assertIn("inside", wzrost_inside["oznaczenia"])
        self.assertNotIn("outside", wzrost_inside["oznaczenia"])

        wzrost_outside = quant_candle.analizuj_swiece(
            _payload(
                _wiersz(T0, 12, 12.2, 10, 10.5),
                _wiersz(T0 + DT, 10.4, 13.5, 9.5, 12.6),
                _otwarta(T0 + 2 * DT),
            ),
            teraz=teraz,
        )
        self.assertEqual(wzrost_outside["formacja"], "objecie_wzrostowe")
        self.assertIn("outside", wzrost_outside["oznaczenia"])
        self.assertNotIn("inside", wzrost_outside["oznaczenia"])

        star_inside = quant_candle.rozpoznaj_formacje(
            quant_candle.przygotuj_zamkniete(
                [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + DT, 10, 10.5, 10, 10.1)],
                teraz=teraz,
                usun_ostatnia=False,
            )["swiece"]
        )
        self.assertEqual(star_inside["formacja"], "brak")
        self.assertEqual(star_inside["oznaczenia"], ["star", "inside"])

    def test_luka_czasu_blokuje_inside_outside_nie_gwiazde(self):
        poprzednia = _wiersz(T0, 10, 12, 8, 10)
        gwiazda = _wiersz(T0 + 2 * DT, 10, 13, 10, 11)
        przygotowane = quant_candle.przygotuj_zamkniete(
            [poprzednia, gwiazda], teraz=T0 + 3 * DT, usun_ostatnia=False
        )
        self.assertEqual(przygotowane["luki"], 1)
        formacja = quant_candle.rozpoznaj_formacje(przygotowane["swiece"])
        self.assertEqual(formacja["formacja"], "brak")
        self.assertEqual(formacja["oznaczenia"], ["star"])
        self.assertFalse(formacja["ciagle"])
        self.assertNotIn("inside", formacja["oznaczenia"])
        self.assertNotIn("outside", formacja["oznaczenia"])

        inside_po_luce = quant_candle.rozpoznaj_formacje(
            quant_candle.przygotuj_zamkniete(
                [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + 2 * DT, 10, 11, 9, 10.4)],
                teraz=T0 + 3 * DT,
                usun_ostatnia=False,
            )["swiece"]
        )
        self.assertEqual(inside_po_luce["formacja"], "brak")
        self.assertEqual(inside_po_luce["oznaczenia"], [])
        self.assertIn("luka", inside_po_luce["uzasadnienie"])

        outside_po_luce = quant_candle.rozpoznaj_formacje(
            quant_candle.przygotuj_zamkniete(
                [_wiersz(T0, 10, 12, 8, 10), _wiersz(T0 + 2 * DT, 10, 13, 7, 10.2)],
                teraz=T0 + 3 * DT,
                usun_ostatnia=False,
            )["swiece"]
        )
        self.assertEqual(outside_po_luce["oznaczenia"], [])

    def test_otwarta_swieca_odrzucana_wierszem_nie_polem_last(self):
        zamkniete = [
            _wiersz(T0, 10, 11, 9, 10.5),
            _wiersz(T0 + DT, 10.5, 11.5, 10, 11),
        ]
        otwarta = _otwarta(T0 + 2 * DT)
        teraz = T0 + 2 * DT
        male_last = quant_candle.analizuj_swiece(
            _payload(*zamkniete, otwarta, last=T0), teraz=teraz
        )
        duze_last = quant_candle.analizuj_swiece(
            _payload(*zamkniete, otwarta, last=T0 + 9 * DT), teraz=teraz
        )
        self.assertEqual(male_last["liczba_zamknietych"], 2)
        self.assertEqual(duze_last["liczba_zamknietych"], 2)
        self.assertEqual(male_last["ohlcv"]["czas_unix"], T0 + DT)
        self.assertEqual(duze_last["ohlcv"]["czas_unix"], T0 + DT)
        kod = (
            inspect.getsource(quant_candle.przygotuj_zamkniete)
            + inspect.getsource(quant_candle.usun_otwarta_kraken)
            + inspect.getsource(quant_candle.analizuj_swiece)
        )
        self.assertIn("usun_otwarta_kraken", inspect.getsource(quant_candle.przygotuj_zamkniete))
        self.assertNotIn("api.last", kod)
        self.assertNotIn("candle.time", kod)
        wiersze, last = quant_candle.parsuj_kraken_ohlc(_payload(*zamkniete, otwarta, last=T0))
        self.assertEqual(last, T0)
        self.assertEqual(len(wiersze), 3)
        przygotowane = quant_candle.przygotuj_zamkniete(wiersze, teraz=teraz)
        self.assertEqual([item["czas"] for item in przygotowane["swiece"]], [T0, T0 + DT])

    def test_osobne_statusy_braku_bledu_i_nieaktualnych(self):
        brak = quant_candle.analizuj_swiece(_payload(_otwarta()), teraz=T0)
        self.assertEqual(brak["status"], "brak_danych")
        blad = quant_candle.analizuj_swiece(
            {"error": ["EQuery:Unknown asset pair"], "result": {}}, teraz=T0
        )
        self.assertEqual(blad["status"], "blad_pobrania")
        self.assertIn("Unknown asset pair", blad["powod"])
        swieza = quant_candle.analizuj_swiece(
            _payload(_wiersz(T0, 10, 11, 9, 10.5), _otwarta(T0 + DT)),
            teraz=T0 + DT,
        )
        self.assertEqual(swieza["status"], "ok")
        stara = quant_candle.analizuj_swiece(
            _payload(_wiersz(T0, 10, 11, 9, 10.5), _otwarta(T0 + DT)),
            teraz=T0 + DT + DT,
        )
        self.assertEqual(stara["status"], "nieaktualne")
        self.assertIn("nieaktualne", stara["powod"])
        self.assertNotEqual(brak["status"], blad["status"])
        self.assertNotEqual(blad["status"], stara["status"])
        self.assertNotEqual(brak["status"], stara["status"])

    def test_odpowiedz_error_1_nie_ponawia_http(self):
        wywolania = []

        def klient(url, timeout=1):
            wywolania.append((url, timeout))
            return {"error": 1, "result": {}}

        wynik = stanowisko.pobierz_swiece_raz(
            otwieracz=klient, wymus=True, timeout=1.7
        )
        self.assertEqual(len(wywolania), 1)
        self.assertIn("OHLC", wywolania[0][0])
        self.assertAlmostEqual(wywolania[0][1], 1.7)
        self.assertEqual(wynik["status"], "blad_pobrania")

        wywolania.clear()

        def klient_bez_timeout(url):
            wywolania.append(url)
            return {"error": 1, "result": {}}

        drugi = stanowisko.pobierz_swiece_raz(
            otwieracz=klient_bez_timeout, wymus=True, timeout=1.7
        )
        self.assertEqual(len(wywolania), 1)
        self.assertIn("OHLC", wywolania[0])
        self.assertEqual(drugi["status"], "blad_pobrania")

    def test_awaria_zrodla_nie_blokuje_porownania_cen(self):
        bramka = threading.Event()
        wywolania = []

        def wolne_ohlc(url, timeout=1):
            wywolania.append(url)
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
        for nazwa, oczekiwana in (
            ("Jupiter", 100.0),
            ("Binance", 101.0),
            ("OKX", 102.0),
            ("Kraken", 103.0),
        ):
            self.assertAlmostEqual(ceny[nazwa]["cena"], oczekiwana)
            self.assertFalse(ceny[nazwa]["nieudane"])
        radar = stanowisko.validator(ceny, teraz=time.monotonic())
        self.assertTrue(radar["swieze"])
        self.assertEqual(radar["validator"]["kontrola"], "PRZECHODZI")
        widok = stanowisko.widok_quant_candle()
        self.assertEqual(widok["status"], "blad_pobrania")
        self.assertTrue(any("OHLC" in url for url in wywolania))

    def test_osobne_polaczenie_nie_trzyma_zamka_tickera(self):
        ticker = stanowisko._slot_utrzymany(("api.kraken.com", 443))
        ohlc = stanowisko._slot_utrzymany(("api.kraken.com", 443, "ohlc"))
        self.assertIsNot(ticker, ohlc)
        ohlc.lock.acquire()
        try:
            t0 = time.monotonic()
            self.assertTrue(ticker.lock.acquire(timeout=0.05))
            ticker.lock.release()
            self.assertLess(time.monotonic() - t0, 0.1)
        finally:
            ohlc.lock.release()
        zrodlo = inspect.getsource(stanowisko._pobierz_kraken_ohlc)
        self.assertIn('kanal="ohlc"', zrodlo)
        self.assertIn("limituj_zadania=False", zrodlo)

    def test_snapshot_i_odswiezenie_czytaja_wspolna_pamiec(self):
        wywolania = []
        payload = _payload(
            _wiersz(T0, 10, 11, 9, 10.5, "10.2", "1.5", 3),
            _otwarta(T0 + DT),
        )

        def otwieracz(url, timeout=1):
            wywolania.append(url)
            self.assertIn("OHLC", url)
            return payload

        wynik = stanowisko.pobierz_swiece_raz(
            otwieracz=otwieracz, wymus=True, teraz=T0 + DT
        )
        self.assertEqual(wynik["status"], "ok")
        self.assertEqual(len(wywolania), 1)
        drugi = stanowisko.pobierz_swiece_raz(
            otwieracz=otwieracz, wymus=False, teraz=T0 + DT
        )
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(drugi["ohlcv"]["close"], 10.5)
        widok = stanowisko.snapshot()
        self.assertEqual(len(wywolania), 1)
        self.assertEqual(widok["quant_candle"]["status"], "ok")
        self.assertEqual(widok["quant_candle"]["para"], "SOL/USD")
        self.assertEqual(widok["swiece_co_ms"], 60_000)
        nazwy = [agent["nazwa"] for agent in widok["agenci"]]
        self.assertIn("Quant Candle", nazwy)
        self.assertIn("Scout", nazwy)
        self.assertEqual(nazwy.count("Scout"), 1)
        self.assertIn("Validator", nazwy)
        self.assertIn("Risk Engine", nazwy)
        self.assertIn("ExecutionTrader", nazwy)
        self.assertIn("Portfolio Manager", nazwy)
        self.assertIsInstance(widok["scout"], list)
        self.assertEqual(widok["limity"]["wyslano_on_chain"], "nie")
        self.assertEqual(widok["quant_candle"]["wyslano_on_chain"], "nie")
        kod_cyklu = inspect.getsource(stanowisko._cykl_cen)
        self.assertNotIn("pobierz_swiece_raz", kod_cyklu)
        self.assertNotIn("OHLC", kod_cyklu)

    def test_panel_ma_karte_i_nie_zmienia_strategii(self):
        html = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="quant-candle-karta"', html)
        self.assertIn('id="scout-karta"', html)
        self.assertIn("function renderScout", html)
        self.assertIn('id="quant-candle-sekcja"', html)
        self.assertIn("etykietyOznaczen", html)
        self.assertIn('"star"', html)
        self.assertIn('"inside"', html)
        self.assertIn('"outside"', html)
        self.assertIn("To nie są świece puli DEX", html)
        self.assertIn("Formacja nie jest gwarancją ruchu ceny ani zgodą na handel", html)
        self.assertIn("Quant Candle", html)
        self.assertIn("DRY_RUN", html)
        self.assertIn("WYSLANO_ON_CHAIN=nie", html)
        kod = Path(stanowisko.__file__).read_text(encoding="utf-8") + html
        self.assertNotIn("send_transaction", kod)
        self.assertNotIn("sign_transaction", kod)
        self.assertIn('WYSLANO_ON_CHAIN = "nie"', Path(stanowisko.__file__).read_text(encoding="utf-8"))
        self.assertIn("pobierz_swiece_raz", inspect.getsource(stanowisko._petla_swiec))
        self.assertNotIn("pobierz_swiece_raz", inspect.getsource(stanowisko._cykl_cen))
        self.assertNotIn("execution_trader", Path(quant_candle.__file__).read_text(encoding="utf-8"))
        self.assertNotIn("tripwire", Path(quant_candle.__file__).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
