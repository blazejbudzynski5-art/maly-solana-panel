import inspect
import os
import tempfile
import unittest
from pathlib import Path

import stanowisko
from stanowisko import (
    INTERWAL_S,
    OCENA_CO_S,
    WERDYKTY_DO_HANDLU,
    WYSLANO_ON_CHAIN,
    execution_trader,
    ocen_shield,
    scout_ranking,
    snapshot,
)


MINT_BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
MINT_WIF = "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm"
MINT_POPCAT = "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr"


def _shield_czysty():
    return ocen_shield({
        "bazowy": False,
        "sprawdzono_emisje": True,
        "mint_authority": None,
        "freeze_authority": None,
        "fee_bps": 0,
        "holders": [{"udzial": 0.04, "konto": "A", "wlasciciel": "Wallet111"}],
        "lp_locked_pct": 90,
        "buys": 80,
        "sells": 20,
    })


def _shield_blokada():
    return ocen_shield({
        "bazowy": False,
        "sprawdzono_emisje": True,
        "mint_authority": "MintAuthority111",
        "freeze_authority": None,
        "holders": [{"udzial": 0.05}],
        "lp_locked_pct": 100,
    })


def _kandydat(
    nazwa,
    mint,
    *,
    plynnosc=80.0,
    dynamika=50.0,
    przeplywy=70.0,
    hype=40.0,
    plynnosc_usd=100_000,
    zmiana_h1_pct=2.5,
    buys=70,
    sells=30,
    volume_h1=25_000,
    txns_h1=200,
    dex="raydium",
    czas_utc=None,
    luka=None,
    shield=None,
    bazowy=False,
):
    return {
        "nazwa": nazwa,
        "mint": mint,
        "bazowy": bazowy,
        "luka": luka,
        "wymiary": {
            "plynnosc": plynnosc,
            "dynamika": dynamika,
            "przeplywy": przeplywy,
            "hype": hype,
        },
        "rynek": {
            "plynnosc_usd": plynnosc_usd,
            "zmiana_h1_pct": zmiana_h1_pct,
            "buys": buys,
            "sells": sells,
            "volume_h1": volume_h1,
            "txns_h1": txns_h1,
            "dex": dex,
        },
        "shield": shield if shield is not None else _shield_czysty(),
        "czas_utc": czas_utc,
    }


class TestScoutRanking(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = {}
        for nazwa in ("PANEL_DZIENNIK", "PANEL_PORTFEL"):
            self._saved[nazwa] = os.environ.get(nazwa)
        os.environ["PANEL_DZIENNIK"] = str(Path(self._tmp.name) / "uzasadnienia.csv")
        os.environ["PANEL_PORTFEL"] = str(Path(self._tmp.name) / "portfel.json")
        stanowisko._dziennik_gotowy = True
        stanowisko._dziennik.clear()
        stanowisko._portfel = None
        stanowisko._portfel_gotowy = False
        stanowisko._portfel_blad = ""
        self._monety = list(stanowisko._state.get("monety") or [])

    def tearDown(self):
        stanowisko._state["monety"] = self._monety
        for nazwa, wartosc in self._saved.items():
            if wartosc is None:
                os.environ.pop(nazwa, None)
            else:
                os.environ[nazwa] = wartosc
        self._tmp.cleanup()

    def test_ranking_wyzej_lepszy_wynik_i_stabilna_kolejnosc(self):
        slabszy = _kandydat("WIF", MINT_WIF, plynnosc=40, dynamika=20, przeplywy=30, hype=10)
        lepszy = _kandydat("BONK", MINT_BONK, plynnosc=80, dynamika=50, przeplywy=70, hype=40)
        ranking = scout_ranking([slabszy, lepszy])
        self.assertEqual([wiersz["mint"] for wiersz in ranking], [MINT_BONK, MINT_WIF])
        self.assertEqual(ranking[0]["pozycja"], 1)
        self.assertEqual(ranking[1]["pozycja"], 2)
        self.assertAlmostEqual(ranking[0]["wynik"], 60.0)
        self.assertAlmostEqual(ranking[1]["wynik"], 25.0)
        self.assertEqual(ranking[0]["nazwa"], "BONK")
        self.assertIn("Wynik 60,0", ranking[0]["uzasadnienie"])
        self.assertIn(MINT_BONK, ranking[0]["uzasadnienie"])
        self.assertEqual(ranking[0]["plynnosc"], 80.0)
        self.assertEqual(ranking[0]["dynamika"], 50.0)
        self.assertEqual(ranking[0]["przeplywy"], 70.0)
        self.assertEqual(ranking[0]["hype"], 40.0)
        self.assertEqual(ranking[0]["shield"], "CZYSTO")
        self.assertEqual(ranking[0]["zrodlo"], "raydium")
        self.assertIsNone(ranking[0]["czas_utc"])
        self.assertNotIn("Czas danych", ranking[0]["uzasadnienie"])

        rowne_b = _kandydat("BBB", MINT_WIF, plynnosc=80, dynamika=50, przeplywy=70, hype=40)
        rowne_a = _kandydat("AAA", MINT_BONK, plynnosc=80, dynamika=50, przeplywy=70, hype=40)
        pierwszy = scout_ranking([rowne_b, rowne_a])
        drugi = scout_ranking([rowne_a, rowne_b])
        self.assertEqual([wiersz["mint"] for wiersz in pierwszy], [MINT_BONK, MINT_WIF])
        self.assertEqual([wiersz["mint"] for wiersz in drugi], [MINT_BONK, MINT_WIF])
        self.assertEqual([wiersz["nazwa"] for wiersz in pierwszy], ["AAA", "BBB"])

    def test_brak_zera_i_bledne_dane(self):
        brak = _kandydat(
            "BRAK",
            MINT_BONK,
            plynnosc=0,
            dynamika=50,
            przeplywy=70,
            hype=40,
            plynnosc_usd=None,
            dex="",
            czas_utc="",
        )
        zero = _kandydat(
            "ZERO",
            MINT_WIF,
            plynnosc=0,
            dynamika=0,
            przeplywy=50,
            hype=0,
            plynnosc_usd=0,
            zmiana_h1_pct=0,
            buys=0,
            sells=0,
            volume_h1=0,
            txns_h1=0,
            czas_utc="2026-12-04T00:00:00",
        )
        blad = _kandydat(
            "BLAD",
            MINT_POPCAT,
            plynnosc_usd="abc",
            zmiana_h1_pct=float("nan"),
            buys=float("inf"),
            sells=10,
            volume_h1="x",
            txns_h1=1,
        )
        ranking = scout_ranking([brak, zero, blad])
        po_mincie = {wiersz["mint"]: wiersz for wiersz in ranking}

        wiersz_brak = po_mincie[MINT_BONK]
        self.assertEqual(wiersz_brak["plynnosc_stan"], "brak")
        self.assertIsNone(wiersz_brak["plynnosc"])
        self.assertNotEqual(wiersz_brak["plynnosc"], 0)
        self.assertIn("płynność brak", wiersz_brak["uzasadnienie"])
        self.assertNotIn("płynność 0,0", wiersz_brak["uzasadnienie"])
        self.assertIsNone(wiersz_brak["zrodlo"])
        self.assertIsNone(wiersz_brak["czas_utc"])
        self.assertNotIn("Czas danych", wiersz_brak["uzasadnienie"])
        self.assertNotIn("Źródło ", wiersz_brak["uzasadnienie"])
        self.assertIsNone(wiersz_brak["wynik"])
        self.assertEqual(wiersz_brak["wynik_stan"], "brak")
        self.assertNotEqual(wiersz_brak["wynik"], 0)
        self.assertIn("Wyniku nie uzupełniono z brakujących wymiarów", wiersz_brak["uzasadnienie"])

        wiersz_zero = po_mincie[MINT_WIF]
        self.assertEqual(wiersz_zero["plynnosc_stan"], "zero")
        self.assertEqual(wiersz_zero["plynnosc"], 0.0)
        self.assertEqual(wiersz_zero["dynamika_stan"], "zero")
        self.assertEqual(wiersz_zero["hype_stan"], "zero")
        self.assertIn("płynność 0,0", wiersz_zero["uzasadnienie"])
        self.assertEqual(wiersz_zero["czas_utc"], "2026-12-04T00:00:00")
        self.assertIn("Czas danych 2026-12-04T00:00:00", wiersz_zero["uzasadnienie"])

        wiersz_blad = po_mincie[MINT_POPCAT]
        self.assertEqual(wiersz_blad["plynnosc_stan"], "blad")
        self.assertIsNone(wiersz_blad["plynnosc"])
        self.assertEqual(wiersz_blad["dynamika_stan"], "blad")
        self.assertEqual(wiersz_blad["przeplywy_stan"], "blad")
        self.assertEqual(wiersz_blad["hype_stan"], "blad")
        self.assertEqual(wiersz_blad["wynik_stan"], "blad")
        self.assertIsNone(wiersz_blad["wynik"])
        self.assertIn("błąd danych", wiersz_blad["uzasadnienie"])
        self.assertNotIn("Wynik 0,0", wiersz_blad["uzasadnienie"])

        puste_wymiary = scout_ranking([{
            "nazwa": "PUSTE",
            "mint": MINT_BONK,
            "rynek": {},
            "wymiary": {},
            "shield": {},
        }])
        self.assertEqual(puste_wymiary[0]["wynik_stan"], "brak")
        self.assertIsNone(puste_wymiary[0]["wynik"])
        self.assertIn("Wyniku nie uzupełniono z brakujących wymiarów", puste_wymiary[0]["uzasadnienie"])
        self.assertFalse(puste_wymiary[0]["dopuszczony"])

        self.assertEqual(scout_ranking(["nie-slownik", None, 3]), [])
        self.assertEqual(scout_ranking(None), [])

    def test_blokada_shield_nie_jest_dopuszczona(self):
        czysty = _kandydat(
            "BONK",
            MINT_BONK,
            plynnosc=90,
            dynamika=80,
            przeplywy=80,
            hype=70,
            plynnosc_usd=500_000,
            zmiana_h1_pct=4,
            buys=80,
            sells=20,
            volume_h1=200_000,
            luka=0.02,
        )
        blokada = _kandydat(
            "GROZNY",
            MINT_WIF,
            plynnosc=99,
            dynamika=99,
            przeplywy=99,
            hype=99,
            plynnosc_usd=2_000_000,
            zmiana_h1_pct=8,
            buys=90,
            sells=10,
            volume_h1=800_000,
            luka=0.03,
            shield=_shield_blokada(),
        )
        ranking = scout_ranking([blokada, czysty])
        grozny = next(wiersz for wiersz in ranking if wiersz["mint"] == MINT_WIF)
        bonk = next(wiersz for wiersz in ranking if wiersz["mint"] == MINT_BONK)
        self.assertEqual(grozny["shield"], "BLOKADA")
        self.assertFalse(grozny["dopuszczony"])
        self.assertIn("Nie dopuszczony do handlu", grozny["uzasadnienie"])
        self.assertNotIn("Dopuszczony do handlu", grozny["uzasadnienie"])
        self.assertIn("BLOKADA", grozny["uzasadnienie"])
        self.assertTrue(bonk["dopuszczony"])
        self.assertIn("Dopuszczony do handlu", bonk["uzasadnienie"])
        self.assertIn("CZYSTO", WERDYKTY_DO_HANDLU)
        self.assertNotIn("BLOKADA", WERDYKTY_DO_HANDLU)

        nieznany = _kandydat("NIEZNANY", MINT_POPCAT, shield=ocen_shield({
            "bazowy": False,
            "sprawdzono_emisje": False,
        }))
        ranking_nieznany = scout_ranking([nieznany])
        self.assertEqual(ranking_nieznany[0]["shield"], "NIEZNANY")
        self.assertFalse(ranking_nieznany[0]["dopuszczony"])
        self.assertIn("Nie dopuszczony do handlu", ranking_nieznany[0]["uzasadnienie"])

    def test_duplikaty_wedlug_mintu(self):
        pierwszy = _kandydat("PIERWSZY", MINT_BONK, plynnosc=10, dynamika=10, przeplywy=10, hype=10)
        drugi = _kandydat("DRUGI", MINT_BONK, plynnosc=99, dynamika=99, przeplywy=99, hype=99)
        inny = _kandydat("WIF", MINT_WIF, plynnosc=20, dynamika=20, przeplywy=20, hype=20)
        bez_mintu_a = _kandydat("A", "", plynnosc=30, dynamika=30, przeplywy=30, hype=30)
        bez_mintu_b = _kandydat("B", "", plynnosc=15, dynamika=15, przeplywy=15, hype=15)
        ranking = scout_ranking([pierwszy, drugi, inny, bez_mintu_a, bez_mintu_b])
        odwrotnie = scout_ranking([drugi, pierwszy, inny, bez_mintu_b, bez_mintu_a])
        mints = [wiersz["mint"] for wiersz in ranking]
        self.assertEqual(mints.count(MINT_BONK), 1)
        bonk = next(wiersz for wiersz in ranking if wiersz["mint"] == MINT_BONK)
        bonk_odwrotnie = next(wiersz for wiersz in odwrotnie if wiersz["mint"] == MINT_BONK)
        self.assertEqual(bonk, bonk_odwrotnie)
        self.assertEqual(bonk["nazwa"], "DRUGI")
        self.assertAlmostEqual(bonk["wynik"], 99.0)
        self.assertEqual(len(ranking), 4)
        nazwy_bez_mintu = [wiersz["nazwa"] for wiersz in ranking if not wiersz["mint"]]
        self.assertEqual(sorted(nazwy_bez_mintu), ["A", "B"])
        self.assertEqual([wiersz["pozycja"] for wiersz in ranking], [1, 2, 3, 4])

        czysty = _kandydat(
            "CZYSTY",
            MINT_POPCAT,
            plynnosc=90,
            dynamika=80,
            przeplywy=80,
            hype=70,
            plynnosc_usd=500_000,
            zmiana_h1_pct=4,
            luka=0.02,
        )
        blokada = _kandydat(
            "BLOK",
            MINT_POPCAT,
            plynnosc=10,
            dynamika=10,
            przeplywy=10,
            hype=10,
            plynnosc_usd=500_000,
            luka=0.02,
            shield=_shield_blokada(),
        )
        po_czystym = scout_ranking([czysty, blokada])
        po_blokadzie = scout_ranking([blokada, czysty])
        self.assertEqual(po_czystym, po_blokadzie)
        self.assertEqual(len([w for w in po_czystym if w["mint"] == MINT_POPCAT]), 1)
        scalony = next(w for w in po_czystym if w["mint"] == MINT_POPCAT)
        self.assertEqual(scalony["nazwa"], "BLOK")
        self.assertAlmostEqual(scalony["wynik"], 10.0)
        self.assertEqual(scalony["shield"], "BLOKADA")
        self.assertFalse(scalony["dopuszczony"])
        self.assertFalse(scalony["kandydat"])
        self.assertIn("Nie dopuszczony do handlu", scalony["uzasadnienie"])
        self.assertNotIn("Dopuszczony do handlu", scalony["uzasadnienie"])

        blok_a = _kandydat(
            "AAA",
            MINT_WIF,
            plynnosc=80,
            dynamika=80,
            przeplywy=80,
            hype=80,
            plynnosc_usd=500_000,
            luka=0.02,
            shield=_shield_blokada(),
        )
        blok_b = _kandydat(
            "BBB",
            MINT_WIF,
            plynnosc=10,
            dynamika=10,
            przeplywy=10,
            hype=10,
            plynnosc_usd=500_000,
            luka=0.02,
            shield=_shield_blokada(),
        )
        wiele_ab = scout_ranking([blok_a, blok_b])
        wiele_ba = scout_ranking([blok_b, blok_a])
        self.assertEqual(wiele_ab, wiele_ba)
        self.assertEqual(wiele_ab[0]["nazwa"], "AAA")
        self.assertEqual(wiele_ab[0]["shield"], "BLOKADA")
        self.assertFalse(wiele_ab[0]["dopuszczony"])

    def test_duplikat_czysto_nieznany_i_blokady_niezalezne_od_kolejnosci(self):
        pola = dict(
            plynnosc=90,
            dynamika=80,
            przeplywy=80,
            hype=70,
            plynnosc_usd=500_000,
            zmiana_h1_pct=4,
            buys=80,
            sells=20,
            volume_h1=200_000,
            luka=0.02,
            dex="raydium",
            czas_utc="2026-12-04T00:00:00",
        )
        czysto = _kandydat("BONK", MINT_BONK, shield=_shield_czysty(), **pola)
        nieznany = _kandydat(
            "BONK",
            MINT_BONK,
            shield=ocen_shield({"bazowy": False, "sprawdzono_emisje": False}),
            **pola,
        )
        po_czysto = scout_ranking([czysto, nieznany])
        po_nieznanym = scout_ranking([nieznany, czysto])
        self.assertEqual(po_czysto, po_nieznanym)
        self.assertEqual(len(po_czysto), 1)
        wiersz = po_czysto[0]
        self.assertEqual(wiersz["shield"], "NIEZNANY")
        self.assertNotEqual(wiersz["shield"], "CZYSTO")
        self.assertFalse(wiersz["dopuszczony"])
        self.assertIn("Nie dopuszczony do handlu", wiersz["uzasadnienie"])
        self.assertNotIn("Dopuszczony do handlu", wiersz["uzasadnienie"])
        self.assertNotIn("NIEZNANY", WERDYKTY_DO_HANDLU)

        oceny = dict(
            plynnosc=10,
            dynamika=10,
            przeplywy=10,
            hype=10,
            plynnosc_usd=500_000,
            luka=0.02,
            shield=_shield_blokada(),
        )
        raydium = _kandydat(
            "BLOK",
            MINT_WIF,
            dex="raydium",
            czas_utc="2026-12-04T00:00:00",
            **oceny,
        )
        orca = _kandydat(
            "BLOK",
            MINT_WIF,
            dex="orca",
            czas_utc="2026-12-04T01:00:00",
            **oceny,
        )
        po_raydium = scout_ranking([raydium, orca])
        po_orca = scout_ranking([orca, raydium])
        self.assertEqual(po_raydium, po_orca)
        self.assertEqual(len(po_raydium), 1)
        blok = po_raydium[0]
        self.assertEqual(blok["shield"], "BLOKADA")
        self.assertEqual(blok["nazwa"], "BLOK")
        self.assertAlmostEqual(blok["wynik"], 10.0)
        self.assertEqual(blok["zrodlo"], "orca")
        self.assertEqual(blok["czas_utc"], "2026-12-04T01:00:00")
        self.assertFalse(blok["dopuszczony"])
        self.assertFalse(blok["kandydat"])

    def test_duplikat_brak_nie_ukrywa_bledu_danych(self):
        wspolne = dict(
            plynnosc=80,
            dynamika=50,
            przeplywy=70,
            hype=40,
            plynnosc_usd=500_000,
            zmiana_h1_pct=4,
            sells=10,
            luka=0.02,
        )
        brak = _kandydat("BONK", MINT_BONK, buys=None, **wspolne)
        blad = _kandydat("BONK", MINT_BONK, buys="abc", **wspolne)
        po_braku = scout_ranking([brak, blad])
        po_bledzie = scout_ranking([blad, brak])
        self.assertEqual(po_braku, po_bledzie)
        self.assertEqual(len(po_braku), 1)
        wiersz = po_braku[0]
        self.assertEqual(wiersz["przeplywy_stan"], "blad")
        self.assertNotEqual(wiersz["przeplywy_stan"], "brak")
        self.assertEqual(wiersz["wynik_stan"], "blad")
        self.assertIsNone(wiersz["wynik"])
        self.assertFalse(wiersz["dopuszczony"])
        self.assertIn("przepływy błąd danych", wiersz["uzasadnienie"])
        self.assertIn("Nie dopuszczony do handlu", wiersz["uzasadnienie"])
        klucz_brak = stanowisko._pole_porownania({"buys": None}, "buys")
        klucz_blad = stanowisko._pole_porownania({"buys": "abc"}, "buys")
        self.assertNotEqual(klucz_brak, klucz_blad)
        self.assertEqual(stanowisko._stan_wartosci(None)[0], "brak")
        self.assertEqual(stanowisko._stan_wartosci("abc")[0], "blad")

    def test_ujemne_i_poza_skala_to_blad(self):
        ujemne_kupna = _kandydat(
            "UJEMNE",
            MINT_BONK,
            plynnosc=80,
            dynamika=4,
            przeplywy=70,
            hype=40,
            plynnosc_usd=500_000,
            zmiana_h1_pct=4,
            buys=-1,
            sells=10,
            luka=0.02,
        )
        wiersz_kupna = scout_ranking([ujemne_kupna])[0]
        self.assertEqual(wiersz_kupna["przeplywy_stan"], "blad")
        self.assertIsNone(wiersz_kupna["przeplywy"])
        self.assertEqual(wiersz_kupna["wynik_stan"], "blad")
        self.assertIsNone(wiersz_kupna["wynik"])
        self.assertFalse(wiersz_kupna["dopuszczony"])
        self.assertFalse(wiersz_kupna["kandydat"])
        self.assertIn("przepływy błąd danych", wiersz_kupna["uzasadnienie"])
        self.assertIn("Nie dopuszczony do handlu", wiersz_kupna["uzasadnienie"])
        self.assertNotIn("Dopuszczony do handlu", wiersz_kupna["uzasadnienie"])

        poza_skala = _kandydat(
            "SKALA",
            MINT_WIF,
            plynnosc=1000,
            dynamika=1000,
            przeplywy=1000,
            hype=1000,
            plynnosc_usd=500_000,
            zmiana_h1_pct=4,
            buys=80,
            sells=20,
            luka=0.02,
        )
        wiersz_skali = scout_ranking([poza_skala])[0]
        self.assertEqual(wiersz_skali["plynnosc_stan"], "blad")
        self.assertEqual(wiersz_skali["dynamika_stan"], "blad")
        self.assertEqual(wiersz_skali["przeplywy_stan"], "blad")
        self.assertEqual(wiersz_skali["hype_stan"], "blad")
        self.assertEqual(wiersz_skali["wynik_stan"], "blad")
        self.assertIsNone(wiersz_skali["wynik"])
        self.assertNotEqual(wiersz_skali["wynik"], 1000)
        self.assertFalse(wiersz_skali["dopuszczony"])
        self.assertFalse(wiersz_skali["kandydat"])
        self.assertIn("błąd danych", wiersz_skali["uzasadnienie"])
        self.assertNotIn("Dopuszczony do handlu", wiersz_skali["uzasadnienie"])

        ujemna_plynnosc = _kandydat(
            "PLYN",
            MINT_POPCAT,
            plynnosc_usd=-100,
            zmiana_h1_pct=4,
            luka=0.02,
        )
        wiersz_plyn = scout_ranking([ujemna_plynnosc])[0]
        self.assertEqual(wiersz_plyn["plynnosc_stan"], "blad")
        self.assertFalse(wiersz_plyn["dopuszczony"])

        ujemny_wolumen = _kandydat(
            "WOL",
            MINT_BONK,
            plynnosc_usd=500_000,
            zmiana_h1_pct=4,
            volume_h1=-1,
            luka=0.02,
        )
        wiersz_wol = scout_ranking([ujemny_wolumen])[0]
        self.assertEqual(wiersz_wol["hype_stan"], "blad")
        self.assertEqual(wiersz_wol["wynik_stan"], "blad")
        self.assertFalse(wiersz_wol["dopuszczony"])

        ujemna_zmiana = _kandydat(
            "SPADEK",
            MINT_WIF,
            plynnosc=80,
            dynamika=80,
            przeplywy=30,
            hype=40,
            plynnosc_usd=500_000,
            zmiana_h1_pct=-4,
            buys=20,
            sells=80,
            luka=0.02,
        )
        wiersz_spadek = scout_ranking([ujemna_zmiana])[0]
        self.assertEqual(wiersz_spadek["dynamika_stan"], "liczba")
        self.assertEqual(wiersz_spadek["dynamika"], 80.0)
        self.assertNotEqual(wiersz_spadek["dynamika_stan"], "blad")
        self.assertTrue(wiersz_spadek["dopuszczony"])

    def test_zero_zrodla_nie_bierze_starej_oceny(self):
        moneta = _kandydat(
            "ZERO",
            MINT_BONK,
            plynnosc=80,
            dynamika=50,
            przeplywy=70,
            hype=40,
            plynnosc_usd=0,
            zmiana_h1_pct=0,
            buys=0,
            sells=0,
            volume_h1=0,
            txns_h1=0,
        )
        wiersz = scout_ranking([moneta])[0]
        self.assertEqual(wiersz["plynnosc_stan"], "zero")
        self.assertEqual(wiersz["plynnosc"], 0.0)
        self.assertNotEqual(wiersz["plynnosc"], 80)
        self.assertIn("płynność 0,0", wiersz["uzasadnienie"])
        self.assertNotIn("płynność 80,0", wiersz["uzasadnienie"])

    def test_scout_nie_woła_http_i_nie_sklada_zlecen(self):
        kod = inspect.getsource(scout_ranking)
        self.assertNotIn("pobierz_json", kod)
        self.assertNotIn("pobierz_z_naglowkami", kod)
        self.assertNotIn("urllib", kod)
        self.assertNotIn("http.client", kod)
        self.assertNotIn("execution_trader", kod)
        self.assertNotIn("zapisz_decyzje", kod)
        self.assertNotIn("otwieracz", kod)
        self.assertNotIn("decyzja_monety", kod)
        kod_pliku = Path(stanowisko.__file__).read_text(encoding="utf-8")
        self.assertIn('str(wiersz.get("moneta") or "") != "SOL"', kod_pliku)
        self.assertIn("ExecutionTrader obsługuje wyłącznie SOL", kod_pliku)
        self.assertIn("def scout_ranking(", kod_pliku)
        self.assertIn("def validator(", kod_pliku)
        self.assertIn("def risk_engine(", kod_pliku)
        self.assertEqual(INTERWAL_S, 0.4)
        self.assertEqual(OCENA_CO_S, 15.0)
        self.assertEqual(WYSLANO_ON_CHAIN, "nie")
        self.assertNotIn("send_transaction", kod_pliku)
        self.assertNotIn('wyslano_on_chain = "tak"', kod_pliku)

        przed = stanowisko._liczniki["pobrania"]
        przed_jup = stanowisko._liczniki["jupiter_zapytania"]
        przed_cg = stanowisko._liczniki["coingecko_zapytania"]
        przed_dziennik = list(stanowisko._dziennik)
        moneta = _kandydat("BONK", MINT_BONK, luka=0.02, plynnosc_usd=500_000, zmiana_h1_pct=4)
        ranking = scout_ranking([moneta])
        self.assertEqual(len(ranking), 1)
        self.assertEqual(stanowisko._liczniki["pobrania"], przed)
        self.assertEqual(stanowisko._liczniki["jupiter_zapytania"], przed_jup)
        self.assertEqual(stanowisko._liczniki["coingecko_zapytania"], przed_cg)
        self.assertEqual(stanowisko._dziennik, przed_dziennik)

    def test_snapshot_ma_scout_i_zostawia_role(self):
        stanowisko._state["monety"] = [
            _kandydat("BONK", MINT_BONK, plynnosc_usd=500_000, zmiana_h1_pct=4, luka=0.02),
            _kandydat("GROZNY", MINT_WIF, shield=_shield_blokada(), plynnosc_usd=500_000, luka=0.02),
        ]
        przed = stanowisko._liczniki["pobrania"]
        widok = snapshot()
        self.assertEqual(stanowisko._liczniki["pobrania"], przed)
        nazwy = [agent["nazwa"] for agent in widok["agenci"]]
        self.assertIn("Scout", nazwy)
        self.assertIn("Validator", nazwy)
        self.assertIn("Risk Engine", nazwy)
        self.assertIn("ExecutionTrader", nazwy)
        self.assertIn("Portfolio Manager", nazwy)
        self.assertEqual(nazwy.count("Scout"), 1)
        scout = next(agent for agent in widok["agenci"] if agent["nazwa"] == "Scout")
        self.assertEqual(scout["stan"], "AKTYWNY")
        self.assertIn("Bez zleceń", scout["tekst"])
        self.assertEqual(len(widok["scout"]), 2)
        grozny = next(wiersz for wiersz in widok["scout"] if wiersz["mint"] == MINT_WIF)
        self.assertFalse(grozny["dopuszczony"])
        self.assertEqual(widok["execution"]["wyslano_on_chain"], "nie")
        self.assertEqual(widok["portfel"]["wyplaty"], "ZAKAZANE")
        self.assertEqual(widok["risk"]["udzial_max"], 0.35)
        self.assertIn("radar", widok)
        self.assertIn("risk", widok)
        self.assertIn("dziennik", widok)

        html = Path(stanowisko.__file__).with_name("app.py").read_text(encoding="utf-8")
        self.assertIn('id="scout"', html)
        self.assertIn('id="scout-karta"', html)
        self.assertIn("Scout", html)
        self.assertIn("DRY_RUN", html)
        self.assertIn("ExecutionTrader:", html)
        self.assertIn("Validator:", html)
        self.assertIn("Risk Engine:", html)
        self.assertIn("renderScout", html)
        self.assertIn("plWymiar", html)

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


if __name__ == "__main__":
    unittest.main()
