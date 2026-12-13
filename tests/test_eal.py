"""EAL calculators. Expected values are worked out by hand from the law text and the official amounts orders."""
import unittest
from decimal import Decimal

from dkactuary import eal
from dkactuary.errors import InputError


class Table(unittest.TestCase):
    def test_official_amounts_2027(self):
        # BEK nr 1140 af 02/12/2026 § 2
        r = eal.eal_satser(dato="2027-06-30")
        self.assertEqual(r["beloeb"], {
            "svie_smerte_pr_dag": "255", "svie_smerte_max": "99000", "men_100_pct": "1135500", "men_max": "1361000",
            "erhvervsevnetab_max": "11918500", "normalaarsloen_under_15": "546500", "forsoergertab_min": "1275000",
            "overgangsbeloeb": "214000"})
        self.assertEqual(r["reguleringsprocent"], "2.9")
        self.assertEqual(r["kilde"]["bekendtgoerelse"], "BEK nr 1140 af 02/12/2026")

    def test_every_year_follows_from_the_previous(self):
        # § 15, stk. 1: amount × (1 + reg%) rounded to 500 (5 for the daily amount); orders regulate the unrounded
        # amounts, so allow one rounding step of difference.
        years = eal._years()
        for y in range(min(years) + 1, max(years) + 1):
            f = 1 + Decimal(years[y]["reguleringsprocent"]) / 100
            for k, v in years[y]["beloeb"].items():
                step = 5 if k == "svie_smerte_pr_dag" else 500
                prev = Decimal(years[y - 1]["beloeb"][k])
                self.assertLessEqual(abs(prev * f - v), step, f"{y} {k}")

    def test_year_outside_table(self):
        with self.assertRaises(InputError):
            eal.eal_satser(dato="2007-05-01")


class SvieSmerte(unittest.TestCase):
    def test_days(self):
        self.assertEqual(eal.svie_og_smerte(sygedage=100, forfaldsdato="2026-04-01")["godtgoerelse"], "25000.00")

    def test_cap(self):
        self.assertEqual(eal.svie_og_smerte(sygedage=1000, forfaldsdato="2026-04-01")["godtgoerelse"], "96000.00")

    def test_bad_days(self):
        with self.assertRaises(InputError):
            eal.svie_og_smerte(sygedage=-1, forfaldsdato="2026-04-01")


class VarigtMen(unittest.TestCase):
    def test_basic_and_age(self):
        # 1.135.500 × 15 % = 170.325; age 45: 6 % → 160.105,50
        r = eal.varigt_men(mengrad=15, alder=45, forfaldsdato="2027-03-01")
        self.assertEqual(r["godtgoerelse"], "160105.50")

    def test_age_from_birthdate(self):
        # born 1960-07-01, injured 2025-06-30: 64 years → 25 + 5 = 30 %; 1.103.500 × 10 % × 0,70 = 77.245
        r = eal.varigt_men(mengrad=10, foedselsdato="1960-07-01", skadesdato="2025-06-30", forfaldsdato="2026-01-15")
        self.assertEqual(r["aldersnedsaettelse_pct"], "30")
        self.assertEqual(r["godtgoerelse"], "77245.00")

    def test_reduction_stops_at_69(self):
        # 69 and 80 both give 30 + 10 = 40 %
        a = eal.varigt_men(mengrad=20, alder=69, forfaldsdato="2026-01-15")
        b = eal.varigt_men(mengrad=20, alder=80, forfaldsdato="2026-01-15")
        self.assertEqual(a["aldersnedsaettelse_pct"], "40")
        self.assertEqual(a["godtgoerelse"], b["godtgoerelse"])

    def test_below_5_percent(self):
        self.assertEqual(eal.varigt_men(mengrad="4.9", alder=30, forfaldsdato="2026-01-15")["godtgoerelse"], "0.00")

    def test_maximum(self):
        # 1.103.500 × 120 % = 1.324.200 > max 1.322.500
        self.assertEqual(eal.varigt_men(mengrad=120, alder=20, forfaldsdato="2026-01-15")["godtgoerelse"],
                         "1322500.00")

    def test_needs_age(self):
        with self.assertRaises(InputError):
            eal.varigt_men(mengrad=10, forfaldsdato="2026-01-15")


class Erhvervsevnetab(unittest.TestCase):
    def test_regulated_and_reduced(self):
        # 400.000 × 1,039 × 1,048 = 435.548,80 → 435.500; × 30 % × 10 = 1.306.500; age 44: 15 % → 1.110.525
        r = eal.erhvervsevnetab(aarsloen=400000, erhvervsevnetab=30, foedselsdato="1980-05-10",
                                skadesdato="2024-06-01", forfaldsdato="2026-02-01")
        self.assertEqual(r["erstatning"], "1110525.00")

    def test_unrounded_aarsloen(self):
        # 435.548,80 × 3 = 1.306.646,40 × 0,85 = 1.110.649,44
        r = eal.erhvervsevnetab(aarsloen=400000, erhvervsevnetab=30, alder=44, skadesdato="2024-06-01",
                                forfaldsdato="2026-02-01", afrund_aarsloen=False)
        self.assertEqual(r["erstatning"], "1110649.44")

    def test_already_regulated(self):
        r = eal.erhvervsevnetab(aarsloen=500000, erhvervsevnetab=50, alder=25, skadesdato="2020-01-01",
                                forfaldsdato="2026-02-01", aarsloen_er_reguleret=True)
        self.assertEqual(r["erstatning"], "2500000.00")

    def test_age_55_plus(self):
        # age 57: 28 + 2×3 = 34 %; same-year so no regulation: 300.000 × 100 % × 10 × 0,66 = 1.980.000
        r = eal.erhvervsevnetab(aarsloen=300000, erhvervsevnetab=100, alder=57, skadesdato="2026-02-01",
                                forfaldsdato="2026-09-01")
        self.assertEqual(r["aldersnedsaettelse_pct"], "34")
        self.assertEqual(r["erstatning"], "1980000.00")

    def test_maximum_then_reduction(self):
        # 2.000.000 × 10 = 20.000.000 → max 11.582.500 (2026); age 30: 1 % → 11.466.675
        r = eal.erhvervsevnetab(aarsloen=2000000, erhvervsevnetab=100, alder=30, skadesdato="2026-02-01",
                                forfaldsdato="2026-09-01")
        self.assertEqual(r["erstatning"], "11466675.00")

    def test_below_15_percent(self):
        r = eal.erhvervsevnetab(aarsloen=400000, erhvervsevnetab=10, alder=40, skadesdato="2026-01-02",
                                forfaldsdato="2026-09-01")
        self.assertEqual(r["erstatning"], "0.00")

    def test_child_under_15(self):
        # § 8: 531.000 × 20 % × 10 = 1.062.000
        r = eal.erhvervsevnetab(mengrad=20, alder=12, skadesdato="2026-01-02", forfaldsdato="2026-09-01")
        self.assertEqual(r["erstatning"], "1062000.00")

    def test_child_needs_mengrad(self):
        with self.assertRaises(InputError):
            eal.erhvervsevnetab(erhvervsevnetab=30, alder=12, skadesdato="2026-01-02", forfaldsdato="2026-09-01")

    def test_injury_after_forfald(self):
        with self.assertRaises(InputError):
            eal.erhvervsevnetab(aarsloen=1, erhvervsevnetab=30, alder=40, skadesdato="2026-09-02",
                                forfaldsdato="2026-09-01")

    def test_unknown_parameter(self):
        with self.assertRaises(InputError):
            eal.erhvervsevnetab(aarsloen=1, erhvervsevnetab=30, alder=40, skadesdato="2026-01-02", foo=1)


class Forsoergertab(unittest.TestCase):
    def test_spouse_and_child(self):
        # 500.000 × 10 × 30 % = 1.500.000; age 40: 11 % → 1.335.000; overgangsbeløb 208.000 (2026)
        # child born 2016-03-01: 96 months to 18 × 1.700 = 163.200
        r = eal.forsoergertab(aarsloen=500000, alder=40, doedsdato="2026-03-01", forfaldsdato="2026-05-01",
                              boern=[{"foedselsdato": "2016-03-01", "maanedligt_bidrag": 1700}])
        self.assertEqual(r["aegtefaelle_samlever"]["forsoergertabserstatning"], "1335000.00")
        self.assertEqual(r["aegtefaelle_samlever"]["overgangsbeloeb"], "208000.00")
        self.assertEqual(r["boern"][0], {"barn": 1, "maaneder": 96, "erstatning": "163200.00"})
        self.assertEqual(r["i_alt"], "1706200.00")

    def test_minimum_then_age_reduction(self):
        # 200.000 × 10 × 30 % = 600.000 < minimum 1.239.000 (2026); age 35: 6 % → 1.164.660
        r = eal.forsoergertab(aarsloen=200000, alder=35, doedsdato="2026-03-01", forfaldsdato="2026-05-01")
        self.assertEqual(r["aegtefaelle_samlever"]["forsoergertabserstatning"], "1164660.00")

    def test_minimum_waived(self):
        r = eal.forsoergertab(aarsloen=200000, alder=25, doedsdato="2026-03-01", forfaldsdato="2026-05-01",
                              fravig_minimum=True)
        self.assertEqual(r["aegtefaelle_samlever"]["forsoergertabserstatning"], "600000.00")

    def test_children_only_sole_provider_regulated(self):
        # 12 months × 2.000 × 2 = 48.000, regulated 1 Jan 2026 by 4,8 % = 50.304
        r = eal.forsoergertab(doedsdato="2025-03-01", forfaldsdato="2026-02-01", aegtefaelle_samlever=False,
                              eneforsoerger=True, boern=[{"foedselsdato": "2008-03-01", "maanedligt_bidrag": 2000}])
        self.assertEqual(r["boern"][0]["maaneder"], 12)
        self.assertEqual(r["i_alt"], "50304.00")

    def test_nothing_to_calculate(self):
        with self.assertRaises(InputError):
            eal.forsoergertab(doedsdato="2026-03-01", forfaldsdato="2026-05-01", aegtefaelle_samlever=False)


if __name__ == "__main__":
    unittest.main()
