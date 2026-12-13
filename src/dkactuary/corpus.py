"""The legislation corpus: loading, BM25 search with Danish stemming, and lookup by § or chunk id."""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from dkactuary.errors import InputError
from dkactuary.stemmer import stem

DATA = Path(__file__).resolve().parent / "data"
MAX_QUERY = 4000

_STOP = set("""og i at er en et den det de til af på for med som om der ikke kan skal har eller ved fra efter
denne dette disse sin sit sine han hun man jf stk nr pkt kr hvad hvordan hvornår hvilke hvilken""".split())


def tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).casefold()
    return [stem(w) for w in re.findall(r"[^\W_]+", text) if w not in _STOP]


@dataclass(frozen=True)
class Chunk:
    id: str
    source: str
    paragraf: str
    label: str
    afsnit: str
    text: str
    order: int


class Corpus:
    def __init__(self, data_dir: Path = DATA):
        meta = json.loads((data_dir / "sources.json").read_text("utf-8"))
        self.sources: dict[str, dict[str, Any]] = {s["key"]: s for s in meta["sources"]}
        self.chunks: list[Chunk] = []
        for key in self.sources:
            path = data_dir / "corpus" / f"{key}.jsonl"
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    r = json.loads(line)
                    self.chunks.append(Chunk(r["id"], r["source"], r["paragraf"], r["label"], r["afsnit"],
                                             r["text"], len(self.chunks)))
        self.by_id = {c.id: c for c in self.chunks}
        if len(self.by_id) != len(self.chunks):
            raise RuntimeError("duplicate chunk ids in corpus")
        self._aliases: dict[str, str] = {}
        for key, s in self.sources.items():
            for name in [key, *s.get("aliases", []), s.get("popular_title") or "", s["title"]]:
                if name:
                    self._aliases[name.casefold()] = key
        # BM25
        self._tf = [Counter(tokens(c.afsnit + "\n" + c.text)) for c in self.chunks]
        self._len = [sum(t.values()) for t in self._tf]
        self._avg = sum(self._len) / len(self._len)
        self._df: Counter[str] = Counter()
        for t in self._tf:
            self._df.update(t.keys())

    # --- sources ---
    def resolve_source(self, name: Any) -> str:
        if not isinstance(name, str) or not name.strip():
            raise InputError("lov: give a source key or name, e.g. 'EAL', 'FAL', 'FIL', 'erstatningsansvarsloven'.")
        key = self._aliases.get(name.strip().casefold())
        if key is None:
            known = ", ".join(sorted(self.sources))
            raise InputError(f"Unknown source {name!r}. Known source keys: {known}.")
        return key

    def source_info(self, key: str) -> dict[str, Any]:
        s = self.sources[key]
        info = {"kilde": key, "titel": s["title"], "betegnelse": s["short_name"], "url": s["url"],
                "hentet": s["fetched"]}
        if s.get("popular_title"):
            info["populaertitel"] = s["popular_title"]
        if s.get("chapters_included"):
            info["kun_kapitler"] = s["chapters_included"]
        if s.get("later_amendments"):
            info["senere_aendringer"] = [f"{a['name']}: {a['title']}" for a in s["later_amendments"]]
            info["advarsel"] = ("Later amending acts exist that this consolidated text may not include; "
                                "check the current text on retsinformation.dk.")
        return info

    def chunk_out(self, c: Chunk) -> dict[str, Any]:
        s = self.sources[c.source]
        out = {"id": c.id, "kilde": c.source, "lov": s.get("popular_title") or s["title"],
               "betegnelse": s["short_name"], "paragraf": c.label or None, "afsnit": c.afsnit or None,
               "tekst": c.text, "url": s["url"]}
        if s.get("later_amendments"):
            out["advarsel"] = "Senere ændret ved " + ", ".join(a["name"] for a in s["later_amendments"]) + \
                              " – the consolidated text may be out of date."
        return out

    # --- search ---
    def search(self, query: Any, limit: Any = 5, source: Any = None) -> list[dict[str, Any]]:
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY:
            raise InputError(f"soegning: text of 1–{MAX_QUERY} characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise InputError("antal: integer 1–20.")
        only = self.resolve_source(source) if source is not None else None
        terms = set(tokens(query))
        n = len(self.chunks)
        scored: list[tuple[float, Chunk]] = []
        for c, tf, length in zip(self.chunks, self._tf, self._len):
            if only and c.source != only:
                continue
            score = 0.0
            for term in terms:
                f = tf.get(term)
                if not f:
                    continue
                idf = math.log(1 + (n - self._df[term] + 0.5) / (self._df[term] + 0.5))
                score += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * length / self._avg))
            if score > 0:
                if ":ikraft" in c.id:  # transitional provisions of amending acts: keep findable, rank lower
                    score *= 0.5
                scored.append((score, c))
        scored.sort(key=lambda x: (-x[0], x[1].order))
        return [{**self.chunk_out(c), "score": round(s, 3)} for s, c in scored[:limit]]

    # --- lookup ---
    def paragraph(self, source: Any, paragraf: Any) -> list[dict[str, Any]]:
        key = self.resolve_source(source)
        if isinstance(paragraf, bool) or not isinstance(paragraf, (int, str)):
            raise InputError("paragraf: e.g. 4, '14 a' or '§ 14 a'.")
        p = re.sub(r"[§\s.]", "", str(paragraf)).lower()
        if not re.fullmatch(r"\d+[a-zæøå]?", p):
            raise InputError("paragraf: e.g. 4, '14 a' or '§ 14 a'.")
        hits = [c for c in self.chunks if c.source == key and c.paragraf == p]
        if not hits:
            raise InputError(f"{self.sources[key]['short_name']} has no § {paragraf} in this corpus"
                             + (" (only some chapters are included)" if self.sources[key].get("chapters_included")
                                else "") + ".")
        return [self.chunk_out(c) for c in hits]

    def get(self, chunk_id: Any, neighbours: Any = 0) -> dict[str, Any]:
        if not isinstance(chunk_id, str) or chunk_id not in self.by_id:
            raise InputError("id: a chunk id from a search result, e.g. 'eal:§4'.")
        if isinstance(neighbours, bool) or not isinstance(neighbours, int) or not 0 <= neighbours <= 5:
            raise InputError("naboer: integer 0–5.")
        c = self.by_id[chunk_id]
        out = self.chunk_out(c)
        if neighbours:
            around = [x for x in self.chunks[max(0, c.order - neighbours): c.order + neighbours + 1]
                      if x.source == c.source and x.id != c.id]
            out["naboer"] = [{"id": x.id, "paragraf": x.label or None, "tekst": x.text} for x in around]
        return out


@lru_cache(maxsize=1)
def default_corpus() -> Corpus:
    return Corpus()
