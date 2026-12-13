"""Calculators for personal injury and loss of provider under erstatningsansvarsloven (EAL).

Each function follows the text of LBK nr 1080 af 30/08/2025 and the yearly amounts orders (EAL § 15, stk. 2).
Results carry the steps, the assumptions and the § references (corpus chunk ids such as 'eal:§4') they rest on.
These are decision-support calculations, not a legal assessment.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any

from dkactuary.errors import InputError

TABLE = Path(__file__).resolve().parent / "data" / "tables" / "eal_satser.json"
CENT = Decimal("0.01")


@lru_cache(maxsize=1)
def _table() -> dict[str, Any]:
    return json.loads(TABLE.read_text("utf-8"))


def _years() -> dict[int, dict[str, Any]]:
    return {row["aar"]: row for row in _table()["aar"]}


# --- input helpers ---------------------------------------------------------------------------------------------

def _date(value: Any, name: str) -> date:
    if not isinstance(value, str):
        raise InputError(f"{name}: date YYYY-MM-DD expected.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise InputError(f"{name}: invalid date {value!r}; use YYYY-MM-DD.") from exc


def _dec(value: Any, name: str, lo: str | None = None, hi: str | None = None) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InputError(f"{name}: number expected.")
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise InputError(f"{name}: number expected, got {value!r}.") from exc
    if not d.is_finite():
        raise InputError(f"{name}: finite number expected.")
    if lo is not None and d < Decimal(lo):
        raise InputError(f"{name}: must be at least {lo}.")
    if hi is not None and d > Decimal(hi):
        raise InputError(f"{name}: must be at most {hi}.")
    return d


def _bool(value: Any, name: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise InputError(f"{name}: true or false expected.")
    return value


def _money(d: Decimal) -> str:
    return str(d.quantize(CENT, rounding=ROUND_HALF_UP))


def _round500(d: Decimal) -> Decimal:
    return (d / 500).quantize(Decimal(1), rounding=ROUND_HALF_UP) * 500


def _age(birth: date, when: date) -> int:
    return when.year - birth.year - ((when.month, when.day) < (birth.month, birth.day))


def _age_at(args: dict[str, Any], when_name: str, when: date | None) -> tuple[int, str]:
    """Whole years of age at the injury/death date, from `alder` or from `foedselsdato`."""
    if args.get("alder") is not None:
        a = args["alder"]
        if isinstance(a, bool) or not isinstance(a, int) or not 0 <= a <= 120:
            raise InputError("alder: whole years 0–120 at the date of injury/death.")
        return a, f"Alder ved {when_name}: {a} år (oplyst)."
    if args.get("foedselsdato") is None or when is None:
        raise InputError(f"Give alder (age in whole years at {when_name}) or foedselsdato together with the date.")
    b = _date(args["foedselsdato"], "foedselsdato")
    if b > when:
        raise InputError("foedselsdato is after the date of injury/death.")
    a = _age(b, when)
    return a, f"Alder ved {when_name}: {a} år (født {b.isoformat()}, {when_name} {when.isoformat()})."


def satser_for(when: date) -> dict[str, Any]:
    years = _years()
    row = years.get(when.year)
    if row is None:
        lo, hi = min(years), max(years)
        raise InputError(f"No official EAL amounts for {when.year}: the table covers {lo}–{hi}. "
                         f"The amounts for a year are published around December of the year before.")
    return row


def _forfald(args: dict[str, Any], notes: list[str]) -> date:
    if args.get("forfaldsdato") is None:
        d = date.today()
        notes.append(f"forfaldsdato ikke oplyst: beløbene for {d.year} er brugt (i dag). Efter EAL § 15, stk. 3, "
                     "gælder beløbene på det tidspunkt, hvor kravet kunne kræves betalt efter § 16, stk. 1.")
        return d
    return _date(args["forfaldsdato"], "forfaldsdato")


def _source(row: dict[str, Any]) -> dict[str, Any]:
    return {"aar": row["aar"], "bekendtgoerelse": row["kilde"]["navn"], "url": row["kilde"]["url"]}


def _check_keys(args: dict[str, Any], allowed: set[str]) -> None:
    extra = set(args) - allowed
    if extra:
        raise InputError(f"Unknown parameter(s): {', '.join(sorted(extra))}.")


# --- regulation of årsløn (§ 15, stk. 3, 2. pkt.) -----------------------------------------------------------------

def regulate(amount: Decimal, start: date, end: date) -> tuple[Decimal, list[dict[str, str]]]:
    """Regulate by (2.0 + tilpasningsprocent) % on every 1 January after `start` up to and including `end`."""
    years = _years()
    steps = []
    value = amount
    for y in range(start.year + 1, end.year + 1):
        row = years.get(y)
        if row is None:
            raise InputError(f"No regulation percentage for {y} in the table ({min(years)}–{max(years)}).")
        pct = Decimal(row["reguleringsprocent"])
        value = value * (1 + pct / 100)
        steps.append({"aar": str(y), "procent": str(pct)})
    return value, steps


def _aarsloen(args: dict[str, Any], skade: date, forfald: date, steps: list[str], notes: list[str]) -> Decimal:
    raw = _dec(args.get("aarsloen"), "aarsloen", lo="0")
    if _bool(args.get("aarsloen_er_reguleret"), "aarsloen_er_reguleret", False):
        notes.append("Årslønnen er oplyst som allerede reguleret til forfaldstidspunktet (ingen § 15-regulering).")
        steps.append(f"Årsløn (oplyst, reguleret): {_money(raw)} kr.")
        return raw
    value, regs = regulate(raw, skade, forfald)
    if not regs:
        steps.append(f"Årsløn: {_money(raw)} kr. (ingen 1. januar mellem skadesdato og forfaldsdato, ingen regulering).")
        return raw
    if _bool(args.get("afrund_aarsloen"), "afrund_aarsloen", True):
        rounded = _round500(value)
        notes.append("Den regulerede årsløn er afrundet til nærmeste med 500 delelige beløb, idet § 15, stk. 3, "
                     "2. pkt., henviser til reglerne i stk. 1 (regulering af det uafrundede beløb, afrunding til 500). "
                     "Sæt afrund_aarsloen=false for at bruge det uafrundede beløb.")
    else:
        rounded = value
    pct = ", ".join(f"{r['aar']}: {r['procent']} %" for r in regs)
    steps.append(f"Årsløn {_money(raw)} kr. reguleret efter § 15, stk. 3 ({pct}) = {_money(value)} kr."
                 + (f" → {_money(rounded)} kr." if rounded != value else ""))
    return rounded


def _reduction_9(age: int) -> Decimal:
    a = min(age, 69)
    return Decimal(max(0, a - 29) + 2 * max(0, a - 54))


def _reduction_4(age: int) -> Decimal:
    a = min(age, 69)
    return Decimal(max(0, a - 39) + max(0, a - 59))


# --- calculators ------------------------------------------------------------------------------------------------

def eal_satser(**args: Any) -> dict[str, Any]:
    _check_keys(args, {"dato"})
    d = _date(args["dato"], "dato") if args.get("dato") is not None else date.today()
    row = satser_for(d)
    t = _table()
    return {
        "aar": row["aar"],
        "beloeb": {k: str(v) for k, v in row["beloeb"].items()},
        "bestemmelser": t["bestemmelser"],
        "reguleringsprocent": row["reguleringsprocent"],
        "tilpasningsprocent": row["tilpasningsprocent"],
        "kilde": _source(row),
        "note": t["note"],
    }


def svie_og_smerte(**args: Any) -> dict[str, Any]:
    _check_keys(args, {"sygedage", "forfaldsdato"})
    days = args.get("sygedage")
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= 100_000:
        raise InputError("sygedage: whole number of days the injured person was ill (0–100000).")
    notes: list[str] = []
    forfald = _forfald(args, notes)
    row = satser_for(forfald)
    rate, cap = Decimal(row["beloeb"]["svie_smerte_pr_dag"]), Decimal(row["beloeb"]["svie_smerte_max"])
    gross = rate * days
    result = min(gross, cap)
    steps = [f"{days} sygedage × {rate} kr. = {_money(gross)} kr."]
    if gross > cap:
        steps.append(f"Loftet efter § 3, 3. pkt., er {cap} kr.")
    notes.append("Der kan i særlige tilfælde ydes godtgørelse, selv om skadelidte ikke er syg (§ 3, 2. pkt.); "
                 "det er ikke medregnet.")
    return {"godtgoerelse": _money(result), "beregning": steps, "forudsaetninger": notes,
            "hjemmel": ["eal:§3", "eal:§15", "eal:§16"], "satser": _source(row)}


def varigt_men(**args: Any) -> dict[str, Any]:
    _check_keys(args, {"mengrad", "alder", "foedselsdato", "skadesdato", "forfaldsdato"})
    grad = _dec(args.get("mengrad"), "mengrad", lo="0", hi="200")
    notes: list[str] = []
    forfald = _forfald(args, notes)
    skade = _date(args["skadesdato"], "skadesdato") if args.get("skadesdato") is not None else None
    age, age_note = _age_at(args, "skadens indtræden", skade)
    notes.append(age_note)
    row = satser_for(forfald)
    full, cap = Decimal(row["beloeb"]["men_100_pct"]), Decimal(row["beloeb"]["men_max"])
    steps: list[str] = []
    if grad < 5:
        steps.append(f"Méngrad {grad} % er under 5 %: ingen godtgørelse (§ 4, stk. 1, 5. pkt.).")
        return {"godtgoerelse": "0.00", "beregning": steps, "forudsaetninger": notes,
                "hjemmel": ["eal:§4"], "satser": _source(row)}
    base = full * grad / 100
    steps.append(f"{full} kr. × {grad} % = {_money(base)} kr. (§ 4, stk. 1)")
    if base > cap:
        base = cap
        steps.append(f"Begrænset til højst {cap} kr. (§ 4, stk. 1, 4. pkt.)")
    if grad > 100:
        notes.append("Méngrad over 100 % forudsætter 'særlige tilfælde' efter § 4, stk. 1, 3.–4. pkt.")
    red = _reduction_4(age)
    result = base * (1 - red / 100)
    if red:
        steps.append(f"Aldersnedsættelse efter § 4, stk. 2: {red} % → {_money(result)} kr.")
    return {"godtgoerelse": _money(result), "aldersnedsaettelse_pct": str(red), "beregning": steps,
            "forudsaetninger": notes, "hjemmel": ["eal:§4", "eal:§15", "eal:§16"], "satser": _source(row)}


def erhvervsevnetab(**args: Any) -> dict[str, Any]:
    _check_keys(args, {"aarsloen", "erhvervsevnetab", "mengrad", "alder", "foedselsdato", "skadesdato",
                       "forfaldsdato", "aarsloen_er_reguleret", "afrund_aarsloen"})
    notes: list[str] = []
    forfald = _forfald(args, notes)
    skade = _date(args.get("skadesdato"), "skadesdato")
    if skade > forfald:
        raise InputError("skadesdato is after forfaldsdato.")
    age, age_note = _age_at(args, "skadens indtræden", skade)
    notes.append(age_note)
    row = satser_for(forfald)
    steps: list[str] = []
    if age < 15:  # § 8
        if args.get("mengrad") is None:
            raise InputError("The injured person was under 15: § 8 uses the méngrad, so give mengrad (percent).")
        grad = _dec(args["mengrad"], "mengrad", lo="0", hi="200")
        if grad < 5:
            steps.append(f"Under 15 år og méngrad {grad} % under 5 %: ingen erstatning (§ 8, 2. pkt.).")
            return {"erstatning": "0.00", "beregning": steps, "forudsaetninger": notes, "hjemmel": ["eal:§8"],
                    "satser": _source(row)}
        normal = Decimal(row["beloeb"]["normalaarsloen_under_15"])
        result = normal * grad / 100 * 10
        steps.append(f"Under 15 år: {normal} kr. × {grad} % × 10 = {_money(result)} kr. (§ 8)")
        notes.append("§ 9 (aldersnedsættelse) har ingen betydning under 15 år.")
        return {"erstatning": _money(result), "beregning": steps, "forudsaetninger": notes,
                "hjemmel": ["eal:§8", "eal:§15", "eal:§16"], "satser": _source(row)}
    pct = _dec(args.get("erhvervsevnetab"), "erhvervsevnetab", lo="0", hi="100")
    if pct < 15:
        steps.append(f"Erhvervsevnetab {pct} % er under 15 %: ingen erstatning (§ 5, stk. 3, 2. pkt.).")
        return {"erstatning": "0.00", "beregning": steps, "forudsaetninger": notes, "hjemmel": ["eal:§5"],
                "satser": _source(row)}
    aarsloen = _aarsloen(args, skade, forfald, steps, notes)
    gross = aarsloen * pct / 100 * 10
    steps.append(f"{_money(aarsloen)} kr. × {pct} % × 10 = {_money(gross)} kr. (§ 6, stk. 1)")
    cap = Decimal(row["beloeb"]["erhvervsevnetab_max"])
    if gross > cap:
        gross = cap
        steps.append(f"Begrænset til højst {cap} kr. (§ 6, stk. 2)")
        notes.append("Maksimum efter § 6, stk. 2, er anvendt før aldersnedsættelsen efter § 9.")
    red = _reduction_9(age)
    result = gross * (1 - red / 100)
    if red:
        steps.append(f"Aldersnedsættelse efter § 9: {red} % → {_money(result)} kr.")
    notes.append("Årslønnen er skadelidtes samlede erhvervsindtægt i året før skaden (§ 7, stk. 1). Et skøn efter "
                 "§ 7, stk. 2, og fradrag (fx arbejdsskadeerstatning) er ikke foretaget.")
    return {"erstatning": _money(result), "aldersnedsaettelse_pct": str(red), "beregning": steps,
            "forudsaetninger": notes, "hjemmel": ["eal:§5", "eal:§6", "eal:§7", "eal:§9", "eal:§15", "eal:§16"],
            "satser": _source(row)}


def forsoergertab(**args: Any) -> dict[str, Any]:
    _check_keys(args, {"aarsloen", "alder", "foedselsdato", "doedsdato", "forfaldsdato", "aegtefaelle_samlever",
                       "fravig_minimum", "boern", "eneforsoerger", "aarsloen_er_reguleret", "afrund_aarsloen"})
    notes: list[str] = []
    forfald = _forfald(args, notes)
    death = _date(args.get("doedsdato"), "doedsdato")
    if death > forfald:
        raise InputError("doedsdato is after forfaldsdato.")
    row = satser_for(forfald)
    spouse = _bool(args.get("aegtefaelle_samlever"), "aegtefaelle_samlever", True)
    age = 0
    if spouse:  # the deceased's age only matters for the spouse/cohabitant claim (§ 13, stk. 2)
        age, age_note = _age_at(args, "dødsfaldet", death)
        notes.append(age_note.replace("Alder", "Afdødes alder"))
    out: dict[str, Any] = {"satser": _source(row)}
    steps: list[str] = []
    hjemmel = ["eal:§12", "eal:§15", "eal:§16"]
    total = Decimal(0)
    if spouse:
        hjemmel += ["eal:§13", "eal:§9", "eal:§14a"]
        if age < 15:
            full = Decimal(row["beloeb"]["normalaarsloen_under_15"]) * 10
            steps.append(f"Afdøde under 15 år: fuldt erhvervsevnetab efter § 8 = {_money(full)} kr.")
        else:
            if args.get("aarsloen") is None:
                raise InputError("aarsloen: the deceased's annual earned income in the year before death.")
            aarsloen = _aarsloen(args, death, forfald, steps, notes)
            full = aarsloen * 10
            cap = Decimal(row["beloeb"]["erhvervsevnetab_max"])
            if full > cap:
                full = cap
                steps.append(f"Fuldt erhvervsevnetab begrænset til {cap} kr. (§ 6, stk. 2)")
            steps.append(f"Erstatning ved fuldstændigt tab af erhvervsevne: {_money(full)} kr. (§§ 5–8)")
        share = full * Decimal("0.30")
        steps.append(f"30 % heraf = {_money(share)} kr. (§ 13, stk. 1, 1. pkt.)")
        minimum = Decimal(row["beloeb"]["forsoergertab_min"])
        if _bool(args.get("fravig_minimum"), "fravig_minimum", False):
            notes.append("Minimumsbeløbet er fraveget ('særlige omstændigheder', § 13, stk. 1, 2. pkt.).")
            base = share
        else:
            base = max(share, minimum)
            if minimum > share:
                steps.append(f"Minimum {minimum} kr. anvendt (§ 13, stk. 1, 2. pkt.)")
        red = _reduction_9(age)
        spouse_amount = base * (1 - red / 100)
        if red:
            steps.append(f"Aldersnedsættelse efter §§ 13, stk. 2, og 9: {red} % → {_money(spouse_amount)} kr.")
            notes.append("Aldersnedsættelsen efter § 13, stk. 2, er anvendt på erstatningen efter stk. 1, herunder "
                         "et anvendt minimumsbeløb.")
        overgang = Decimal(row["beloeb"]["overgangsbeloeb"])
        steps.append(f"Overgangsbeløb {overgang} kr. (§ 14 a). Udelukker erstatning for begravelsesudgifter.")
        out["aegtefaelle_samlever"] = {"forsoergertabserstatning": _money(spouse_amount),
                                       "aldersnedsaettelse_pct": str(red), "overgangsbeloeb": _money(overgang)}
        total += spouse_amount + overgang
    kids = args.get("boern") or []
    if not isinstance(kids, list) or len(kids) > 20:
        raise InputError("boern: list of up to 20 children.")
    if kids:
        hjemmel.append("eal:§14")
        single = _bool(args.get("eneforsoerger"), "eneforsoerger", False)
        child_out = []
        for i, k in enumerate(kids):
            if not isinstance(k, dict) or set(k) - {"foedselsdato", "maanedligt_bidrag", "til_alder"}:
                raise InputError(f"boern[{i}]: object with foedselsdato, maanedligt_bidrag and optional til_alder.")
            born = _date(k.get("foedselsdato"), f"boern[{i}].foedselsdato")
            monthly = _dec(k.get("maanedligt_bidrag"), f"boern[{i}].maanedligt_bidrag", lo="0")
            until = k.get("til_alder", 18)
            if isinstance(until, bool) or not isinstance(until, int) or not 1 <= until <= 24:
                raise InputError(f"boern[{i}].til_alder: whole years 1–24 (default 18).")
            end = date(born.year + until, born.month, 28 if (born.month, born.day) == (2, 29) else born.day)
            months = max(0, (end.year - death.year) * 12 + (end.month - death.month)
                         - (1 if end.day < death.day else 0))
            amount = monthly * months * (2 if single else 1)
            value, regs = regulate(amount, death, forfald)
            line = (f"Barn {i + 1}: {months} måneder × {monthly} kr." + (" × 2 (eneforsørger)" if single else "")
                    + f" = {_money(amount)} kr.")
            if regs:
                line += f", reguleret efter § 15, stk. 3 = {_money(value)} kr."
            steps.append(line)
            child_out.append({"barn": i + 1, "maaneder": months, "erstatning": _money(value)})
            total += value
        notes.append("Børneerstatning (§ 14): summen af de bidrag, afdøde på skadestidspunktet kunne være pålagt. "
                     "Det månedlige bidrag (normalbidrag på dødstidspunktet) oplyses af brugeren; hele måneder fra "
                     "dødsfaldet til barnets til_alder (standard 18 år) tælles.")
        out["boern"] = child_out
    if not spouse and not kids:
        raise InputError("Nothing to calculate: set aegtefaelle_samlever=true and/or give boern.")
    out.update({"i_alt": _money(total), "beregning": steps, "forudsaetninger": notes, "hjemmel": hjemmel})
    return out


TOOLS = {
    "eal_satser": eal_satser,
    "eal_svie_smerte": svie_og_smerte,
    "eal_varigt_men": varigt_men,
    "eal_erhvervsevnetab": erhvervsevnetab,
    "eal_forsoergertab": forsoergertab,
}
