import inspect
import os
import tempfile
import unittest
from pathlib import Path

import quant_candle
import rsi_ema
import stanowisko


def _bar(o, h, l, c, czas="2026-01-01T00:00:00+00:00"):
    return {"open": o, "high": h, "low": l, "close": c, "czas_utc": czas}


def _plaska(n, cena=100.0, start=1_767_225_600):
    swiece = []
    for i in range(n):
        czas = quant_candle._utc(start + i * 300)
        swiece.append(_bar(cena, cena, cena, cena, czas))
    return swiece


def _sciezka_z_wejsciem():
    ceny = [100.0]
    for _ in range(240):
        ceny.append(ceny[-1] * 1.002)
    for _ in range(15):
        ceny.append(ceny[-1] * 0.997)
    for _ in range(6):
        ceny.append(ceny[-1] * 1.01)
    for _ in range(5):
        ceny.append(ceny[-1])
    swiece = []
    for i, close in enumerate(ceny):
        open_ = ceny[i - 1] if i else close
        high = max(open_, close) * 1.0005
        low = min(open_, close) * 0.9995
        swiece.append(_bar(open_, high, low, close, quant_candle._utc(1_767_225_600 + i * 300)))
    return swiece


class TestRsiEmaObliczenia(unittest.TestCase):
    def test_rsi_pierwsza_wartosc_to_srednia_sma(self):
        zamkniecia = [10 + (i % 3) * 0.5 for i in range(20)]
        delty = [zamkniecia[i] - zamkniecia[i - 1] for i in range(1, 15)]
        avg_gain = sum(delta for delta in delty if delta > 0) / 14
        avg_loss = sum(-delta for delta in delty if delta < 0) / 14
        oczekiwane = 100 - 100 / (1 + avg_gain / avg_loss)
        wynik = rsi_ema.rsi_wilder(zamkniecia)
        self.assertIsNone(wynik[13])
        self.assertAlmostEqual(wynik[14], oczekiwane)
        delta = zamkniecia[15] - zamkniecia[14]
        avg_gain = (avg_gain * 13 + (delta if delta > 0 else 0)) / 14
        avg_loss = (avg_loss * 13 + (-delta if delta < 0 else 0)) / 14
        kolejna = 100 - 100 / (1 + avg_gain / avg_loss)
        self.assertAlmostEqual(wynik[15], kolejna)

    def test_ema_zaczyna_sie_od_sma(self):
        wartosci = [float(i) for i in range(1, 212)]
        wynik = rsi_ema.ema(wartosci, 200)
        self.assertIsNone(wynik[198])
        self.assertAlmostEqual(wynik[199], sum(wartosci[:200]) / 200)
        alpha = 2 / 201
        self.assertAlmostEqual(wynik[200], alpha * wartosci[200] + (1 - alpha) * wynik[199])

    def test_atr_pierwsza_wartosc_to_srednia_tr(self):
        swiece = []
        for i in range(20):
            close = 100 + i
            swiece.append(_bar(close - 1, close + 2, close - 3, close))
        trs = []
        for i in range(1, 15):
            trs.append(
                max(
                    swiece[i]["high"] - swiece[i]["low"],
                    abs(swiece[i]["high"] - swiece[i - 1]["close"]),
                    abs(swiece[i]["low"] - swiece[i - 1]["close"]),
                )
            )
        wynik = rsi_ema.atr_wilder(swiece)
        self.assertIsNone(wynik[13])
        self.assertAlmostEqual(wynik[14], sum(trs) / 14)

    def test_sygnal_nie_czyta_przyszlej_swiecy(self):
        n = 212
        swiece = _plaska(n, 100)
        swiece[209]["close"] = 120
        swiece[209]["high"] = 120
        rsi = [None] * n
        rsi[208] = 29
        rsi[209] = 31
        ema = [None] * n
        ema[199] = 100
        ema[209] = 110
        wskazniki = {"rsi": rsi, "ema": ema, "atr": [None] * n}
        self.assertTrue(
            rsi_ema.sygnal_wejscia(swiece, 209, wymagaj_ema_rosnaca=True, wskazniki=wskazniki)
        )
        self.assertTrue(
            rsi_ema.sygnal_wejscia(swiece[:210], 209, wymagaj_ema_rosnaca=True, wskazniki={
                "rsi": rsi[:210],
                "ema": ema[:210],
                "atr": [None] * 210,
            })
        )
        przyszle = [dict(swieca) for swieca in swiece]
        przyszle[211]["close"] = 1
        przyszle[211]["open"] = 1
        przyszle[211]["high"] = 1
        przyszle[211]["low"] = 1
        self.assertEqual(
            rsi_ema.sygnal_wejscia(swiece, 209, wskazniki=wskazniki),
            rsi_ema.sygnal_wejscia(przyszle, 209, wskazniki=wskazniki),
        )
        swiece[209]["close"] = 100
        self.assertFalse(rsi_ema.sygnal_wejscia(swiece, 209, wskazniki=wskazniki))
        swiece[209]["close"] = 120
        ema[209] = 90
        self.assertFalse(
            rsi_ema.sygnal_wejscia(swiece, 209, wymagaj_ema_rosnaca=True, wskazniki=wskazniki)
        )
        self.assertTrue(
            rsi_ema.sygnal_wejscia(swiece, 209, wymagaj_ema_rosnaca=False, wskazniki=wskazniki)
        )

    def test_modul_nie_ma_http(self):
        kod = Path(rsi_ema.__file__).read_text(encoding="utf-8")
        self.assertNotIn("urllib", kod)
        self.assertNotIn("http.client", kod)
        self.assertNotIn("requests", kod)
        self.assertNotIn("send_transaction", kod)


class TestRsiEmaWykonanie(unittest.TestCase):
    def test_wejscie_na_nastepnym_otwarciu_i_sl_od_fill(self):
        swiece = [
            _bar(100, 100, 100, 100, "2026-06-01T00:00:00+00:00"),
            _bar(110, 110.4, 109.6, 110, "2026-06-01T00:05:00+00:00"),
            _bar(110, 110.2, 109.8, 110, "2026-06-01T00:10:00+00:00"),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent", atr=[1, 1, 1])
        pozycja = wynik["pozycja_otwarta"]
        self.assertEqual(wynik["liczba_transakcji"], 0)
        self.assertEqual(pozycja["cena_otwarcia"], 110)
        self.assertEqual(pozycja["cena_wejscia"], 110.02)
        self.assertNotEqual(pozycja["cena_wejscia"], pozycja["cena_sygnalu"])
        self.assertAlmostEqual(pozycja["sl"], 110.02 * 0.97)
        self.assertAlmostEqual(pozycja["tp"], 110.02 * 1.06)
        self.assertNotAlmostEqual(pozycja["sl"], 100 * 0.97, places=4)
        self.assertEqual(pozycja["czas_sygnalu_utc"], "2026-06-01T00:05:00+00:00")
        self.assertNotEqual(pozycja["czas_sygnalu_utc"], "2026-06-01T00:00:00+00:00")
        self.assertEqual(pozycja["czas_wejscia_utc"], "2026-06-01T00:05:00+00:00")
        self.assertEqual(pozycja["notional_usd"], 1000)
        self.assertAlmostEqual(pozycja["prowizja_wejscie_usd"], 1)
        self.assertIsNone(pozycja["wynik_netto_usd"])
        self.assertEqual(wynik["wynik_netto_usd"], 0)
        self.assertIn("otwarta", pozycja["uwaga"])

    def test_atr_tez_liczy_sie_od_fill(self):
        swiece = [
            _bar(100, 101, 99, 100),
            _bar(110, 110.2, 109.8, 110),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="atr", atr=[1.5, 9])
        pozycja = wynik["pozycja_otwarta"]
        self.assertAlmostEqual(pozycja["sl"], 110.02 - 2 * 1.5)
        self.assertAlmostEqual(pozycja["tp"], 110.02 + 4 * 1.5)
        self.assertNotAlmostEqual(pozycja["sl"], 100 - 2 * 1.5, places=4)

    def test_luka_sl_rozlicza_otwarcie(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 109.8, 110),
            _bar(90, 91, 89, 90),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent")
        transakcja = wynik["transakcje"][0]
        self.assertEqual(transakcja["powod_wyjscia"], "sl_luka")
        self.assertAlmostEqual(transakcja["cena_wyjscia"], 89.98)
        self.assertNotAlmostEqual(transakcja["cena_wyjscia"], transakcja["sl"] - 0.02, places=4)
        self.assertIsNone(wynik["pozycja_otwarta"])

    def test_luka_tp_rozlicza_otwarcie(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 109.8, 110),
            _bar(120, 121, 119, 120),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent")
        transakcja = wynik["transakcje"][0]
        self.assertEqual(transakcja["powod_wyjscia"], "tp_luka")
        self.assertAlmostEqual(transakcja["cena_wyjscia"], 119.98)

    def test_swieca_sl_i_tp_wychodzi_na_sl(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 109.8, 110),
            _bar(110, 120, 90, 110),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent")
        transakcja = wynik["transakcje"][0]
        self.assertEqual(transakcja["powod_wyjscia"], "sl_i_tp_sl_pierwszy")
        self.assertAlmostEqual(transakcja["cena_wyjscia"], transakcja["sl"] - 0.02)

    def test_wyjscie_rsi_na_nastepnym_otwarciu(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 109.8, 110),
            _bar(111, 111.2, 110.8, 111),
            _bar(50, 50, 50, 50),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [1], tryb_sl="procent", tryb_wyjscia="przeciecie_70")
        transakcja = wynik["transakcje"][0]
        self.assertEqual(transakcja["powod_wyjscia"], "rsi_przeciecie_70")
        self.assertEqual(transakcja["indeks_wyjscia"], 2)
        self.assertAlmostEqual(transakcja["cena_wyjscia"], 110.98)
        self.assertNotEqual(transakcja["cena_wyjscia"], 49.98)

    def test_sl_na_tej_samej_swiecy_wyprzedza_sygnal_rsi(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 90, 100),
            _bar(200, 200, 200, 200),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [1], tryb_sl="procent")
        transakcja = wynik["transakcje"][0]
        self.assertEqual(transakcja["powod_wyjscia"], "sl")
        self.assertAlmostEqual(transakcja["cena_wyjscia"], transakcja["sl"] - 0.02)
        self.assertEqual(transakcja["indeks_wyjscia"], 1)

    def test_prowizja_obu_stron_i_jedna_pozycja(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 90, 100),
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 90, 100),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0, 2], [], tryb_sl="procent")
        self.assertEqual(wynik["liczba_transakcji"], 2)
        self.assertIsNone(wynik["pozycja_otwarta"])
        pierwsza, druga = wynik["transakcje"]
        self.assertEqual(pierwsza["notional_usd"], 1000)
        self.assertLess(druga["notional_usd"], 1000)
        ilosc = 1000 / 110.02
        wyjscie = pierwsza["cena_wyjscia"]
        koszty = 1 + ilosc * wyjscie * 0.001
        wynik_netto = ilosc * (wyjscie - 110.02) - koszty
        self.assertAlmostEqual(pierwsza["koszty_usd"], koszty, places=6)
        self.assertAlmostEqual(pierwsza["wynik_netto_usd"], wynik_netto, places=6)
        self.assertAlmostEqual(pierwsza["prowizja_wejscie_usd"], 1)
        self.assertGreater(pierwsza["prowizja_wyjscie_usd"], 0)
        cicha = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 109.8, 110),
            _bar(110, 110.2, 109.8, 110),
            _bar(110, 110.2, 109.8, 110),
        ]
        jedna = rsi_ema.egzekwuj(cicha, [0, 2], [], tryb_sl="procent")
        self.assertIsNotNone(jedna["pozycja_otwarta"])
        self.assertEqual(jedna["pozycja_otwarta"]["indeks_sygnalu"], 0)
        self.assertEqual(jedna["liczba_transakcji"], 0)

    def test_bez_ticka_nie_ma_poslizgu(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 109.8, 110),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent", tick_usd=None)
        self.assertEqual(wynik["pozycja_otwarta"]["cena_wejscia"], 110)
        self.assertIn("nie jest naliczony", wynik["opis_poslizgu"])
        self.assertIsNone(wynik["tick_usd"])

    def test_przyszla_swieca_nie_zmienia_zamknietej_transakcji(self):
        swiece = [
            _bar(100, 100, 100, 100),
            _bar(110, 110.2, 90, 100),
            _bar(1, 1, 1, 1),
        ]
        krotka = rsi_ema.egzekwuj(swiece[:2], [0], [], tryb_sl="procent")
        dluga = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent")
        self.assertEqual(krotka["transakcje"][0]["cena_wyjscia"], dluga["transakcje"][0]["cena_wyjscia"])
        self.assertEqual(krotka["transakcje"][0]["wynik_netto_usd"], dluga["transakcje"][0]["wynik_netto_usd"])
        self.assertEqual(krotka["transakcje"][0]["cena_wejscia"], dluga["transakcje"][0]["cena_wejscia"])


class TestRsiEmaBadanie(unittest.TestCase):
    def test_brak_danych_nie_potwierdza_skutecznosci(self):
        widok = rsi_ema.zbadaj([])
        self.assertEqual(widok["status"], "brak_danych")
        self.assertFalse(widok["skutecznosc_potwierdzona"])
        self.assertIn("nie oznacza potwierdzonej skuteczności", widok["uwaga_skutecznosci"])
        self.assertEqual(widok["wyslano_on_chain"], "nie")
        self.assertTrue(widok["dry_run"])
        self.assertEqual(widok["warianty"], [])

    def test_krotka_historia_podaje_rozgrzewke(self):
        swiece = _plaska(200)
        widok = rsi_ema.zbadaj(swiece)
        self.assertEqual(widok["status"], "za_krotka_historia")
        self.assertEqual(widok["liczba_swiec"], 200)
        self.assertEqual(widok["historia"]["poczatek_utc"], swiece[0]["czas_utc"])
        self.assertEqual(widok["historia"]["koniec_utc"], swiece[-1]["czas_utc"])
        self.assertIn("indeksie 209", widok["historia"]["rozgrzewka_opis"])
        self.assertIsNotNone(widok["odczyt"]["rsi"])
        self.assertIsNotNone(widok["odczyt"]["ema"])
        self.assertFalse(widok["modele_identyczne"])
        self.assertIn("nie jest test od 2023 roku", widok["powod"])
        self.assertFalse(widok["skutecznosc_potwierdzona"])
        self.assertIn("od tej ceny wykonania", widok["zmiana_wobec_pine"])
        self.assertIn("SL jako pierwszy", widok["obsluga_luk"])

    def test_siedemset_dwadziescia_swiec_nie_udaje_testu_od_2023(self):
        swiece = _plaska(720)
        widok = rsi_ema.zbadaj(swiece)
        self.assertEqual(widok["liczba_swiec"], 720)
        self.assertEqual(widok["historia"]["poczatek_utc"], swiece[0]["czas_utc"])
        self.assertEqual(widok["historia"]["koniec_utc"], swiece[-1]["czas_utc"])
        self.assertNotIn("2023", widok["historia"]["poczatek_utc"])
        self.assertIn("nie są testem od 2023 roku", widok["historia"]["uwaga_zakresu"])
        self.assertEqual(widok["liczba_sygnalow_wejscia"], 0)
        self.assertEqual(widok["warianty"][0]["liczba_transakcji"], 0)
        self.assertFalse(widok["skutecznosc_potwierdzona"])
        self.assertIn("nie ma transakcji", widok["powod"])
        self.assertFalse(widok["modele_identyczne"])
        self.assertIsNotNone(widok["odczyt"]["rsi"])
        self.assertIsNotNone(widok["odczyt"]["ema"])
        self.assertIsNotNone(widok["odczyt"]["atr"])
        self.assertEqual(widok["warianty"][0]["wskaznik"]["stan"], "brak")

    def test_sciezka_wchodzi_na_open_i_nie_czyta_przyszlosci(self):
        swiece = _sciezka_z_wejsciem()
        widok = rsi_ema.zbadaj(swiece)
        self.assertEqual(widok["status"], "policzone")
        self.assertEqual(widok["liczba_sygnalow_wejscia"], 1)
        self.assertFalse(widok["skutecznosc_potwierdzona"])
        procent = widok["warianty"][0]
        atr = widok["warianty"][1]
        self.assertEqual(procent["tryb_sl"], "procent")
        self.assertEqual(atr["tryb_sl"], "atr")
        pozycja = procent["pozycja_otwarta"]
        self.assertIsNotNone(pozycja)
        self.assertEqual(procent["liczba_transakcji"], 0)
        self.assertEqual(pozycja["cena_wejscia"], round(pozycja["cena_otwarcia"] + 0.02, 8))
        self.assertAlmostEqual(pozycja["sl"], pozycja["cena_wejscia"] * 0.97, places=6)
        self.assertNotAlmostEqual(pozycja["sl"], pozycja["cena_sygnalu"] * 0.97, places=4)
        self.assertGreater(pozycja["prowizja_wejscie_usd"], 0)
        self.assertIsNone(pozycja["wynik_netto_usd"])
        self.assertGreater(procent["obsuniecie_max_usd"], 0)
        indeks = pozycja["indeks_sygnalu"]
        self.assertLess(indeks, len(swiece) - 1)
        self.assertTrue(rsi_ema.sygnal_wejscia(swiece[: indeks + 1], indeks))
        self.assertFalse(rsi_ema.sygnal_wejscia(swiece[:indeks], indeks))
        przyszle = [dict(swieca) for swieca in swiece]
        przyszle[-1]["close"] = 1
        przyszle[-1]["open"] = 1
        przyszle[-1]["high"] = 1
        przyszle[-1]["low"] = 1
        powtornie = rsi_ema.zbadaj(przyszle)
        ponowna = powtornie["warianty"][0]
        zrodlo = ponowna["pozycja_otwarta"] or ponowna["transakcje"][0]
        self.assertEqual(zrodlo["cena_wejscia"], pozycja["cena_wejscia"])
        self.assertEqual(zrodlo["indeks_sygnalu"], indeks)
        wskaznik = procent["wskaznik"]
        self.assertEqual(wskaznik["model"], "wskaznik")
        self.assertFalse(widok["modele_identyczne"])
        self.assertIn("nie są identyczne", widok["rozdzielenie_modeli"])
        self.assertIsNotNone(widok["odczyt"]["rsi"])
        self.assertIsNotNone(widok["odczyt"]["ema"])
        self.assertIsNotNone(widok["odczyt"]["atr"])
        wejscie_wskaznika = next(item for item in wskaznik["zdarzenia"] if item["rodzaj"] == "wejscie")
        self.assertEqual(wejscie_wskaznika["cena"], pozycja["cena_sygnalu"])
        self.assertNotEqual(wejscie_wskaznika["cena"], pozycja["cena_wejscia"])

    def test_panel_liczy_badanie_z_gotowych_swiec_bez_drugiego_http(self):
        kod = Path(rsi_ema.__file__).read_text(encoding="utf-8")
        self.assertNotIn("urlopen", kod)
        zrodlo_cyklu = inspect.getsource(stanowisko._cykl_cen)
        self.assertNotIn("rsi_ema", zrodlo_cyklu)
        self.assertIn("rsi_ema.zbadaj", inspect.getsource(stanowisko.pobierz_swiece_raz))
        self.assertNotIn("rsi_ema", inspect.getsource(stanowisko.decyzja_luki))
        self.assertNotIn("rsi_ema", inspect.getsource(stanowisko.widok_portfela))
        self.assertNotIn("rsi_ema", inspect.getsource(stanowisko._ustaw_sniper))
        self.assertIn("RSI + EMA200", stanowisko.AGENCI)
        self.assertEqual(stanowisko.AGENCI.count("RSI + EMA200"), 1)
        self.assertNotIn("RSI + EMA200", [item[0] for item in stanowisko.SPECYFIKACJE])
        html = Path(__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="rsi-ema-karta"', html)
        self.assertIn('id="rsi-ema-sekcja"', html)
        self.assertIn("function renderRsiEma", html)
        self.assertIn("nie są testem od 2023 roku", html)
        self.assertIn("SL/TP tego badania są liczone od ceny wykonania", html)
        self.assertIn("jawnym ticku 0,01 USD", html)
        self.assertIn("DRY_RUN, WYSLANO_ON_CHAIN=nie", html)
        self.assertIn("nie zmienia Snipera", html)
        self.assertIn('id="rsi-ema-wskaznik"', html)
        self.assertIn("od następnej świecy", html)
        self.assertIn("Wskaźnik i badanie wykonania nie są identyczne.", html)
        self.assertIn("Procentowo jest to 3% i 6%.", html)
        self.assertIn("Domyślne wyjście RSI to powrót poniżej 70.", html)
        self.assertIn("Opcja Wyłączone zostawia tylko SL i TP.", html)
        self.assertIn("Czas sygnału jest zamknięciem świecy, nie jej początkiem.", html)
        self.assertIn("Luka w historii zatrzymuje badanie", html)


class TestWskaznik(unittest.TestCase):
    def test_wejscie_po_close_i_sl_od_nastepnej_swiecy(self):
        swiece = [
            _bar(100, 101, 90, 100, "2026-06-01T00:00:00+00:00"),
            _bar(100, 100.4, 99.5, 100.1, "2026-06-01T00:05:00+00:00"),
        ]
        wskaznik = rsi_ema.prowadz_wskaznik(swiece, [0], [], tryb_sl="procent", atr=[1, 1])
        self.assertEqual(wskaznik["stan"], "long")
        self.assertEqual(wskaznik["zdarzenia"][0]["rodzaj"], "wejscie")
        self.assertEqual(wskaznik["sygnal"], "brak")
        self.assertEqual(wskaznik["liczba_wyjsc"], 0)
        self.assertEqual(wskaznik["cena_wejscia"], 100)
        self.assertAlmostEqual(wskaznik["sl"], 97)
        self.assertAlmostEqual(wskaznik["tp"], 106)
        self.assertEqual(wskaznik["zdarzenia"][0]["czas_utc"], "2026-06-01T00:05:00+00:00")
        self.assertEqual(wskaznik["pozycja"]["czas_wejscia_utc"], "2026-06-01T00:05:00+00:00")
        samo = rsi_ema.prowadz_wskaznik(swiece[:1], [0], [], tryb_sl="procent", atr=[1])
        self.assertEqual(samo["stan"], "long")
        self.assertEqual(samo["sygnal"], "wejscie")
        self.assertEqual(samo["liczba_wyjsc"], 0)
        wykonanie = rsi_ema.egzekwuj(swiece[:1], [0], [], tryb_sl="procent", atr=[1])
        self.assertEqual(wykonanie["liczba_transakcji"], 0)
        self.assertIsNone(wykonanie["pozycja_otwarta"])
        self.assertNotEqual(samo["stan"], "brak")

    def test_kolejnosc_sl_tp_rsi_i_brak_wejscia_na_swiecy_wyjscia(self):
        wejscie = _bar(100, 100, 100, 100, "2026-06-01T00:00:00+00:00")
        oba = _bar(100, 110, 90, 100, "2026-06-01T00:05:00+00:00")
        tylko_tp = _bar(100, 110, 99, 100, "2026-06-01T00:10:00+00:00")
        tylko_rsi = _bar(100, 103, 99, 101, "2026-06-01T00:15:00+00:00")
        sl = rsi_ema.prowadz_wskaznik([wejscie, oba], [0, 1], [1], tryb_sl="procent")
        self.assertEqual(sl["sygnal"], "wyjscie_sl")
        self.assertEqual(sl["stan"], "brak")
        self.assertEqual([item["rodzaj"] for item in sl["zdarzenia"]], ["wejscie", "wyjscie_sl"])
        self.assertEqual(sl["zdarzenia"][1]["cena"], sl["zdarzenia"][0]["sl"])
        po_wyjsciu = rsi_ema.prowadz_wskaznik(
            [wejscie, oba, _bar(100, 101, 99, 100, "2026-06-01T00:10:00+00:00")],
            [0, 1],
            [1],
            tryb_sl="procent",
        )
        self.assertEqual(po_wyjsciu["sygnal"], "brak")
        self.assertEqual(po_wyjsciu["stan"], "brak")
        self.assertEqual([item["rodzaj"] for item in po_wyjsciu["zdarzenia"]], ["wejscie", "wyjscie_sl"])
        tp = rsi_ema.prowadz_wskaznik([wejscie, tylko_tp], [0, 1], [1], tryb_sl="procent")
        self.assertEqual(tp["sygnal"], "wyjscie_tp")
        self.assertEqual([item["rodzaj"] for item in tp["zdarzenia"]], ["wejscie", "wyjscie_tp"])
        rsi = rsi_ema.prowadz_wskaznik([wejscie, tylko_rsi], [0], [1], tryb_sl="procent")
        self.assertEqual(rsi["sygnal"], "wyjscie_rsi")
        self.assertEqual(rsi["zdarzenia"][1]["cena"], 101)
        self.assertEqual([item["rodzaj"] for item in rsi["zdarzenia"]], ["wejscie", "wyjscie_rsi"])

    def test_atr_wskaznika_liczy_sie_od_close(self):
        swiece = [_bar(110, 112, 108, 110), _bar(110, 111, 109, 110)]
        wskaznik = rsi_ema.prowadz_wskaznik(swiece, [0], [], tryb_sl="atr", atr=[1.5, 9])
        self.assertAlmostEqual(wskaznik["sl"], 110 - 3)
        self.assertAlmostEqual(wskaznik["tp"], 110 + 6)
        wykonanie = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="atr", atr=[1.5, 9])
        self.assertNotEqual(wskaznik["cena_wejscia"], wykonanie["pozycja_otwarta"]["cena_wejscia"])
        self.assertNotEqual(wskaznik["sl"], wykonanie["pozycja_otwarta"]["sl"])

    def test_sygnal_ostatniej_swiecy_nie_jest_wykonaniem(self):
        swiece = [_bar(100, 120, 100, 120)]
        wskaznik = rsi_ema.prowadz_wskaznik(swiece, [0], [], tryb_sl="procent", atr=[1.0])
        wykonanie = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent", atr=[1.0])
        self.assertEqual(wskaznik["stan"], "long")
        self.assertEqual(wskaznik["sygnal"], "wejscie")
        self.assertEqual(wskaznik["cena_wejscia"], 120)
        self.assertIsNone(wykonanie["pozycja_otwarta"])
        self.assertEqual(wykonanie["liczba_transakcji"], 0)


class TestPoprawkiPrzedScaleniem(unittest.TestCase):
    def test_domyslne_sl_tp_i_wyjscie_oraz_opcja_wylaczone(self):
        self.assertEqual(rsi_ema.SL_PCT, 0.03)
        self.assertEqual(rsi_ema.TP_PCT, 0.06)
        self.assertEqual(rsi_ema.TRYB_DOMYSLNY, "powrot_ponizej_70")
        self.assertIn("wylaczone", rsi_ema.TRYBY_WYJSCIA)
        self.assertEqual(rsi_ema.OPIS_WYJSC["wylaczone"], "Wyłączone")
        widok = rsi_ema.zbadaj(_plaska(220))
        self.assertEqual(widok["status"], "policzone")
        self.assertEqual(widok["parametry"]["tryb_wyjscia"], "powrot_ponizej_70")
        self.assertEqual(widok["parametry"]["sl_pct"], 0.03)
        self.assertEqual(widok["parametry"]["tp_pct"], 0.06)
        self.assertIn("Wyłączone", widok["parametry"]["opisy_wyjscia"])
        swiece = _plaska(3)
        wskazniki = {"rsi": [None, 71.0, 69.0], "ema": [None, None, None], "atr": [None, None, None]}
        self.assertTrue(
            rsi_ema.sygnal_wyjscia_rsi(swiece, 2, "powrot_ponizej_70", wskazniki=wskazniki)
        )
        self.assertFalse(rsi_ema.sygnal_wyjscia_rsi(swiece, 2, "wylaczone", wskazniki=wskazniki))
        pozycja = [
            _bar(100, 100, 100, 100, "2026-06-01T00:00:00+00:00"),
            _bar(110, 110.2, 109.8, 110, "2026-06-01T00:05:00+00:00"),
            _bar(111, 111.2, 110.8, 111, "2026-06-01T00:10:00+00:00"),
        ]
        zostaje = rsi_ema.egzekwuj(pozycja, [0], [1], tryb_sl="procent", tryb_wyjscia="wylaczone")
        self.assertEqual(zostaje["liczba_transakcji"], 0)
        self.assertIsNotNone(zostaje["pozycja_otwarta"])

    def test_luka_24h_5min_zatrzymuje_badanie(self):
        swiece = _sciezka_z_wejsciem()
        spojne = rsi_ema.zbadaj(swiece)
        self.assertEqual(spojne["status"], "policzone")
        wejscie = next(
            item
            for item in spojne["warianty"][0]["wskaznik"]["zdarzenia"]
            if item["rodzaj"] == "wejscie"
        )
        indeks = wejscie["indeks"]
        self.assertGreater(indeks, 0)
        start = 1_767_225_600
        for i, swieca in enumerate(swiece):
            if i >= indeks:
                swieca["czas_utc"] = quant_candle._utc(start + i * 300 + 24 * 3600)
                swieca.pop("czas_zamkniecia_utc", None)
        widok = rsi_ema.zbadaj(swiece)
        self.assertEqual(widok["status"], "luka_w_historii")
        self.assertNotEqual(widok["status"], "policzone")
        self.assertEqual(widok["warianty"], [])
        self.assertIn("86700", widok["powod"])
        self.assertIn("24 h 5 min", widok["powod"])
        self.assertFalse(widok["skutecznosc_potwierdzona"])

    def test_procent_obsuniecia_nie_maleje_po_pozniejszym_szczycie(self):
        swiece = [
            _bar(100, 100, 100, 100, "2026-06-01T00:00:00+00:00"),
            _bar(110, 110.2, 107.4, 107.5, "2026-06-01T00:05:00+00:00"),
            _bar(107.5, 116, 107.4, 116, "2026-06-01T00:10:00+00:00"),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent")
        self.assertIsNotNone(wynik["pozycja_otwarta"])
        fill = 110.02
        ilosc = 1000 / fill
        gotowka = 8999
        dno = gotowka + ilosc * 107.5
        oczekiwany = (10_000 - dno) / 10_000
        pozniejszy = gotowka + ilosc * 116
        self.assertGreater(pozniejszy, 10_000)
        self.assertAlmostEqual(wynik["obsuniecie_max_pct"], oczekiwany, places=8)
        self.assertLess(wynik["obsuniecie_max_usd"] / pozniejszy, wynik["obsuniecie_max_pct"])

    def test_gotowka_nie_udaje_wartosci_portfela(self):
        swiece = [
            _bar(100, 100, 100, 100, "2026-06-01T00:00:00+00:00"),
            _bar(110, 110.2, 109.8, 110, "2026-06-01T00:05:00+00:00"),
        ]
        wynik = rsi_ema.egzekwuj(swiece, [0], [], tryb_sl="procent")
        ilosc = 1000 / 110.02
        portfel = 8999 + ilosc * 110
        self.assertAlmostEqual(wynik["gotowka_usd"], 8999)
        self.assertAlmostEqual(wynik["wartosc_portfela_usd"], portfel, places=6)
        self.assertAlmostEqual(portfel, 9998.8182, places=2)
        self.assertNotAlmostEqual(wynik["wartosc_portfela_usd"], wynik["gotowka_usd"], places=2)
        self.assertNotIn("kapital_zrealizowany_usd", wynik)


class TestRsiEmaWPanelu(unittest.TestCase):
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

    def test_jedno_pobranie_ohlc_zasila_badanie(self):
        wywolania = []
        start = 1_767_225_600
        wiersze = []
        for i in range(4):
            wiersze.append([start + i * 300, "100", "101", "99", "100", "100", "1", 1])

        def klient(url, timeout=1):
            wywolania.append(url)
            return {"error": [], "result": {"SOLUSD": wiersze, "last": wiersze[-1][0]}}

        stanowisko.pobierz_swiece_raz(otwieracz=klient, wymus=True, teraz=start + 4 * 300)
        self.assertEqual(len(wywolania), 1)
        self.assertIn("OHLC", wywolania[0])
        widok = stanowisko.widok_rsi_ema()
        self.assertNotIn("swiece", widok)
        self.assertEqual(widok["wyslano_on_chain"], "nie")
        self.assertTrue(widok["dry_run"])
        self.assertFalse(widok["skutecznosc_potwierdzona"])
        self.assertEqual(widok["status"], "za_krotka_historia")
        self.assertLess(widok["liczba_swiec"], 720)
        snapshot = stanowisko.snapshot()
        self.assertIn("rsi_ema", snapshot)
        self.assertNotIn("swiece", snapshot["rsi_ema"])
        nazwy = [agent["nazwa"] for agent in snapshot["agenci"]]
        self.assertIn("RSI + EMA200", nazwy)
        self.assertEqual(snapshot["limity"]["wyslano_on_chain"], "nie")
        self.assertIn("Sniper", nazwy)
        self.assertIn("ExecutionTrader", nazwy)


if __name__ == "__main__":
    unittest.main()
