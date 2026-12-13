"""Tests for dkactuary.aktuar.

Expected values are worked out by hand in the comments next to each assertion. Inputs are chosen so the
results are exact decimals (e.g. rate 0.25 gives discount factors 0.8 and 0.64). Some cases are ported from
the upstream turkactuary-mcp tests and public eval fixtures (marked "upstream").
"""

import inspect
import unittest
from decimal import Decimal
from pathlib import Path

from dkactuary.aktuar import (
    TOOLS,
    Tool,
    annuity,
    bornhuetter_ferguson,
    chain_ladder,
    combined_ratio,
    credibility_estimate,
    earned_exposure,
    gamma_severity_glm,
    invoke_tool,
    life_annuity_pv,
    life_cashflow_projection,
    life_insurance_pv,
    poisson_glm,
    portfolio_metrics,
    present_value,
    xl_layer_recovery,
)
from dkactuary.errors import InputError

MODULE = Path(__file__).resolve().parents[1] / "src" / "dkactuary" / "aktuar.py"


class PresentValueTest(unittest.TestCase):
    def test_single_cashflow(self):  # upstream: 110 / 1.1 = 100
        result = present_value([{"period": 1, "amount": "110"}], "0.10")
        self.assertEqual(result, {"present_value": "100", "period_rate": "0.1"})

    def test_two_cashflows(self):  # upstream eval: 55000/1.1 + 60500/1.21 = 50000 + 50000
        flows = [{"period": 1, "amount": "55000"}, {"period": 2, "amount": "60500"}]
        self.assertEqual(present_value(flows, "0.10")["present_value"], "100000")

    def test_period_zero_is_undiscounted(self):  # upstream eval: 10000 + 26620/1.331 = 10000 + 20000
        flows = [{"period": 0, "amount": "10000"}, {"period": 3, "amount": "26620"}]
        self.assertEqual(present_value(flows, "0.10")["present_value"], "30000")

    def test_invalid_inputs(self):
        for flows, rate in [
            ([], "0.10"),  # upstream: empty list
            ([{"period": 1, "amount": "1"}], "NaN"),  # upstream: NaN rate
            ([{"period": 1, "amount": "1"}], "-1"),  # rate must exceed -1
            ([{"period": 1, "amount": "1"}], "10%"),  # percent strings are not accepted
            ([{"period": 1, "amount": "1"}], "0,10"),  # comma decimal separator is not accepted
            ([{"period": 1, "amount": "1"}], True),  # bool is not a number
            ([{"period": 1}], "0.1"),  # missing amount
            ([{"period": 1, "amount": "1", "x": 1}], "0.1"),  # extra key
            ([{"period": -1, "amount": "1"}], "0.1"),  # negative period
        ]:
            with self.subTest(flows=flows, rate=rate), self.assertRaises(InputError):
                present_value(flows, rate)


class AnnuityTest(unittest.TestCase):
    def test_immediate(self):  # 100/1.25 + 100/1.5625 = 80 + 64
        result = annuity("100", "0.25", 2)
        self.assertEqual(result["present_value"], "144")
        self.assertEqual(result["periods"], 2)
        self.assertEqual(result["timing"], "immediate")

    def test_due(self):  # 100 + 100/1.25 = 180
        self.assertEqual(annuity("100", "0.25", 2, "due")["present_value"], "180")

    def test_zero_rate(self):  # no discounting: 3 * 100
        self.assertEqual(annuity("100", "0", 3)["present_value"], "300")

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            annuity("100", "0.1", 0)  # periods must be >= 1
        with self.assertRaises(InputError):
            annuity("100", "0.1", 2, "advance")  # timing must be immediate or due
        with self.assertRaises(InputError):
            annuity("100", "0.1", True)  # bool is not an integer


class LifeInsurancePvTest(unittest.TestCase):
    def test_two_period_term(self):
        # Period 1: 1 * 0.1 * 1000 / 1.25 = 80; survival 0.9.
        # Period 2: 0.9 * 0.2 * 1000 / 1.5625 = 115.2; survival 0.9 * 0.8 = 0.72.
        result = life_insurance_pv(["0.1", "0.2"], "1000", "0.25")
        self.assertEqual(result["present_value"], "195.2")
        self.assertEqual(result["terminal_survival_probability"], "0.72")
        self.assertEqual(result["benefit_timing"], "death_period_end")

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            life_insurance_pv(["10"], "1000", "0.1")  # percent instead of probability
        with self.assertRaises(InputError):
            life_insurance_pv(["0.1"], "-1", "0.1")  # negative benefit
        with self.assertRaises(InputError):
            life_insurance_pv([], "1000", "0.1")  # empty qx


class ChainLadderTest(unittest.TestCase):
    TRIANGLE = [["100", "150", "180"], ["140", "210"], ["200"]]

    def test_three_by_three_by_hand(self):
        # f0 = (150 + 210) / (100 + 140) = 1.5; f1 = 180 / 150 = 1.2.
        # Age-to-ultimate: [1.5 * 1.2, 1.2, 1] = [1.8, 1.2, 1].
        # Ultimates: 180 * 1, 210 * 1.2 = 252, 200 * 1.8 = 360 -> total 792.
        # Reserves: 0, 42, 160 -> total 202.
        result = chain_ladder(self.TRIANGLE, "paid")
        self.assertEqual(result["development_factors"], ["1.5", "1.2"])
        self.assertEqual(result["age_to_ultimate"], ["1.8", "1.2", "1"])
        self.assertEqual(result["ultimate_by_origin"], ["180", "252", "360"])
        self.assertEqual(result["reserve_by_origin"], ["0", "42", "160"])
        self.assertEqual(result["total_ultimate"], "792")
        self.assertEqual(result["total_reserve"], "202")
        self.assertEqual(result["reserve_interpretation"], "total_unpaid")
        self.assertEqual(result["tail_factor"], "1")

    def test_square_triangle_with_nulls_is_equivalent(self):
        square = [["100", "150", "180"], ["140", "210", None], ["200", None, None]]
        self.assertEqual(chain_ladder(square, "paid"), chain_ladder(self.TRIANGLE, "paid"))

    def test_upstream_two_by_two(self):  # upstream: f = 100/80 = 1.25; 120 * 0.25 = 30
        self.assertEqual(chain_ladder([["80", "100"], ["120"]], "paid")["total_reserve"], "30")

    def test_incurred_with_tail(self):
        # f = 300/250 = 1.2; cdf = [1.2 * 1.05, 1.05] = [1.26, 1.05].
        # Ultimates 300 * 1.05 = 315, 400 * 1.26 = 504; reserves 15 + 104 = 119.
        result = chain_ladder([["250", "300"], ["400"]], "incurred", "1.05")
        self.assertEqual(result["age_to_ultimate"], ["1.26", "1.05"])
        self.assertEqual(result["total_reserve"], "119")
        self.assertEqual(result["reserve_interpretation"], "development_above_reported")

    def test_invalid_inputs(self):
        cases = [
            (self.TRIANGLE, "reported", "1"),  # basis must be paid or incurred
            ([["100", "90"], ["50"]], "paid", "1"),  # cumulative triangle decreases
            ([["-1", "5"], ["3"]], "paid", "1"),  # negative cumulative loss
            ([["100", "150"], ["100", "120"]], "paid", "1"),  # unobserved cell is not null
            ([["100"]], "paid", "1"),  # fewer than 2 rows
            ([["0", "5"], ["3"]], "paid", "1"),  # zero factor denominator
            (self.TRIANGLE, "paid", "0.9"),  # tail factor below 1
        ]
        for triangle, basis, tail in cases:
            with self.subTest(triangle=triangle, basis=basis, tail=tail), self.assertRaises(InputError):
                chain_ladder(triangle, basis, tail)


class BornhuetterFergusonTest(unittest.TestCase):
    def test_two_by_two_by_hand(self):
        # f = 180/120 = 1.5; cdf = [1.5, 1].
        # Origin 0 is fully developed: reserve 0. Origin 1: expected 400 * 0.75 = 300,
        # unemerged (1.5 - 1) / 1.5 = 1/3, reserve 300 / 3 = 100, ultimate 160 + 100 = 260.
        result = bornhuetter_ferguson([["120", "180"], ["160"]], "paid", ["300", "400"], ["0.70", "0.75"])
        self.assertEqual(result["expected_ultimate_by_origin"], ["210", "300"])
        self.assertEqual(result["reserve_by_origin"], ["0", "100"])
        self.assertEqual(result["ultimate_by_origin"], ["180", "260"])
        self.assertEqual(result["total_reserve"], "100")
        self.assertEqual(result["total_ultimate"], "440")
        self.assertEqual(result["unemerged_fraction_by_origin"][0], "0")
        self.assertTrue(result["unemerged_fraction_by_origin"][1].startswith("0.33333333"))

    def test_three_by_three_by_hand(self):
        # Same triangle as the chain ladder test: cdf [1.8, 1.2, 1].
        # Origin 1: 1000 * 0.5 * 0.2/1.2 = 83.333...; origin 2: 1000 * 0.6 * 0.8/1.8 = 266.666...
        # Total reserve = 250/3 + 800/3 = 350.
        result = bornhuetter_ferguson([["100", "150", "180"], ["140", "210"], ["200"]], "paid",
                                      ["1000", "1000", "1000"], ["0.5", "0.5", "0.6"])
        self.assertEqual(Decimal(result["total_reserve"]).quantize(Decimal("1e-20")), Decimal(350))

    def test_invalid_inputs(self):
        triangle = [["120", "180"], ["160"]]
        with self.assertRaises(InputError):
            bornhuetter_ferguson(triangle, "paid", ["300"], ["0.7", "0.75"])  # length mismatch
        with self.assertRaises(InputError):
            bornhuetter_ferguson(triangle, "paid", ["300", "-1"], ["0.7", "0.75"])  # negative premium
        with self.assertRaises(InputError):
            bornhuetter_ferguson(triangle, "paid", "300", ["0.7", "0.75"])  # not a list


class PortfolioMetricsTest(unittest.TestCase):
    def test_by_hand(self):
        # 800 / 10000 = 0.08; 24e6 / 800 = 30000; 24e6 / 10000 = 2400; 24e6 / 32e6 = 0.75.
        result = portfolio_metrics("10000", 800, "24000000", "32000000")
        self.assertEqual(result, {"frequency": "0.08", "average_severity": "30000",
                                  "pure_premium": "2400", "loss_ratio": "0.75"})

    def test_no_claims_has_no_severity(self):
        self.assertIsNone(portfolio_metrics("100", 0, "0", "50")["average_severity"])

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            portfolio_metrics("0", 1, "10", "10")  # zero exposure
        with self.assertRaises(InputError):
            portfolio_metrics("10", 0, "5", "10")  # zero claims but positive loss
        with self.assertRaises(InputError):
            portfolio_metrics("10", 1, "-5", "10")  # negative loss


class LifeAnnuityPvTest(unittest.TestCase):
    def test_immediate_by_hand(self):
        # End of period 1: 0.9 * 100 / 1.25 = 72; end of period 2: 0.72 * 100 / 1.5625 = 46.08.
        result = life_annuity_pv(["0.1", "0.2"], "100", "0.25")
        self.assertEqual(result["present_value"], "118.08")
        self.assertEqual(result["expected_payment_count"], "1.62")
        self.assertEqual(result["terminal_survival_probability"], "0.72")

    def test_due_by_hand(self):
        # Start of period 1: 100 (certain); start of period 2: 0.9 * 100 / 1.25 = 72.
        result = life_annuity_pv(["0.1", "0.2"], "100", "0.25", "due")
        self.assertEqual(result["present_value"], "172")
        self.assertEqual(result["expected_payment_count"], "1.9")
        self.assertEqual(result["timing"], "due")

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            life_annuity_pv(["1.5"], "100", "0.1")
        with self.assertRaises(InputError):
            life_annuity_pv(["0.1"], "100", "0.1", "end")


class XlLayerRecoveryTest(unittest.TestCase):
    LOSSES = ["150000", "420000", "900000"]

    def test_one_reinstatement(self):
        # upstream eval. Aggregate 500000 * 2 = 1000000. Recoveries 0, 220000, min(700000, 500000) = 500000.
        result = xl_layer_recovery(self.LOSSES, "200000", "500000", 1)
        self.assertEqual(result["recovery_by_loss"], ["0", "220000", "500000"])
        self.assertEqual(result["total_recovery"], "720000")
        self.assertEqual(result["gross_losses"], "1470000")
        self.assertEqual(result["net_retained"], "750000")
        self.assertEqual(result["aggregate_cover"], "1000000")
        self.assertEqual(result["aggregate_remaining"], "280000")

    def test_aggregate_exhausted(self):
        # No reinstatement: aggregate 500000; the third loss only gets 500000 - 220000 = 280000.
        result = xl_layer_recovery(self.LOSSES, "200000", "500000", 0)
        self.assertEqual(result["recovery_by_loss"], ["0", "220000", "280000"])
        self.assertEqual(result["aggregate_remaining"], "0")

    def test_unlimited_aggregate(self):  # upstream eval: 0 + min(250000, 200000)
        result = xl_layer_recovery(["80000", "350000"], "100000", "200000")
        self.assertEqual(result["total_recovery"], "200000")
        self.assertEqual(result["net_retained"], "230000")
        self.assertIsNone(result["aggregate_cover"])
        self.assertIsNone(result["aggregate_remaining"])

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            xl_layer_recovery(["1"], "-1", "10")
        with self.assertRaises(InputError):
            xl_layer_recovery(["1"], "0", "0")
        with self.assertRaises(InputError):
            xl_layer_recovery(["-1"], "0", "10")
        with self.assertRaises(InputError):
            xl_layer_recovery(["1"], "0", "10", 101)


class CredibilityEstimateTest(unittest.TestCase):
    def test_by_hand(self):  # Z = 600 / (600 + 400) = 0.6; 0.6 * 1400 + 0.4 * 1000 = 1240
        result = credibility_estimate("1400", "600", "1000", "400")
        self.assertEqual(result["credibility_factor"], "0.6")
        self.assertEqual(result["estimate"], "1240")

    def test_zero_exposure_gives_prior(self):
        self.assertEqual(credibility_estimate("5", "0", "3", "10")["estimate"], "3")

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            credibility_estimate("1", "10", "1", "0")
        with self.assertRaises(InputError):
            credibility_estimate("1", "-1", "1", "5")


class EarnedExposureTest(unittest.TestCase):
    def test_by_hand(self):
        # Period 2025: full-year policy 365 days; 2025-07-01..2026-07-01 overlaps Jul-Dec = 184 days;
        # 2024-03-01..2025-01-15 overlaps 14 days of January; a 2023 policy overlaps 0 days.
        policies = [{"start": "2025-01-01", "end": "2026-01-01"}, {"start": "2025-07-01", "end": "2026-07-01"},
                    {"start": "2024-03-01", "end": "2025-01-15"}, {"start": "2023-01-01", "end": "2024-01-01"}]
        result = earned_exposure(policies, "2025-01-01", "2026-01-01", 365)
        self.assertEqual(result["days_by_policy"], [365, 184, 14, 0])
        self.assertEqual(result["earned_days"], 563)
        self.assertEqual(result["days_per_year"], 365)
        self.assertTrue(result["earned_exposure_years"].startswith("1.542465753"))  # 563 / 365

    def test_360_day_basis(self):
        # 2025-01-01..2025-06-30 = 31 + 28 + 31 + 30 + 31 + 29 = 180 days -> 180 / 360 = 0.5.
        result = earned_exposure([{"start": "2025-01-01", "end": "2025-06-30"}], "2025-01-01", "2026-01-01", 360)
        self.assertEqual(result["earned_days"], 180)
        self.assertEqual(result["earned_exposure_years"], "0.5")

    def test_invalid_inputs(self):
        ok = [{"start": "2025-01-01", "end": "2026-01-01"}]
        for policies, start, end, base in [
            (ok, "2025-01-01", "2025-01-01", 365),  # empty period
            (ok, "2025-13-01", "2026-01-01", 365),  # invalid date
            (ok, "2025-01-01", "2026-01-01", 365.0),  # days_per_year not an integer
            (ok, "2025-01-01", "2026-01-01", 400),  # days_per_year outside 360-366
            ([{"start": "2025-06-01", "end": "2025-01-01"}], "2025-01-01", "2026-01-01", 365),  # end before start
            ([{"start": "2025-01-01"}], "2025-01-01", "2026-01-01", 365),  # missing end
            ([], "2025-01-01", "2026-01-01", 365),  # no policies
        ]:
            with self.subTest(policies=policies, start=start, end=end, base=base), self.assertRaises(InputError):
                earned_exposure(policies, start, end, base)


class CombinedRatioTest(unittest.TestCase):
    def test_by_hand(self):  # upstream eval: (18 + 1.5) / 30 = 0.65; (4.5 + 3) / 30 = 0.25
        result = combined_ratio("18000000", "1500000", "4500000", "3000000", "30000000")
        self.assertEqual(result, {"loss_ratio_incl_lae": "0.65", "expense_ratio": "0.25", "combined_ratio": "0.9"})

    def test_above_one(self):  # upstream eval: 10/10 + 3/10 = 1.3
        self.assertEqual(combined_ratio("9200000", "800000", "2000000", "1000000", "10000000")["combined_ratio"], "1.3")

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            combined_ratio("1", "1", "1", "1", "0")
        with self.assertRaises(InputError):
            combined_ratio("-1", "1", "1", "1", "10")


class LifeCashflowProjectionTest(unittest.TestCase):
    def test_by_hand(self):
        # rate 0.25 -> v = 0.8 at end of period 1, 0.64 at end of period 2.
        # Period 1: in force 1; premium 100, expense 10 (v=1); deaths 0.1 -> outgo 100 (PV 80);
        #   lapses (1 - 0.1) * 0.5 = 0.45 -> surrender 0.45 * 50 = 22.5 (PV 18); in force after 0.45.
        # Period 2: premium 45, expense 4.5 (v=0.8 -> 36, 3.6); deaths 0.09 -> outgo 90 (PV 57.6);
        #   no lapses; in force after 0.36; maturity 0.36 * 500 = 180 (PV 115.2).
        # PV premiums 136; outgo 13.6 + 137.6 + 18 + 115.2 = 284.4; NPV 284.4 - 136 = 148.4.
        result = life_cashflow_projection(["0.1", "0.2"], "0.25", "100", "1000", lapse=["0.5", "0"],
                                          maturity_benefit="500", expense_per_policy="10",
                                          surrender_value=["50", "0"])
        self.assertEqual(result["periods"][0], {
            "period": 1, "in_force_start": "1", "premium": "100", "expense": "10", "deaths": "0.1",
            "death_outgo": "100", "lapses": "0.45", "surrender_outgo": "22.5"})
        self.assertEqual(result["periods"][1]["in_force_start"], "0.45")
        self.assertEqual(result["periods"][1]["maturity_outgo"], "180")
        self.assertEqual(result["present_values"], {"premiums": "136", "expenses": "13.6", "death_benefits": "137.6",
                                                    "surrenders": "18", "maturity": "115.2"})
        self.assertEqual(result["net_present_value"], "148.4")
        self.assertEqual(result["terminal_in_force"], "0.36")

    def test_defaults_without_lapse(self):
        # One period, qx 0.5, rate 0: premium 10, death outgo 0.5 * 100 = 50 -> NPV 40.
        result = life_cashflow_projection(["0.5"], "0", "10", "100")
        self.assertEqual(result["net_present_value"], "40")
        self.assertEqual(result["periods"][0]["maturity_outgo"], "0")

    def test_invalid_inputs(self):
        with self.assertRaises(InputError):
            life_cashflow_projection(["0.1", "0.2"], "0.1", "1", "1", lapse=["0.1"])  # wrong length
        with self.assertRaises(InputError):
            life_cashflow_projection(["0.1"], "0.1", "1", "1", lapse=["2"])  # lapse not a probability
        with self.assertRaises(InputError):
            life_cashflow_projection(["0.1"], "0.1", "-1", "1")  # negative premium
        with self.assertRaises(InputError):
            life_cashflow_projection(["0.1"], "0.1", "1", "1", surrender_value=["-1"])


class PoissonGlmTest(unittest.TestCase):
    def test_saturated_one_factor(self):
        # upstream eval: A 50/1000 = 0.05, B 100/1000 = 0.1 -> relativity 2; saturated, deviance 0.
        rows = [{"levels": {"region": "A"}, "exposure": "1000", "claims": 50},
                {"levels": {"region": "B"}, "exposure": "1000", "claims": 100}]
        result = poisson_glm(rows, ["region"], {"region": "A"})
        self.assertEqual(result["base_frequency"], "0.05")
        self.assertEqual(result["relativities"], {"region=B": "2"})
        self.assertEqual(result["deviance"], "0")
        self.assertEqual(result["degrees_of_freedom"], 0)
        self.assertEqual(result["base_levels"], {"region": "A"})

    def test_multiplicative_two_factors_with_danish_levels(self):
        # Exposure 100 per cell; claims follow 0.1 * (3 if region=vest) * (2 if age=ung) exactly,
        # so the main-effects model fits perfectly: base 0.1, relativities 3 and 2, deviance 0, df = 4 - 3 = 1.
        rows = [{"levels": {"region": "øst", "alder": "ældre"}, "exposure": "100", "claims": 10},
                {"levels": {"region": "øst", "alder": "ung"}, "exposure": "100", "claims": 20},
                {"levels": {"region": "vest", "alder": "ældre"}, "exposure": "100", "claims": 30},
                {"levels": {"region": "vest", "alder": "ung"}, "exposure": "100", "claims": 60}]
        result = poisson_glm(rows, ["region", "alder"], {"region": "øst", "alder": "ældre"})
        self.assertEqual(result["base_frequency"], "0.1")
        self.assertEqual(result["relativities"], {"region=vest": "3", "alder=ung": "2"})
        self.assertEqual(result["deviance"], "0")
        self.assertEqual(result["degrees_of_freedom"], 1)

    def test_default_base_is_alphabetical(self):
        rows = [{"levels": {"r": "b"}, "exposure": "10", "claims": 4},
                {"levels": {"r": "a"}, "exposure": "10", "claims": 2}]
        result = poisson_glm(rows, ["r"])
        self.assertEqual(result["base_levels"], {"r": "a"})
        self.assertEqual(result["relativities"], {"r=b": "2"})

    def test_invalid_inputs(self):
        two = [{"levels": {"r": "a"}, "exposure": "10", "claims": 1},
               {"levels": {"r": "b"}, "exposure": "10", "claims": 2}]
        cases = [
            ([{"levels": {"r": "a"}, "exposure": "10", "claims": 1}], ["r"], None),  # single level
            ([two[0], {"levels": {"r": "b"}, "exposure": "10", "claims": 0}], ["r"], None),  # level without claims
            (two, ["r"], {"r": "c"}),  # unknown base level
            (two, ["x"], None),  # factor missing from levels
            (two, ["r"], {"x": "a"}),  # base level for an unlisted factor
            ([{"levels": {"r": "İstanbul"}, "exposure": "10", "claims": 1}, two[1]], ["r"], None),  # Turkish letter
            ([{"levels": {"r": "a"}, "exposure": "0", "claims": 1}, two[1]], ["r"], None),  # zero exposure
        ]
        for rows, factors, bases in cases:
            with self.subTest(rows=rows, factors=factors, bases=bases), self.assertRaises(InputError):
                poisson_glm(rows, factors, bases)


class GammaSeverityGlmTest(unittest.TestCase):
    def test_saturated_one_factor(self):
        # upstream eval: 800000/40 = 20000 and 1000000/25 = 40000 -> base 20000, relativity 2.
        rows = [{"levels": {"segment": "privat"}, "claims": 40, "total_loss": "800000"},
                {"levels": {"segment": "erhverv"}, "claims": 25, "total_loss": "1000000"}]
        result = gamma_severity_glm(rows, ["segment"], {"segment": "privat"})
        self.assertEqual(result["base_severity"], "20000")
        self.assertEqual(result["relativities"], {"segment=erhverv": "2"})
        self.assertEqual(result["deviance"], "0")
        self.assertEqual(result["degrees_of_freedom"], 0)

    def test_multiplicative_two_factors(self):
        # Averages 1000 * (2 if a=y) * (1.5 if b=v) exactly; claim counts vary but do not matter for a perfect fit.
        rows = [{"levels": {"a": "x", "b": "u"}, "claims": 10, "total_loss": "10000"},
                {"levels": {"a": "x", "b": "v"}, "claims": 4, "total_loss": "6000"},
                {"levels": {"a": "y", "b": "u"}, "claims": 5, "total_loss": "10000"},
                {"levels": {"a": "y", "b": "v"}, "claims": 2, "total_loss": "6000"}]
        result = gamma_severity_glm(rows, ["a", "b"])
        self.assertEqual(result["base_severity"], "1000")
        self.assertEqual(result["relativities"], {"a=y": "2", "b=v": "1.5"})
        self.assertEqual(result["deviance"], "0")
        self.assertEqual(result["degrees_of_freedom"], 1)

    def test_invalid_inputs(self):
        ok = {"levels": {"s": "b"}, "claims": 1, "total_loss": "10"}
        with self.assertRaises(InputError):
            gamma_severity_glm([{"levels": {"s": "a"}, "claims": 1, "total_loss": "0"}, ok], ["s"])
        with self.assertRaises(InputError):
            gamma_severity_glm([{"levels": {"s": "a"}, "claims": 0, "total_loss": "5"}, ok], ["s"])
        with self.assertRaises(InputError):
            gamma_severity_glm([{"levels": {"s": "a"}, "claims": 1, "exposure": "5"}, ok], ["s"])
        with self.assertRaises(InputError):
            gamma_severity_glm([ok], ["s"])  # single level


class RegistryTest(unittest.TestCase):
    NAMES = {"present_value", "annuity", "life_insurance_pv", "chain_ladder", "bornhuetter_ferguson",
             "portfolio_metrics", "life_annuity_pv", "xl_layer_recovery", "credibility_estimate", "earned_exposure",
             "combined_ratio", "life_cashflow_projection", "poisson_glm", "gamma_severity_glm"}

    def test_all_fourteen_tools_registered(self):
        self.assertEqual(set(TOOLS), self.NAMES)
        for name, tool in TOOLS.items():
            self.assertIsInstance(tool, Tool)
            self.assertEqual(tool.name, name)
            self.assertTrue(tool.description)

    def test_schema_matches_function_signature(self):  # ported from upstream ToolSchemaContractTest
        for name, tool in TOOLS.items():
            with self.subTest(tool=name):
                schema = tool.parameters
                params = inspect.signature(tool.function).parameters
                self.assertEqual(schema["type"], "object")
                self.assertIs(schema["additionalProperties"], False)
                self.assertEqual(set(schema["properties"]), set(params))
                self.assertEqual(set(schema["required"]),
                                 {p for p, v in params.items() if v.default is inspect.Parameter.empty})

    def test_api_schema(self):
        schema = TOOLS["chain_ladder"].api_schema()
        self.assertEqual(schema["type"], "function")
        self.assertEqual(schema["function"]["name"], "chain_ladder")
        self.assertEqual(schema["function"]["parameters"], TOOLS["chain_ladder"].parameters)

    def test_module_has_no_turkish_characters(self):
        # Only the Danish letters (factor-name regex) and the proper name Bühlmann may be non-ASCII.
        text = MODULE.read_text(encoding="utf-8").replace("Bühlmann", "")
        self.assertEqual({c for c in text if not c.isascii()} - set("æøåÆØÅ"), set())


class InvokeToolTest(unittest.TestCase):
    def test_runs_tool(self):
        result = invoke_tool("present_value", {"cashflows": [{"period": 1, "amount": "110"}], "rate": "0.10"})
        self.assertEqual(result["present_value"], "100")

    def test_every_tool_is_invocable(self):
        calls = {
            "present_value": {"cashflows": [{"period": 0, "amount": "1"}], "rate": "0"},
            "annuity": {"payment": "1", "rate": "0", "periods": 1},
            "life_insurance_pv": {"qx": ["0.5"], "benefit": "2", "rate": "0"},
            "chain_ladder": {"triangle": [["1", "2"], ["3"]], "basis": "paid"},
            "bornhuetter_ferguson": {"triangle": [["1", "2"], ["3"]], "basis": "paid",
                                     "earned_premiums": ["1", "1"], "expected_loss_ratios": ["1", "1"]},
            "portfolio_metrics": {"exposure": "1", "claim_count": 1, "total_loss": "1", "earned_premium": "1"},
            "life_annuity_pv": {"qx": ["0"], "payment": "1", "rate": "0"},
            "xl_layer_recovery": {"losses": ["5"], "retention": "1", "limit": "2"},
            "credibility_estimate": {"observed_mean": "1", "exposure_units": "1", "prior_mean": "1", "k": "1"},
            "earned_exposure": {"policies": [{"start": "2025-01-01", "end": "2026-01-01"}],
                                "period_start": "2025-01-01", "period_end": "2026-01-01", "days_per_year": 365},
            "combined_ratio": {"incurred_losses": "1", "loss_adjustment_expenses": "0", "acquisition_costs": "0",
                               "other_expenses": "0", "earned_premium": "1"},
            "life_cashflow_projection": {"qx": ["0"], "rate": "0", "premium": "1", "death_benefit": "1"},
            "poisson_glm": {"rows": [{"levels": {"f": "a"}, "exposure": "1", "claims": 1},
                                     {"levels": {"f": "b"}, "exposure": "1", "claims": 2}], "factors": ["f"]},
            "gamma_severity_glm": {"rows": [{"levels": {"f": "a"}, "claims": 1, "total_loss": "1"},
                                            {"levels": {"f": "b"}, "claims": 1, "total_loss": "2"}], "factors": ["f"]},
        }
        self.assertEqual(set(calls), set(TOOLS))
        for name, arguments in calls.items():
            with self.subTest(tool=name):
                self.assertIsInstance(invoke_tool(name, arguments), dict)

    def test_rejects_unknown_tool(self):  # upstream: tools/call "exec" is an error
        with self.assertRaisesRegex(InputError, "Unknown tool: exec"):
            invoke_tool("exec", {"code": "x"})

    def test_rejects_unknown_parameter(self):
        with self.assertRaisesRegex(InputError, "missing or unknown tool parameter"):
            invoke_tool("present_value", {"cashflows": [{"period": 1, "amount": "1"}], "rate": "0.1", "adeet": 1})

    def test_rejects_missing_parameter(self):
        with self.assertRaisesRegex(InputError, "missing or unknown tool parameter"):
            invoke_tool("present_value", {"rate": "0.1"})

    def test_rejects_non_object_arguments_and_non_string_name(self):
        with self.assertRaises(InputError):
            invoke_tool("present_value", [1, 2])
        with self.assertRaises(InputError):
            invoke_tool(None, {})

    def test_tool_errors_surface_as_input_error(self):  # upstream: NaN rate is an error, not a crash
        with self.assertRaises(InputError):
            invoke_tool("present_value", {"cashflows": [], "rate": "NaN"})


if __name__ == "__main__":
    unittest.main()
