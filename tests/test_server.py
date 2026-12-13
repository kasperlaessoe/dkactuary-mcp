"""Corpus, stemmer and MCP protocol tests, including a real stdio round trip."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from dkactuary.corpus import default_corpus, tokens
from dkactuary.errors import InputError
from dkactuary.server import Server
from dkactuary.stemmer import stem

SRC = Path(__file__).resolve().parent.parent / "src"


class Stemmer(unittest.TestCase):
    def test_snowball_examples(self):
        for word, expected in {"erstatningen": "erstatning", "forsikringsselskaber": "forsikringsselskab",
                               "indtagelse": "indtag", "indtager": "indtag", "indtagende": "indtag",
                               "oplysningerne": "oplysning", "lovligt": "lov"}.items():
            self.assertEqual(stem(word), expected, word)

    def test_inflections_meet(self):
        self.assertEqual(tokens("erhvervsevnetabet"), tokens("erhvervsevnetab"))
        self.assertEqual(tokens("Forsikringsselskaberne"), tokens("forsikringsselskab"))


class CorpusTest(unittest.TestCase):
    c = default_corpus()

    def test_sources_loaded(self):
        for key in ("eal", "fal", "fil", "faerdselsloven", "asl", "renteloven"):
            self.assertIn(key, self.c.sources)
        self.assertGreater(len(self.c.chunks), 1000)

    def test_paragraph_lookup(self):
        r = self.c.paragraph("EAL", "14 a")
        self.assertEqual(r[0]["id"], "eal:§14a")
        self.assertIn("overgangsbeløb", r[0]["tekst"])
        self.assertEqual(self.c.paragraph("erstatningsansvarsloven", "§ 4")[0]["id"], "eal:§4")

    def test_traffic_act_only_damages_chapter(self):
        self.assertEqual(self.c.paragraph("færdselsloven", 101)[0]["id"], "faerdselsloven:§101")
        with self.assertRaises(InputError):
            self.c.paragraph("færdselsloven", 4)

    def test_search_finds_the_rule(self):
        self.assertEqual(self.c.search("godtgørelse for varigt mén nedsættes alder", 1)[0]["id"], "eal:§4")
        self.assertEqual(self.c.search("renter ved forsinket betaling referencesats", 1, "renteloven")[0]["id"],
                         "renteloven:§5")

    def test_amendment_warning(self):
        r = self.c.paragraph("FAL", 20)[0]
        self.assertIn("advarsel", r)

    def test_neighbours(self):
        r = self.c.get("eal:§4", 1)
        self.assertEqual([n["id"] for n in r["naboer"]], ["eal:§3", "eal:§5"])

    def test_bad_input(self):
        with self.assertRaises(InputError):
            self.c.search("", 5)
        with self.assertRaises(InputError):
            self.c.paragraph("ukendt lov", 1)


class Protocol(unittest.TestCase):
    def call(self, s, name, args):
        return s.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                         "params": {"name": name, "arguments": args}})["result"]

    def test_tools_list(self):
        s = Server()
        names = [t["name"] for t in s.tools()]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("soeg_lovgivning", names)
        self.assertIn("eal_erhvervsevnetab", names)
        self.assertIn("chain_ladder", names)
        for t in s.tools():
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertFalse(t["inputSchema"].get("additionalProperties", False))

    def test_errors_are_tool_errors(self):
        r = self.call(Server(), "eal_varigt_men", {"mengrad": 10})
        self.assertTrue(r["isError"])
        r = self.call(Server(), "eal_varigt_men", {"mengrad": 10, "alder": 30, "nope": 1})
        self.assertTrue(r["isError"])

    def test_structured_content(self):
        s = Server()
        s.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        r = self.call(s, "eal_svie_smerte", {"sygedage": 10, "forfaldsdato": "2026-03-01"})
        self.assertEqual(r["structuredContent"]["godtgoerelse"], "2500.00")
        self.assertEqual(json.loads(r["content"][0]["text"]), r["structuredContent"])

    def test_unknown_method_and_notification(self):
        s = Server()
        self.assertEqual(s.handle({"jsonrpc": "2.0", "id": 1, "method": "nope"})["error"]["code"], -32601)
        self.assertIsNone(s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_stdio_round_trip(self):
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "hent_paragraf", "arguments": {"lov": "EAL", "paragraf": 3}}}]
        env = {**os.environ, "PYTHONPATH": str(SRC)}
        out = subprocess.run([sys.executable, "-m", "dkactuary"], input="\n".join(map(json.dumps, lines)) + "\nnot json\n",
                             capture_output=True, text=True, env=env, timeout=60, check=True).stdout.splitlines()
        replies = [json.loads(x) for x in out]
        self.assertEqual([r.get("id") for r in replies], [1, 2, None])
        self.assertIn("svie og smerte", replies[1]["result"]["content"][0]["text"])
        self.assertEqual(replies[2]["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
