#!/usr/bin/env python3
"""Build src/dkactuary/data/tables/eal_satser.json from the Justice Ministry's yearly orders.

Each year the minister publishes "Bekendtgørelse om regulering af erstatnings- og godtgørelsesbeløb i henhold
til lov om erstatningsansvar" (EAL § 15, stk. 2). It states the amounts that apply to claims that can be demanded
paid (EAL § 16, stk. 1) in that calendar year, and the tilpasningsprocent used for the regulation (2.0 + tp).

    python3 scripts/build_eal_satser.py            # find, fetch and parse every order
    python3 scripts/build_eal_satser.py --offline  # parse data/raw/eal_satser/*.xml only

Only orders with the post-2002 structure (all eight amounts below) are kept, i.e. calendar years 2008 onwards.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw" / "eal_satser"
OUT = ROOT / "src" / "dkactuary" / "data" / "tables" / "eal_satser.json"
BASE = "https://www.retsinformation.dk"
UA = "dkactuary-mcp table builder (+https://github.com/kasperlaessoe/dkactuary-mcp)"
TITLE = "Bekendtgørelse om regulering af erstatnings- og godtgørelsesbeløb i henhold til lov om erstatningsansvar"

# provision text in the order -> field name
FIELDS = [
    (r"§ 3, 1\. pkt\.", "svie_smerte_pr_dag", "§ 3, 1. pkt."),
    (r"§ 3, 3\. pkt\.", "svie_smerte_max", "§ 3, 3. pkt."),
    (r"§ 4, stk\. 1, 2\. pkt\.", "men_100_pct", "§ 4, stk. 1, 2. pkt."),
    (r"§ 4, stk\. 1, 4\. pkt\.", "men_max", "§ 4, stk. 1, 4. pkt."),
    (r"§ 6, stk\. 2", "erhvervsevnetab_max", "§ 6, stk. 2"),
    (r"§ 8", "normalaarsloen_under_15", "§ 8"),
    (r"§ 13, stk\. 1(?:, 2\. pkt\.)?", "forsoergertab_min", "§ 13, stk. 1, 2. pkt."),
    (r"§ 14 a", "overgangsbeloeb", "§ 14 a"),
]


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def find_orders() -> list[tuple[str, str]]:
    q = urllib.parse.urlencode({"t": TITLE, "h": "true", "ps": "100"})
    data = json.loads(fetch(f"{BASE}/api/documentsearch?{q}"))
    out = []
    for x in data["documents"]:
        if x["title"].strip() == TITLE and x["shortName"].startswith("BEK"):
            out.append((x["retsinfoLink"].removeprefix("/eli/"), x["shortName"]))
    return sorted(out)


def text_of(root: ET.Element) -> str:
    body = root.find("DokumentIndhold")
    return " ".join(" ".join(t.replace("\xa0", " ").split()) for t in body.itertext() if t.strip())


def parse(raw: bytes, eli: str) -> dict | None:
    root = ET.fromstring(raw)
    if root.find("DokumentIndhold") is None:
        return None
    t = text_of(root)
    m = root.find("Meta")
    period = re.search(r"i perioden 1\. januar (\d{4})", t)
    tp = re.search(r"Tilpasningsprocenten for finansåret (\d{4}) udgør (-?\d+(?:,\d+)?)", t)
    if not period or not tp or period.group(1) != tp.group(1):
        return None
    year = int(period.group(1))
    amounts: dict[str, int] = {}
    provisions: dict[str, str] = {}
    for pattern, field, prov in FIELDS:
        hit = re.search(r"lovens " + pattern + r"[^.]*?nævnte beløb udgør ([\d.]+) kr", t)
        if not hit:
            return None
        amounts[field] = int(hit.group(1).replace(".", ""))
        provisions[field] = prov
    d = (m.findtext("DiesSigni") or "").strip()
    return {
        "aar": year,
        "gyldig_fra": f"{year}-01-01",
        "tilpasningsprocent": tp.group(2).replace(",", "."),
        "reguleringsprocent": str(round(2.0 + float(tp.group(2).replace(",", ".")), 1)),
        "beloeb": amounts,
        "kilde": {"navn": f"BEK nr {(m.findtext('Number') or '').strip()} af {d[8:10]}/{d[5:7]}/{d[:4]}",
                  "url": f"{BASE}/eli/{eli}", "sha256": hashlib.sha256(raw).hexdigest()},
    }, provisions


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    RAW.mkdir(parents=True, exist_ok=True)
    if args.offline:
        orders = [(p.stem.replace("_", "/"), p.stem) for p in sorted(RAW.glob("*.xml"))]
    else:
        orders = find_orders()
    years: dict[int, dict] = {}
    provisions: dict[str, str] = {}
    for eli, name in orders:
        path = RAW / (eli.replace("/", "_") + ".xml")
        if args.offline:
            raw = path.read_bytes()
        else:
            raw = fetch(f"{BASE}/eli/{eli}/xml")
            time.sleep(0.3)
        parsed = parse(raw, eli)
        if parsed is None:
            print(f"skip {name} ({eli}): older structure or no body", file=sys.stderr)
            continue
        row, provisions = parsed
        if not args.offline:
            path.write_bytes(raw)
        if row["aar"] in years:
            raise SystemExit(f"two orders for {row['aar']}: {years[row['aar']]['kilde']['navn']} and {name}")
        years[row["aar"]] = row
    ordered = [years[y] for y in sorted(years)]
    for a, b in zip(ordered, ordered[1:]):
        if b["aar"] != a["aar"] + 1:
            raise SystemExit(f"gap between {a['aar']} and {b['aar']}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "titel": "Erstatnings- og godtgørelsesbeløb efter erstatningsansvarsloven (EAL § 15)",
        "note": "Beløbene gælder for erstatning og godtgørelse, der efter EAL § 16, stk. 1, kan kræves betalt i det "
                "pågældende kalenderår (EAL § 15, stk. 3). Reguleringsprocent = 2,0 + tilpasningsprocenten.",
        "bestemmelser": provisions,
        "aar": ordered,
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(ordered)} years: {ordered[0]['aar']}–{ordered[-1]['aar']} -> {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
