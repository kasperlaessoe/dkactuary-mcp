#!/usr/bin/env python3
"""Fetch Danish legislation from retsinformation.dk and build the search corpus.

    python3 scripts/build_corpus.py            # fetch every source, rebuild corpus + sources.json
    python3 scripts/build_corpus.py --offline  # rebuild from the XML already in data/raw/

For each source in SOURCES the LexDania XML (https://www.retsinformation.dk/eli/<eli>/xml) is saved to
data/raw/<key>.xml, checked to be the currently valid version, and split into one chunk per paragraph (§)
in src/dkactuary/data/corpus/<key>.jsonl. Amending acts published after a consolidated act (LBK) are looked
up through retsinformation's search and recorded in sources.json, so the server can warn that the consolidated
text may not include them yet. That lookup matches on title only and is best-effort.

Danish statutes, executive orders and court rulings are not protected by copyright (ophavsretsloven § 9).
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
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
DATA = ROOT / "src" / "dkactuary" / "data"
BASE = "https://www.retsinformation.dk"
UA = "dkactuary-mcp corpus builder (+https://github.com/kasperlaessoe/dkactuary-mcp)"

# key, ELI path, aliases accepted by the `lov` argument, optional chapter filter (substring of the chapter heading)
SOURCES: list[dict] = [
    {"key": "eal", "eli": "lta/2025/1080", "aliases": ["EAL", "erstatningsansvarsloven"]},
    {"key": "fal", "eli": "lta/2015/1237", "aliases": ["FAL", "forsikringsaftaleloven"]},
    {"key": "fil", "eli": "lta/2026/432", "aliases": ["FIL", "lov om finansiel virksomhed"]},
    {"key": "faerdselsloven", "eli": "lta/2026/118", "aliases": ["FL", "færdselsloven"],
     "chapters": ["Erstatning og forsikring"]},
    {"key": "asl", "eli": "lta/2026/667", "aliases": ["ASL", "arbejdsskadesikringsloven"]},
    {"key": "forsikringsformidling", "eli": "lta/2025/1543", "aliases": ["lov om forsikringsformidling"]},
    {"key": "renteloven", "eli": "lta/2014/459", "aliases": ["renteloven"]},
    {"key": "foraeldelsesloven", "eli": "lta/2015/1238", "aliases": ["forældelsesloven"]},
    {"key": "offererstatningsloven", "eli": "lta/2025/1400", "aliases": ["offererstatningsloven"]},
    {"key": "klage_erstatning_sundhed", "eli": "lta/2025/1250", "aliases": ["klage- og erstatningsloven", "KEL"]},
    {"key": "bek_eal_satser_2027", "eli": "lta/2026/1140", "aliases": []},
    {"key": "bek_eal_satser_2026", "eli": "lta/2025/1428", "aliases": []},
    {"key": "bek_vaerdiansaettelse", "eli": "lta/2024/1556", "aliases": ["værdiansættelsesbekendtgørelsen"]},
    {"key": "bek_ledelse_styring_forsikring", "eli": "lta/2024/1405", "aliases": []},
    {"key": "bek_kapitalisering_arbejdsskade", "eli": "lta/2024/1276", "aliases": ["kapitaliseringsbekendtgørelsen"]},
    {"key": "bek_aarsloen_arbejdsskade", "eli": "lta/2025/639", "aliases": []},
    {"key": "bek_faerdsel_forsikringsdaekning", "eli": "lta/2021/2260", "aliases": []},
]

MAX_CHUNK = 6000


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def words(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def line_text(e: ET.Element) -> str:
    return words("".join(e.itertext()))


def block_lines(e: ET.Element) -> list[str]:
    """Text lines of an element: one per Linea, skipping editorial notes (Nota)."""
    out: list[str] = []

    def walk(node: ET.Element) -> None:
        if node.tag == "Nota":
            return
        if node.tag == "Linea":
            t = line_text(node)
            if t:
                out.append(t)
            return
        for child in node:
            walk(child)

    walk(e)
    return out


def paragraph_text(p: ET.Element) -> tuple[str, str]:
    """(§ label, text) for a Paragraf element. Each Stk starts on its own line with its label."""
    label = ""
    lines: list[str] = []
    for child in p:
        if child.tag == "Explicatus":
            label = line_text(child)
        elif child.tag == "Stk":
            stk_label = ""
            body: list[str] = []
            for sc in child:
                if sc.tag == "Explicatus":
                    stk_label = line_text(sc)
                else:
                    body += block_lines(sc)
            if body:
                body[0] = (stk_label + " " + body[0]).strip()
            elif stk_label:
                body = [stk_label]
            lines += body
        elif child.tag != "Nota":
            lines += block_lines(child)
    text = (label + "\n" + "\n".join(lines)).strip()
    return label, text


def norm_para(label: str) -> str:
    """'§ 14 a.' -> '14a'; '§ 1.' -> '1'."""
    m = re.match(r"§\s*(\d+)\s*([a-zæøå]?)\s*\.?$", label.strip(), re.I)
    return (m.group(1) + m.group(2).lower()) if m else ""


def split_long(text: str) -> list[str]:
    if len(text) <= MAX_CHUNK:
        return [text]
    parts: list[str] = []
    cur = ""
    for line in text.split("\n"):
        if cur and len(cur) + len(line) + 1 > MAX_CHUNK:
            parts.append(cur)
            cur = ""
        while len(line) > MAX_CHUNK:  # a single enormous line (lists, tables)
            parts.append(line[:MAX_CHUNK])
            line = line[MAX_CHUNK:]
        cur = (cur + "\n" + line) if cur else line
    if cur:
        parts.append(cur)
    return parts


def chunks(root: ET.Element, key: str, chapters: list[str] | None) -> list[dict]:
    body = root.find("DokumentIndhold")
    if body is None:
        raise SystemExit(f"{key}: no DokumentIndhold in XML")
    out: list[dict] = []
    seen: set[str] = set()
    state = {"chapter": "", "group": "", "ikraft": 0, "bilag": 0}

    def heading(e: ET.Element) -> str:
        parts = [line_text(c) for c in e if c.tag in ("Explicatus", "Rubrica")]
        return " – ".join(p for p in parts if p)

    def include() -> bool:
        return not chapters or any(c.lower() in state["chapter"].lower() for c in chapters)

    def add(cid: str, para: str, label: str, text: str, section: str) -> None:
        pieces = split_long(text)
        for i, piece in enumerate(pieces):
            pid = cid if len(pieces) == 1 else f"{cid}#{i + 1}"
            if pid in seen:
                raise SystemExit(f"{key}: duplicate chunk id {pid}")
            seen.add(pid)
            out.append({"id": pid, "paragraf": para, "label": label, "afsnit": section,
                        "del": i + 1 if len(pieces) > 1 else None, "text": piece})

    def walk(e: ET.Element, ctx: str) -> None:
        for child in e:
            tag = child.tag
            if tag == "Kapitel":
                state["chapter"] = heading(child)
                state["group"] = ""
                walk(child, ctx)
                state["chapter"] = ""
            elif tag == "ParagrafGruppe":
                rub = child.find("Rubrica")
                state["group"] = line_text(rub) if rub is not None else ""
                walk(child, ctx)
                state["group"] = ""
            elif tag in ("Paragraf", "IkraftCentreretParagraf"):
                if not include():
                    continue
                label, text = paragraph_text(child)
                para = norm_para(label)
                section = " › ".join(x for x in (state["chapter"], state["group"]) if x)
                if ctx == "main" and para:
                    add(f"{key}:§{para}", para, label, text, section)
                elif ctx.startswith("ikraft") and para:
                    add(f"{key}:{ctx}:§{para}", "", label, text, "Ikrafttræden (ændringslov)")
                else:
                    add(f"{key}:{ctx}:{len(out)}", "", label, text, section)
            elif tag == "Ikraft":
                if chapters:
                    continue
                state["ikraft"] += 1
                walk(child, f"ikraft{state['ikraft']}")
            elif tag == "Bilag":
                if chapters:
                    continue
                state["bilag"] += 1
                lines = block_lines(child)
                if lines:
                    add(f"{key}:bilag{state['bilag']}", "", f"Bilag {state['bilag']}", "\n".join(lines), "Bilag")
            elif tag in ("Indledning",):
                if chapters:
                    continue
                lines = block_lines(child)
                if lines:
                    add(f"{key}:indledning", "", "Indledning", "\n".join(lines), "")
            elif tag in ("Exitus",) and ctx == "main" and not chapters:
                lines = block_lines(child)  # executive orders without chapters sometimes have loose text
                if lines:
                    add(f"{key}:tekst{len(out)}", "", "", "\n".join(lines), "")
            else:
                walk(child, ctx)

    walk(body, "main")
    return out


def meta(root: ET.Element) -> dict:
    m = root.find("Meta")
    get = lambda tag: (m.findtext(tag) or "").strip()  # noqa: E731
    return {"title": get("DocumentTitle"), "type": get("DocumentType").split()[0] if get("DocumentType") else "",
            "status": get("Status"), "date": get("DiesSigni"), "year": get("Year"),
            "number": get("Number"), "popular_title": get("PopularTitle")}


def short_name(md: dict) -> str:
    d = md["date"]
    dk = f"{d[8:10]}/{d[5:7]}/{d[0:4]}" if len(d) == 10 else d
    return f"{md['type']} nr {md['number']} af {dk}"


def later_amendments(md: dict) -> list[dict]:
    """Amending acts (LOV) published after a consolidated act, found by title. Best-effort."""
    if md["type"] != "LBK":
        return []
    m = re.search(r"af (lov om .+?)(?: \(|$)", md["title"])
    if not m:
        m = re.search(r"af (\w+loven)", md["title"])
    if not m:
        return []
    name = m.group(1).lower()
    q = urllib.parse.urlencode({"t": name, "h": "false", "ps": "50"})
    data = json.loads(fetch(f"{BASE}/api/documentsearch?{q}"))
    out = []
    for x in data.get("documents", []):
        if not x["shortName"].startswith("LOV nr") or name not in x["title"].lower():
            continue
        if "ændring" not in x["title"].lower():
            continue
        d, mo, y = x["shortName"].rsplit(" af ", 1)[1].split("/")
        when = f"{y}-{mo}-{d}"
        if when > md["date"]:
            out.append({"name": x["shortName"], "title": x["title"], "date": when,
                        "url": BASE + x["retsinfoLink"]})
    return sorted(out, key=lambda a: a["date"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="use data/raw/*.xml, do not fetch")
    args = ap.parse_args()
    RAW.mkdir(parents=True, exist_ok=True)
    (DATA / "corpus").mkdir(parents=True, exist_ok=True)
    old_sources = {}
    if (DATA / "sources.json").is_file():
        old_sources = {s["key"]: s for s in json.loads((DATA / "sources.json").read_text("utf-8"))["sources"]}
    sources = []
    total = 0
    for src in SOURCES:
        key, eli = src["key"], src["eli"]
        raw_path = RAW / f"{key}.xml"
        if args.offline:
            raw = raw_path.read_bytes()
            fetched = old_sources.get(key, {}).get("fetched")
        else:
            raw = fetch(f"{BASE}/eli/{eli}/xml")
            raw_path.write_bytes(raw)
            fetched = date.today().isoformat()
            time.sleep(0.5)
        root = ET.fromstring(raw)
        md = meta(root)
        if md["status"] != "Valid":
            print(f"WARNING {key}: status is {md['status']!r}, not 'Valid' – a newer version probably exists",
                  file=sys.stderr)
        recs = chunks(root, key, src.get("chapters"))
        if not recs:
            raise SystemExit(f"{key}: no chunks extracted")
        amendments = (old_sources.get(key, {}).get("later_amendments", []) if args.offline
                      else later_amendments(md))
        entry = {
            "key": key, "title": md["title"], "popular_title": md["popular_title"] or None,
            "short_name": short_name(md), "type": md["type"], "date": md["date"], "status": md["status"],
            "url": f"{BASE}/eli/{eli}", "aliases": src["aliases"], "chapters_included": src.get("chapters"),
            "fetched": fetched, "sha256": hashlib.sha256(raw).hexdigest(), "chunks": len(recs),
            "later_amendments": amendments,
        }
        sources.append(entry)
        with open(DATA / "corpus" / f"{key}.jsonl", "w", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps({"source": key, **r}, ensure_ascii=False) + "\n")
        total += len(recs)
        flag = f", {len(amendments)} later amending act(s)" if amendments else ""
        print(f"{key:34} {entry['short_name']:28} {len(recs):4} chunks{flag}")
    (DATA / "sources.json").write_text(json.dumps(
        {"note": "Generated by scripts/build_corpus.py from retsinformation.dk. Danish statutes and executive "
                 "orders are not protected by copyright (ophavsretsloven § 9).", "sources": sources},
        ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{total} chunks from {len(sources)} sources")
    return 0


if __name__ == "__main__":
    sys.exit(main())
