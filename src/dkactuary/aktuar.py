# Derived from turkactuary-mcp (https://github.com/afsharid/turkactuary-mcp), src/actuaryllm/tools.py,
# licensed under the Apache License 2.0. Translated from Turkish to English and modified for dkactuary-mcp:
# the model-facing tool split and tool-call helpers were removed and all 14 tools share one registry.
"""Deterministic actuarial tools. Outputs preserve decimal precision.

Assumptions are explicit; these educational estimators are not a certified
valuation engine. The triangle tools accept nonnegative, nondecreasing,
square cumulative triangles, not incremental or recovery-heavy data.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from decimal import Decimal, DecimalException, Underflow, localcontext
from functools import wraps
from typing import Any, Callable

from dkactuary.errors import InputError

_DECIMAL = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


def number(value: Any, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise InputError(f"{name}: expected a number or a decimal string; bool is not accepted.")
    text = str(value).strip()
    if len(text) > 100 or not _DECIMAL.fullmatch(text):
        raise InputError(f"{name}: expected a finite decimal number with a dot as decimal separator (e.g. 0.10).")
    try:
        result = Decimal(text)
    except DecimalException as exc:
        raise InputError(f"{name}: invalid decimal number.") from exc
    if not result.is_finite() or abs(result.as_tuple().exponent) > 100 or len(result.as_tuple().digits) > 60:
        raise InputError(f"{name}: number is outside the supported precision range.")
    return result


def integer(value: Any, name: str, minimum: int = 0, maximum: int = 10_000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise InputError(f"{name}: expected an integer between {minimum} and {maximum}.")
    return value


def _rate(value: Any) -> Decimal:
    rate = number(value, "rate")
    if rate <= -1:
        raise InputError("The per-period discount rate must be greater than -1.")
    return rate


def _string(value: Decimal) -> str:
    if not value.is_finite():
        raise InputError("The calculation result is not finite.")
    if value == 0:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _math(function: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    @wraps(function)
    def wrapped(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            with localcontext() as context:
                context.prec = 36
                context.Emax = 9999
                context.Emin = -9999
                context.traps[Underflow] = True
                return function(*args, **kwargs)
        except DecimalException as exc:
            raise InputError("The inputs are outside the supported calculation range.") from exc
    return wrapped


@_math
def present_value(cashflows: list[dict[str, Any]], rate: Any) -> dict[str, Any]:
    """Net present value; periods are integers and rate is per period."""
    r = _rate(rate)
    if not isinstance(cashflows, list) or not 1 <= len(cashflows) <= 10_000:
        raise InputError("cashflows: expected a non-empty list with at most 10000 items.")
    total = Decimal(0)
    for flow in cashflows:
        if not isinstance(flow, dict) or set(flow) != {"period", "amount"}:
            raise InputError("Each cash flow must contain exactly period and amount.")
        period = integer(flow["period"], "period")
        total += number(flow["amount"], "amount") / ((1 + r) ** period)
    return {"present_value": _string(total), "period_rate": _string(r)}


@_math
def annuity(payment: Any, rate: Any, periods: int, timing: str = "immediate") -> dict[str, Any]:
    """Immediate: payments at 1..n; due: payments at 0..n-1."""
    n = integer(periods, "periods", 1)
    if timing not in {"immediate", "due"}:
        raise InputError("timing must be either immediate or due.")
    amount = number(payment, "payment")
    r = _rate(rate)
    start = 1 if timing == "immediate" else 0
    # One discounting rule also avoids cancellation for near-zero nonzero rates.
    value = present_value(
        [{"period": period, "amount": amount} for period in range(start, start + n)], r,
    )
    return {**value, "periods": n, "timing": timing}


@_math
def life_insurance_pv(qx: list[Any], benefit: Any, rate: Any) -> dict[str, Any]:
    """Term assurance benefit paid at the end of the death period.

    qx is supplied by the caller; no mortality table or demographic calibration
    is inferred. Terminal survival is not paid as an endowment.
    """
    if not isinstance(qx, list) or not 1 <= len(qx) <= 200:
        raise InputError("qx: expected a list of 1-200 per-period probabilities.")
    amount = number(benefit, "benefit")
    if amount < 0:
        raise InputError("benefit cannot be negative.")
    r = _rate(rate)
    survival = Decimal(1)
    value = Decimal(0)
    for period, item in enumerate(qx, 1):
        probability = number(item, f"qx[{period - 1}]")
        if not 0 <= probability <= 1:
            raise InputError("qx values must be between 0 and 1 (probabilities, not percent).")
        value += survival * probability * amount / ((1 + r) ** period)
        survival *= 1 - probability
    return {
        "present_value": _string(value),
        "terminal_survival_probability": _string(survival),
        "benefit_timing": "death_period_end",
    }


def _triangle(value: Any) -> list[list[Decimal]]:
    if not isinstance(value, list) or not 2 <= len(value) <= 100:
        raise InputError("triangle: expected a cumulative triangle with 2-100 rows.")
    n = len(value)
    triangle: list[list[Decimal]] = []
    for index, raw in enumerate(value):
        if not isinstance(raw, list) or len(raw) not in {n - index, n}:
            raise InputError("The triangle must be square (padded with null) or have shortened rows.")
        expected = n - index
        if len(raw) == n and any(item is not None for item in raw[expected:]):
            raise InputError("Unobserved cells of the triangle may only be null.")
        observed = [number(item, f"triangle[{index}]") for item in raw[:expected]]
        if any(item < 0 for item in observed):
            raise InputError("The triangle tools do not support negative cumulative losses.")
        if any(right < left for left, right in zip(observed, observed[1:])):
            raise InputError("A cumulative triangle cannot decrease; recovery/correction data must be reviewed separately.")
        triangle.append(observed)
    return triangle


def _development(triangle: list[list[Decimal]], tail_factor: Any) -> tuple[list[Decimal], list[Decimal]]:
    n = len(triangle)
    tail = number(tail_factor, "tail_factor")
    if tail < 1:
        raise InputError("tail_factor must be at least 1; 1 assumes no development after the last age.")
    factors = []
    for age in range(n - 1):
        rows = triangle[: n - age - 1]
        denominator = sum((row[age] for row in rows), Decimal(0))
        if denominator == 0:
            raise InputError(f"Development age {age}: the factor denominator is zero; no automatic estimate was made.")
        factors.append(sum((row[age + 1] for row in rows), Decimal(0)) / denominator)
    cdf = [tail for _ in range(n)]
    for age in range(n - 2, -1, -1):
        cdf[age] = factors[age] * cdf[age + 1]
    return factors, cdf


def _basis(value: str) -> str:
    if value not in {"paid", "incurred"}:
        raise InputError("basis must be given explicitly as paid or incurred.")
    return "total_unpaid" if value == "paid" else "development_above_reported"


@_math
def chain_ladder(triangle: Any, basis: str, tail_factor: Any = "1") -> dict[str, Any]:
    """Volume-weighted deterministic cumulative Chain Ladder."""
    interpretation = _basis(basis)
    rows = _triangle(triangle)
    factors, cdf = _development(rows, tail_factor)
    ultimates = [row[-1] * cdf[len(row) - 1] for row in rows]
    reserves = [ultimate - row[-1] for ultimate, row in zip(ultimates, rows)]
    return {
        "method": "chain_ladder",
        "basis": basis,
        "reserve_interpretation": interpretation,
        "development_factors": [_string(item) for item in factors],
        "age_to_ultimate": [_string(item) for item in cdf],
        "ultimate_by_origin": [_string(item) for item in ultimates],
        "reserve_by_origin": [_string(item) for item in reserves],
        "total_ultimate": _string(sum(ultimates, Decimal(0))),
        "total_reserve": _string(sum(reserves, Decimal(0))),
        "tail_factor": _string(number(tail_factor, "tail_factor")),
    }


@_math
def bornhuetter_ferguson(
    triangle: Any,
    basis: str,
    earned_premiums: list[Any],
    expected_loss_ratios: list[Any],
    tail_factor: Any = "1",
) -> dict[str, Any]:
    """BF with explicitly supplied earned premiums and a-priori loss ratios."""
    interpretation = _basis(basis)
    rows = _triangle(triangle)
    factors, cdf = _development(rows, tail_factor)
    n = len(rows)
    if not isinstance(earned_premiums, list) or not isinstance(expected_loss_ratios, list):
        raise InputError("earned_premiums and expected_loss_ratios must be lists.")
    if len(earned_premiums) != n or len(expected_loss_ratios) != n:
        raise InputError("An earned premium and an expected loss ratio are required for every origin row.")
    premiums = [number(value, "earned_premiums") for value in earned_premiums]
    ratios = [number(value, "expected_loss_ratios") for value in expected_loss_ratios]
    if any(value < 0 for value in premiums + ratios):
        raise InputError("Earned premiums and expected loss ratios cannot be negative.")
    expected = [premium * ratio for premium, ratio in zip(premiums, ratios)]
    development = [cdf[len(row) - 1] for row in rows]
    unemerged = [factor - 1 for factor in development]
    fractions = [numerator / factor for numerator, factor in zip(unemerged, development)]
    # Multiply before division: avoid cancellation and rounding an intermediate fraction.
    reserves = [ultimate * numerator / factor for ultimate, numerator, factor in zip(expected, unemerged, development)]
    ultimates = [row[-1] + reserve for row, reserve in zip(rows, reserves)]
    return {
        "method": "bornhuetter_ferguson",
        "basis": basis,
        "reserve_interpretation": interpretation,
        "development_factors": [_string(item) for item in factors],
        "age_to_ultimate": [_string(item) for item in cdf],
        "expected_ultimate_by_origin": [_string(item) for item in expected],
        "unemerged_fraction_by_origin": [_string(item) for item in fractions],
        "ultimate_by_origin": [_string(item) for item in ultimates],
        "reserve_by_origin": [_string(item) for item in reserves],
        "total_ultimate": _string(sum(ultimates, Decimal(0))),
        "total_reserve": _string(sum(reserves, Decimal(0))),
        "tail_factor": _string(number(tail_factor, "tail_factor")),
    }


@_math
def portfolio_metrics(exposure: Any, claim_count: int, total_loss: Any, earned_premium: Any) -> dict[str, Any]:
    """Closed-cohort loss metrics. Exposure units must be consistent."""
    e = number(exposure, "exposure")
    count = integer(claim_count, "claim_count", maximum=1_000_000_000)
    loss = number(total_loss, "total_loss")
    premium = number(earned_premium, "earned_premium")
    if e <= 0 or premium <= 0 or loss < 0:
        raise InputError("exposure and earned_premium must be positive; total_loss must be non-negative.")
    if count == 0 and loss != 0:
        raise InputError("In a closed cohort, a positive loss amount contradicts a claim count of zero.")
    return {
        "frequency": _string(Decimal(count) / e),
        "average_severity": _string(loss / count) if count else None,
        "pure_premium": _string(loss / e),
        "loss_ratio": _string(loss / premium),
    }


@_math
def life_annuity_pv(qx: list[Any], payment: Any, rate: Any, timing: str = "immediate") -> dict[str, Any]:
    """Temporary life annuity on caller-supplied qx: a payment is made only while the annuitant is alive.

    immediate: payment at the end of period t if alive at t (t=1..n); due: at the start of period t if alive
    at t-1 (t=1..n, first payment certain). No mortality table, expenses or guarantee period are inferred.
    """
    if not isinstance(qx, list) or not 1 <= len(qx) <= 200:
        raise InputError("qx: expected a list of 1-200 per-period probabilities.")
    if timing not in {"immediate", "due"}:
        raise InputError("timing must be either immediate or due.")
    amount = number(payment, "payment")
    r = _rate(rate)
    survival, value, expected_payments = Decimal(1), Decimal(0), Decimal(0)
    for period, item in enumerate(qx, 1):
        probability = number(item, f"qx[{period - 1}]")
        if not 0 <= probability <= 1:
            raise InputError("qx values must be between 0 and 1 (probabilities, not percent).")
        if timing == "due":
            value += survival * amount / ((1 + r) ** (period - 1))
            expected_payments += survival
        survival *= 1 - probability
        if timing == "immediate":
            value += survival * amount / ((1 + r) ** period)
            expected_payments += survival
    return {"present_value": _string(value), "expected_payment_count": _string(expected_payments),
            "terminal_survival_probability": _string(survival), "timing": timing}


@_math
def xl_layer_recovery(losses: list[Any], retention: Any, limit: Any, reinstatements: int | None = None) -> dict[str, Any]:
    """Per-occurrence excess-of-loss layer: recovery = min(max(loss - retention, 0), limit) per loss.

    With ``reinstatements`` the annual aggregate cover is limit * (1 + reinstatements); reinstatement premium,
    event definitions and hours clauses are not modelled. Losses must be ground-up per event, gross of this layer.
    """
    if not isinstance(losses, list) or not 1 <= len(losses) <= 10_000:
        raise InputError("losses: expected a list of 1-10000 per-event loss amounts.")
    lower, width = number(retention, "retention"), number(limit, "limit")
    if lower < 0 or width <= 0:
        raise InputError("retention cannot be negative; limit must be positive.")
    aggregate = None if reinstatements is None else width * (1 + integer(reinstatements, "reinstatements", 0, 100))
    per_loss, remaining = [], aggregate
    for index, item in enumerate(losses):
        loss = number(item, f"losses[{index}]")
        if loss < 0:
            raise InputError("Event loss amounts cannot be negative.")
        recovery = min(max(loss - lower, Decimal(0)), width)
        if remaining is not None:
            recovery = min(recovery, remaining)
            remaining -= recovery
        per_loss.append(recovery)
    gross = sum((number(x, "losses") for x in losses), Decimal(0))
    ceded = sum(per_loss, Decimal(0))
    return {"recovery_by_loss": [_string(x) for x in per_loss], "total_recovery": _string(ceded),
            "gross_losses": _string(gross), "net_retained": _string(gross - ceded),
            "aggregate_cover": _string(aggregate) if aggregate is not None else None,
            "aggregate_remaining": _string(remaining) if remaining is not None else None}


@_math
def credibility_estimate(observed_mean: Any, exposure_units: Any, prior_mean: Any, k: Any) -> dict[str, Any]:
    """Bühlmann-style credibility: Z = n / (n + k); estimate = Z * observed + (1 - Z) * prior.

    k (expected process variance / variance of hypothetical means) is supplied by the caller; it is not
    estimated here. Units of n and k must match (e.g. policy-years).
    """
    n, kk = number(exposure_units, "exposure_units"), number(k, "k")
    if n < 0 or kk <= 0:
        raise InputError("exposure_units cannot be negative; k must be positive.")
    observed, prior = number(observed_mean, "observed_mean"), number(prior_mean, "prior_mean")
    z = n / (n + kk)
    return {"credibility_factor": _string(z), "estimate": _string(z * observed + (1 - z) * prior),
            "observed_mean": _string(observed), "prior_mean": _string(prior)}


@_math
def earned_exposure(policies: list[dict[str, Any]], period_start: str, period_end: str, days_per_year: int) -> dict[str, Any]:
    """Exposure earned inside [period_start, period_end) from policy [start, end) ISO dates, in years of days_per_year.

    Each policy contributes the days it overlaps the period; cancellations are expressed by an earlier end date.
    """
    from datetime import date

    def day(value: Any, name: str) -> date:
        if not isinstance(value, str):
            raise InputError(f"{name}: expected a date in YYYY-MM-DD format.")
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise InputError(f"{name}: invalid date.") from exc

    begin, finish = day(period_start, "period_start"), day(period_end, "period_end")
    if finish <= begin:
        raise InputError("period_end must be after period_start.")
    base = integer(days_per_year, "days_per_year", 360, 366)
    if not isinstance(policies, list) or not 1 <= len(policies) <= 100_000:
        raise InputError("policies: expected a list of 1-100000 policies.")
    total, per_policy = 0, []
    for index, item in enumerate(policies):
        if not isinstance(item, dict) or set(item) != {"start", "end"}:
            raise InputError("Each policy must contain exactly start and end.")
        start, end = day(item["start"], f"policies[{index}].start"), day(item["end"], f"policies[{index}].end")
        if end <= start:
            raise InputError(f"policies[{index}]: end must be after start.")
        days = max((min(end, finish) - max(start, begin)).days, 0)
        per_policy.append(days)
        total += days
    return {"earned_exposure_years": _string(Decimal(total) / base), "earned_days": total,
            "days_by_policy": per_policy, "days_per_year": base}


@_math
def combined_ratio(incurred_losses: Any, loss_adjustment_expenses: Any, acquisition_costs: Any,
                   other_expenses: Any, earned_premium: Any) -> dict[str, Any]:
    """Loss, expense and combined ratios on one consistent earned basis; components must share scope and period."""
    premium = number(earned_premium, "earned_premium")
    if premium <= 0:
        raise InputError("earned_premium must be positive.")
    parts = {name: number(value, name) for name, value in (
        ("incurred_losses", incurred_losses), ("loss_adjustment_expenses", loss_adjustment_expenses),
        ("acquisition_costs", acquisition_costs), ("other_expenses", other_expenses))}
    if any(value < 0 for value in parts.values()):
        raise InputError("Loss and expense items cannot be negative.")
    loss_ratio = (parts["incurred_losses"] + parts["loss_adjustment_expenses"]) / premium
    expense_ratio = (parts["acquisition_costs"] + parts["other_expenses"]) / premium
    return {"loss_ratio_incl_lae": _string(loss_ratio), "expense_ratio": _string(expense_ratio),
            "combined_ratio": _string(loss_ratio + expense_ratio)}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    function: Callable[..., dict[str, Any]]
    parameters: dict[str, Any]

    def api_schema(self) -> dict[str, Any]:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters,
        }}


@_math
def life_cashflow_projection(qx: list[Any], rate: Any, premium: Any, death_benefit: Any, lapse: list[Any] | None = None,
                             maturity_benefit: Any = "0", expense_per_policy: Any = "0",
                             surrender_value: list[Any] | None = None) -> dict[str, Any]:
    """Per-period expected cash-flow projection for a single policy (death and lapse decrements) with present values.

    Timing: premium and per-policy expense at the start of the period, for policies in force; death benefit at the
    end of the period; lapses at the end of the period after deaths, paid at that period's `surrender_value` if
    given; maturity benefit at the end of the last period to the policies still in force. qx and lapse are supplied
    by the caller (no table is inferred). net_present_value = PV(outgo) - PV(premiums): if positive, the contract
    shows a premium deficiency at inception (a reserve is needed). Tax, commission structure and the split of
    investment return are not modelled.
    """
    if not isinstance(qx, list) or not 1 <= len(qx) <= 200:
        raise InputError("qx: expected a list of 1-200 per-period probabilities.")
    n = len(qx)
    def series(values: list[Any] | None, name: str) -> list[Decimal]:
        if values is None:
            return [Decimal(0)] * n
        if not isinstance(values, list) or len(values) != n:
            raise InputError(f"{name}: expected a list of the same length as qx.")
        return [number(v, f"{name}[{i}]") for i, v in enumerate(values)]
    q, w, sv = series(qx, "qx"), series(lapse, "lapse"), series(surrender_value, "surrender_value")
    if any(not 0 <= v <= 1 for v in q + w):
        raise InputError("qx and lapse values must be probabilities between 0 and 1 (not percent).")
    if any(v < 0 for v in sv):
        raise InputError("surrender_value cannot be negative.")
    r = _rate(rate)
    amounts = {k: number(v, k) for k, v in (("premium", premium), ("death_benefit", death_benefit),
                                            ("maturity_benefit", maturity_benefit), ("expense_per_policy", expense_per_policy))}
    if any(v < 0 for v in amounts.values()):
        raise InputError("premium, death_benefit, maturity_benefit and expense_per_policy cannot be negative.")
    in_force = Decimal(1)
    pv = {"premiums": Decimal(0), "expenses": Decimal(0), "death_benefits": Decimal(0), "surrenders": Decimal(0),
          "maturity": Decimal(0)}
    table = []
    for t in range(n):
        v_start, v_end = (1 + r) ** -t, (1 + r) ** -(t + 1)
        deaths = in_force * q[t]
        lapses = (in_force - deaths) * w[t]
        row = {"period": t + 1, "in_force_start": in_force, "premium": in_force * amounts["premium"],
               "expense": in_force * amounts["expense_per_policy"], "deaths": deaths,
               "death_outgo": deaths * amounts["death_benefit"], "lapses": lapses, "surrender_outgo": lapses * sv[t]}
        pv["premiums"] += row["premium"] * v_start
        pv["expenses"] += row["expense"] * v_start
        pv["death_benefits"] += row["death_outgo"] * v_end
        pv["surrenders"] += row["surrender_outgo"] * v_end
        in_force = in_force - deaths - lapses
        if t == n - 1:
            row["maturity_outgo"] = in_force * amounts["maturity_benefit"]
            pv["maturity"] += row["maturity_outgo"] * v_end
        table.append({k: (_string(v) if isinstance(v, Decimal) else v) for k, v in row.items()})
    outgo = pv["expenses"] + pv["death_benefits"] + pv["surrenders"] + pv["maturity"]
    return {
        "periods": table,
        "present_values": {k: _string(v) for k, v in pv.items()},
        "net_present_value": _string(outgo - pv["premiums"]),
        "terminal_in_force": _string(in_force),
        "timing": "premium/expense period start; death, lapse, maturity period end",
    }


_GLM_MAX_ROWS, _GLM_MAX_PARAMS, _GLM_MAX_ITER = 2_000, 30, 50
_FACTOR_NAME = re.compile(r"^[A-Za-z0-9_æøåÆØÅ.-]{1,40}$")


def _sig(value: Decimal, digits: int = 12) -> str:
    """Round to significant digits; very small positive values do not collapse to 0."""
    if value == 0:
        return "0"
    return _string(value.quantize(Decimal(1).scaleb(value.adjusted() - digits + 1)))


def _solve(a: list[list[Decimal]], b: list[Decimal]) -> list[Decimal]:
    """Gaussian elimination with partial pivoting. A singular matrix means the design matrix is not of full rank."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < Decimal("1e-30"):
            raise InputError("GLM: the design matrix is singular (a level is the same in every row, or factors are aliased).")
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            if f:
                m[r] = [x - f * y for x, y in zip(m[r], m[col])]
    x = [Decimal(0)] * n
    for i in reversed(range(n)):
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return x


@_math
def poisson_glm(rows: list[dict[str, Any]], factors: list[str], base_levels: dict[str, str] | None = None) -> dict[str, Any]:
    """Log-link Poisson frequency GLM with a log(exposure) offset; categorical factors, fitted by IRLS.

    Each row: {"levels": {factor: level}, "exposure": > 0, "claims": integer >= 0}. If no base level is given,
    the alphabetically first level is the base. Output: coefficients, relativities (exp(beta); base = 1), base
    frequency, deviance and degrees of freedom. A level with no claims cannot be estimated (beta -> -infinity);
    it must be merged with another level. Educational estimator: no standard errors, interactions or
    overdispersion correction.
    """
    if not isinstance(rows, list) or not 1 <= len(rows) <= _GLM_MAX_ROWS:
        raise InputError(f"rows: expected a list of 1-{_GLM_MAX_ROWS} rows.")
    if not isinstance(factors, list) or not 1 <= len(factors) <= 5 \
            or any(not isinstance(f, str) or not _FACTOR_NAME.fullmatch(f) for f in factors) or len(set(factors)) != len(factors):
        raise InputError("factors: expected 1-5 distinct factor names.")
    base_levels = {} if base_levels is None else base_levels
    if not isinstance(base_levels, dict) or set(base_levels) - set(factors):
        raise InputError("base_levels may only contain factors listed in factors.")
    data = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"levels", "exposure", "claims"} or not isinstance(row["levels"], dict):
            raise InputError(f"rows[{i}]: expected exactly the fields levels, exposure, claims.")
        if missing := [f for f in factors if f not in row["levels"]]:
            raise InputError(f"rows[{i}]: factor missing from levels: {', '.join(missing)} (extra factors are ignored).")
        levels = {}
        for f in factors:
            v = row["levels"][f]
            if not isinstance(v, str) or not _FACTOR_NAME.fullmatch(v):
                raise InputError(f"rows[{i}].levels.{f}: expected a level name of 1-40 characters.")
            levels[f] = v
        e = number(row["exposure"], f"rows[{i}].exposure")
        if e <= 0:
            raise InputError(f"rows[{i}].exposure must be positive.")
        data.append((levels, e, Decimal(integer(row["claims"], f"rows[{i}].claims", maximum=1_000_000_000))))
    columns, bases = ["(intercept)"], {}
    for f in factors:
        seen = sorted({lv[f] for lv, _, _ in data})
        if len(seen) < 2:
            raise InputError(f"{f}: at least two levels are required.")
        base = base_levels.get(f, seen[0])
        if base not in seen:
            raise InputError(f"{f}: base level '{base}' does not occur in the data.")
        bases[f] = base
        for level in seen:
            claims = sum(y for lv, _, y in data if lv[f] == level)
            if claims == 0:
                raise InputError(f"{f}={level}: no claims; the coefficient cannot be estimated, merge the level with a neighbouring one.")
            if level != base:
                columns.append(f"{f}={level}")
    p = len(columns)
    if p > _GLM_MAX_PARAMS or p >= len(data) + 1:
        raise InputError(f"GLM: the number of parameters ({p}) must not exceed the number of rows and must be at most {_GLM_MAX_PARAMS}.")
    x = [[Decimal(1)] + [Decimal(int(lv[c.split("=", 1)[0]] == c.split("=", 1)[1])) for c in columns[1:]] for lv, _, _ in data]
    offset = [e.ln() for _, e, _ in data]
    y = [claims for _, _, claims in data]
    beta = [(sum(y) / sum(e for _, e, _ in data)).ln()] + [Decimal(0)] * (p - 1)
    converged, iterations = False, 0
    for iterations in range(1, _GLM_MAX_ITER + 1):
        eta = [sum(xi * b for xi, b in zip(row, beta)) + off for row, off in zip(x, offset)]
        mu = [v.exp() for v in eta]
        z = [et - off + (yi - m) / m for et, off, yi, m in zip(eta, offset, y, mu)]
        xtwx = [[sum(x[k][i] * mu[k] * x[k][j] for k in range(len(x))) for j in range(p)] for i in range(p)]
        xtwz = [sum(x[k][i] * mu[k] * z[k] for k in range(len(x))) for i in range(p)]
        new = _solve(xtwx, xtwz)
        if max(abs(a - b) for a, b in zip(new, beta)) < Decimal("1e-12"):
            beta, converged = new, True
            break
        beta = new
    if not converged:
        raise InputError(f"GLM: did not converge within {_GLM_MAX_ITER} iterations.")
    mu = [(sum(xi * b for xi, b in zip(row, beta)) + off).exp() for row, off in zip(x, offset)]
    deviance = 2 * sum((yi * (yi / m).ln() if yi else Decimal(0)) - (yi - m) for yi, m in zip(y, mu))
    q = Decimal("1e-10")
    return {
        "base_levels": bases,
        "coefficients": {c: _string(b.quantize(q)) for c, b in zip(columns, beta)},
        "relativities": {c: _sig(b.exp()) for c, b in zip(columns[1:], beta[1:])},
        "base_frequency": _sig(beta[0].exp()),
        "deviance": _string(deviance.quantize(q)) if abs(deviance) >= q else "0",
        "degrees_of_freedom": len(data) - p,
        "iterations": iterations,
        "notes": "Log-link Poisson with a log(exposure) offset; no standard errors and no overdispersion correction.",
    }


@_math
def gamma_severity_glm(rows: list[dict[str, Any]], factors: list[str],
                       base_levels: dict[str, str] | None = None) -> dict[str, Any]:
    """Log-link gamma severity (average claim) GLM weighted by claim count; categorical factors, fitted by IRLS.

    Each row: {"levels": {factor: level}, "claims": integer >= 1, "total_loss": > 0}; the response is the average
    claim (total_loss / claims) and the weight is the claim count. Output has the same shape as the Poisson GLM:
    coefficients, relativities, base severity, deviance and degrees of freedom. Pure-premium relativity =
    frequency relativity x severity relativity (with the same factors and base levels). No standard errors and
    no estimate of the dispersion parameter.
    """
    if not isinstance(rows, list) or not 1 <= len(rows) <= _GLM_MAX_ROWS:
        raise InputError(f"rows: expected a list of 1-{_GLM_MAX_ROWS} rows.")
    if not isinstance(factors, list) or not 1 <= len(factors) <= 5 \
            or any(not isinstance(f, str) or not _FACTOR_NAME.fullmatch(f) for f in factors) or len(set(factors)) != len(factors):
        raise InputError("factors: expected 1-5 distinct factor names.")
    base_levels = {} if base_levels is None else base_levels
    if not isinstance(base_levels, dict) or set(base_levels) - set(factors):
        raise InputError("base_levels may only contain factors listed in factors.")
    data = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"levels", "claims", "total_loss"} or not isinstance(row["levels"], dict):
            raise InputError(f"rows[{i}]: expected exactly the fields levels, claims, total_loss.")
        if missing := [f for f in factors if f not in row["levels"]]:
            raise InputError(f"rows[{i}]: factor missing from levels: {', '.join(missing)} (extra factors are ignored).")
        levels = {}
        for f in factors:
            v = row["levels"][f]
            if not isinstance(v, str) or not _FACTOR_NAME.fullmatch(v):
                raise InputError(f"rows[{i}].levels.{f}: expected a level name of 1-40 characters.")
            levels[f] = v
        n = Decimal(integer(row["claims"], f"rows[{i}].claims", minimum=1, maximum=1_000_000_000))
        loss = number(row["total_loss"], f"rows[{i}].total_loss")
        if loss <= 0:
            raise InputError(f"rows[{i}].total_loss must be positive (rows without claims do not belong in a severity model).")
        data.append((levels, n, loss / n))
    columns, bases = ["(intercept)"], {}
    for f in factors:
        seen = sorted({lv[f] for lv, _, _ in data})
        if len(seen) < 2:
            raise InputError(f"{f}: at least two levels are required.")
        base = base_levels.get(f, seen[0])
        if base not in seen:
            raise InputError(f"{f}: base level '{base}' does not occur in the data.")
        bases[f] = base
        columns += [f"{f}={level}" for level in seen if level != base]
    p = len(columns)
    if p > _GLM_MAX_PARAMS or p > len(data):
        raise InputError(f"GLM: the number of parameters ({p}) must not exceed the number of rows and must be at most {_GLM_MAX_PARAMS}.")
    x = [[Decimal(1)] + [Decimal(int(lv[c.split("=", 1)[0]] == c.split("=", 1)[1])) for c in columns[1:]] for lv, _, _ in data]
    w = [n for _, n, _ in data]
    y = [avg for _, _, avg in data]
    beta = [(sum(wi * yi for wi, yi in zip(w, y)) / sum(w)).ln()] + [Decimal(0)] * (p - 1)
    converged, iterations = False, 0
    for iterations in range(1, _GLM_MAX_ITER + 1):
        eta = [sum(xi * b for xi, b in zip(row, beta)) for row in x]
        mu = [v.exp() for v in eta]
        z = [et + (yi - m) / m for et, yi, m in zip(eta, y, mu)]
        xtwx = [[sum(x[k][i] * w[k] * x[k][j] for k in range(len(x))) for j in range(p)] for i in range(p)]
        xtwz = [sum(x[k][i] * w[k] * z[k] for k in range(len(x))) for i in range(p)]
        new = _solve(xtwx, xtwz)
        if max(abs(a - b) for a, b in zip(new, beta)) < Decimal("1e-12"):
            beta, converged = new, True
            break
        beta = new
    if not converged:
        raise InputError(f"GLM: did not converge within {_GLM_MAX_ITER} iterations.")
    mu = [sum(xi * b for xi, b in zip(row, beta)).exp() for row in x]
    deviance = 2 * sum(wi * (-(yi / m).ln() + (yi - m) / m) for wi, yi, m in zip(w, y, mu))
    q = Decimal("1e-10")
    return {
        "base_levels": bases,
        "coefficients": {c: _string(b.quantize(q)) for c, b in zip(columns, beta)},
        "relativities": {c: _sig(b.exp()) for c, b in zip(columns[1:], beta[1:])},
        "base_severity": _sig(beta[0].exp()),
        "deviance": _string(deviance.quantize(q)) if abs(deviance) >= q else "0",
        "degrees_of_freedom": len(data) - p,
        "iterations": iterations,
        "notes": "Log-link gamma weighted by claim count; no standard errors and no dispersion parameter.",
    }


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


_NUM = {"type": ["number", "string"], "description": "Finite decimal; rates are decimals, not percent (0.10 = 10%)."}
_TRIANGLE = {"type": "array", "minItems": 2, "maxItems": 100,
             "items": {"type": "array", "items": {"type": ["number", "string", "null"]}},
             "description": "Cumulative triangle, not incremental."}
_BASIS = {"type": "string", "enum": ["paid", "incurred"]}
_LIST_NUM = {"type": "array", "items": _NUM}
_DATE = {"type": "string", "description": "YYYY-MM-DD"}

TOOLS: dict[str, Tool] = {tool.name: tool for tool in [
    Tool("present_value", "Net present value at an explicit per-period rate.", present_value,
         _schema({"cashflows": {"type": "array", "maxItems": 10_000, "items": _schema({
             "period": {"type": "integer", "minimum": 0, "maximum": 10_000}, "amount": _NUM,
         }, ["period", "amount"])}, "rate": _NUM}, ["cashflows", "rate"])),
    Tool("annuity", "Annuity-certain with level payments at the end (immediate) or start (due) of each period.", annuity,
         _schema({"payment": _NUM, "rate": _NUM, "periods": {"type": "integer", "minimum": 1, "maximum": 10_000},
                  "timing": {"type": "string", "enum": ["immediate", "due"]}}, ["payment", "rate", "periods"])),
    Tool("life_insurance_pv", "Term life insurance on caller-supplied qx; benefit paid at the end of the period of death.",
         life_insurance_pv,
         _schema({"qx": {"type": "array", "items": _NUM, "minItems": 1, "maxItems": 200},
                  "benefit": _NUM, "rate": _NUM}, ["qx", "benefit", "rate"])),
    Tool("chain_ladder", "Cumulative Chain Ladder on an explicit paid/incurred basis; the reserve is not assumed to be pure IBNR.",
         chain_ladder,
         _schema({"triangle": _TRIANGLE, "basis": _BASIS, "tail_factor": _NUM}, ["triangle", "basis"])),
    Tool("bornhuetter_ferguson", "Bornhuetter-Ferguson estimate from earned premiums and a-priori loss ratios.",
         bornhuetter_ferguson,
         _schema({"triangle": _TRIANGLE, "basis": _BASIS, "earned_premiums": _LIST_NUM,
                  "expected_loss_ratios": _LIST_NUM, "tail_factor": _NUM},
                 ["triangle", "basis", "earned_premiums", "expected_loss_ratios"])),
    Tool("portfolio_metrics", "Frequency, severity, pure premium and loss ratio for a consistent closed cohort.",
         portfolio_metrics,
         _schema({"exposure": _NUM, "claim_count": {"type": "integer", "minimum": 0},
                  "total_loss": _NUM, "earned_premium": _NUM},
                 ["exposure", "claim_count", "total_loss", "earned_premium"])),
    Tool("life_annuity_pv", "Temporary life annuity, payable only while alive, on caller-supplied qx "
         "(payments at period end or start).", life_annuity_pv,
         _schema({"qx": {"type": "array", "items": _NUM, "minItems": 1, "maxItems": 200}, "payment": _NUM, "rate": _NUM,
                  "timing": {"type": "string", "enum": ["immediate", "due"]}}, ["qx", "payment", "rate"])),
    Tool("xl_layer_recovery", "Recovery from a per-occurrence excess-of-loss layer; optional aggregate limit via reinstatements.",
         xl_layer_recovery, _schema({"losses": _LIST_NUM, "retention": _NUM, "limit": _NUM,
                                     "reinstatements": {"type": "integer", "minimum": 0, "maximum": 100}},
                                    ["losses", "retention", "limit"])),
    Tool("credibility_estimate", "Bühlmann-style credibility weighting (k is supplied explicitly).", credibility_estimate,
         _schema({"observed_mean": _NUM, "exposure_units": _NUM, "prior_mean": _NUM, "k": _NUM},
                 ["observed_mean", "exposure_units", "prior_mean", "k"])),
    Tool("earned_exposure", "Exposure (in years) earned within a period, from policy start and end dates.", earned_exposure,
         _schema({"policies": {"type": "array", "items": _schema({"start": _DATE, "end": _DATE}, ["start", "end"])},
                  "period_start": _DATE, "period_end": _DATE,
                  "days_per_year": {"type": "integer", "minimum": 360, "maximum": 366}},
                 ["policies", "period_start", "period_end", "days_per_year"])),
    Tool("poisson_glm", "Log-link Poisson frequency GLM with exposure offset (categorical factors, relativities).",
         poisson_glm, _schema({"rows": {"type": "array", "maxItems": _GLM_MAX_ROWS, "items": _schema({
             "levels": {"type": "object", "additionalProperties": {"type": "string"}}, "exposure": _NUM,
             "claims": {"type": "integer", "minimum": 0, "maximum": 1_000_000_000}}, ["levels", "exposure", "claims"])},
             "factors": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 5},
             "base_levels": {"type": "object", "additionalProperties": {"type": "string"}}}, ["rows", "factors"])),
    Tool("gamma_severity_glm", "Log-link gamma severity GLM weighted by claim count (categorical factors).",
         gamma_severity_glm, _schema({"rows": {"type": "array", "maxItems": _GLM_MAX_ROWS, "items": _schema({
             "levels": {"type": "object", "additionalProperties": {"type": "string"}},
             "claims": {"type": "integer", "minimum": 1, "maximum": 1_000_000_000}, "total_loss": _NUM},
             ["levels", "claims", "total_loss"])},
             "factors": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 5},
             "base_levels": {"type": "object", "additionalProperties": {"type": "string"}}}, ["rows", "factors"])),
    Tool("life_cashflow_projection", "Per-period life policy cash flows with death and lapse decrements, and present values.",
         life_cashflow_projection, _schema({
             "qx": {"type": "array", "items": _NUM, "minItems": 1, "maxItems": 200}, "rate": _NUM, "premium": _NUM,
             "death_benefit": _NUM, "lapse": {"type": "array", "items": _NUM, "maxItems": 200},
             "maturity_benefit": _NUM, "expense_per_policy": _NUM,
             "surrender_value": {"type": "array", "items": _NUM, "maxItems": 200}},
             ["qx", "rate", "premium", "death_benefit"])),
    Tool("combined_ratio", "Loss ratio (incl. LAE), expense ratio and combined ratio on the same earned basis.",
         combined_ratio,
         _schema({"incurred_losses": _NUM, "loss_adjustment_expenses": _NUM, "acquisition_costs": _NUM,
                  "other_expenses": _NUM, "earned_premium": _NUM},
                 ["incurred_losses", "loss_adjustment_expenses", "acquisition_costs", "other_expenses", "earned_premium"])),
]}


def invoke_tool(name: str, arguments: Any) -> dict[str, Any]:
    """Run a registered tool by name with a JSON-object of keyword arguments."""
    if not isinstance(name, str):
        raise InputError("Tool name must be a string.")
    tool = TOOLS.get(name)
    if tool is None:
        raise InputError(f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise InputError("Tool input must be a JSON object.")
    try:
        inspect.signature(tool.function).bind(**arguments)
    except TypeError as exc:
        raise InputError(f"{name}: missing or unknown tool parameter: {exc}") from exc
    try:
        return tool.function(**arguments)
    except TypeError as exc:
        raise InputError(f"{name}: invalid input type.") from exc
