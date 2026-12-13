# dkactuary-mcp

**Dansk** · [English](#english)

En **MCP-server** til dansk forsikrings- og erstatningsret og aktuarberegninger. Den kan bruges fra Claude Code, Claude Desktop, Cursor, VS Code, LM Studio, Codex og alle andre MCP-klienter.

> **Bemærk:** Værktøjerne er beslutningsstøtte og ikke juridisk rådgivning. Lovteksterne er konsoliderede
> kopier hentet fra retsinformation.dk på den dato, der står ved hver kilde (`kilder`-værktøjet). De opdateres ikke af sig selv.
> Er en lov ændret efter den seneste lovbekendtgørelse, får hvert resultat fra den lov en `advarsel`.

## Indhold

| Værktøj | Hvad det gør |
|---|---|
| `soeg_lovgivning` | Søgning (BM25 med dansk stemming) i 1.449 paragraffer fra erstatningsansvarsloven, forsikringsaftaleloven, lov om finansiel virksomhed, færdselslovens kap. 16, arbejdsskadesikringsloven, renteloven, forældelsesloven, offererstatningsloven, klage- og erstatningsloven, lov om forsikringsformidling og udvalgte bekendtgørelser. |
| `hent_paragraf` | Én paragraf, fx `{"lov": "EAL", "paragraf": "14 a"}`. |
| `hent_tekst` | Et søgeresultat efter id, med nabo-paragraffer. |
| `kilder` | Kildeliste: lovbekendtgørelse, hentedato, link og senere ændringslove. |
| `eal_satser` | De officielle EAL-beløb for et år (2008–2027) fra justitsministerens årlige reguleringsbekendtgørelser. |
| `eal_svie_smerte` | EAL § 3. |
| `eal_varigt_men` | EAL § 4 med aldersnedsættelse. |
| `eal_erhvervsevnetab` | EAL §§ 5–9: årsløn reguleret efter § 15, stk. 3, maksimum, aldersnedsættelse; § 8 for børn under 15. |
| `eal_forsoergertab` | EAL §§ 12–14 a: ægtefælle/samlever (30 %, minimum, § 13, stk. 2), overgangsbeløb og børn. |
| `present_value`, `annuity`, `life_insurance_pv`, `life_annuity_pv`, `life_cashflow_projection` | Nutidsværdi, annuiteter, livsforsikring. |
| `chain_ladder`, `bornhuetter_ferguson` | Hensættelser fra kumulative trekanter (paid/incurred). |
| `portfolio_metrics`, `combined_ratio`, `earned_exposure`, `credibility_estimate`, `xl_layer_recovery` | Frekvens, skadeprocent, combined ratio, optjent eksponering, credibility, XL-lag. |
| `poisson_glm`, `gamma_severity_glm` | Frekvens- og skadestørrelses-GLM. |

Alle beregninger bruger `Decimal`. EAL-værktøjerne returnerer beregningstrin, forudsætninger og hjemmel
(fx `eal:§4`, som kan slås op med `hent_tekst`). Beløbene følger det tidspunkt, hvor kravet kunne kræves betalt
(`forfaldsdato`, EAL § 15, stk. 3, og § 16, stk. 1).

### Forudsætninger i EAL-værktøjerne

Her er loven ikke entydig. Valgene står i hvert resultat og kan ændres:

- Den regulerede årsløn (§ 15, stk. 3, 2. pkt.) afrundes til nærmeste 500 kr. efter reglerne i stk. 1 (`afrund_aarsloen=false` slår det fra).
- Maksimum efter § 6, stk. 2, anvendes før aldersnedsættelsen efter § 9.
- Ved forsørgertab anvendes aldersnedsættelsen efter § 13, stk. 2, også på minimumsbeløbet.
- Børneerstatning efter § 14: brugeren oplyser det månedlige bidrag. Værktøjet tæller hele måneder frem til barnets 18. år (kan ændres med `til_alder`).

Ikke med (endnu): skøn over årsløn efter § 7, stk. 2, fradrag, renter efter rentelovens § 5, arbejdsskadeerstatning
efter ASL og retspraksis.

## Installation

Python 3.11+ og ingen afhængigheder. Serveren laver ingen netværkskald og skriver ingen filer.

Med [uv](https://docs.astral.sh/uv/), fx i Claude Code:

```bash
claude mcp add dkactuary -- uvx --from git+https://github.com/kasperlaessoe/dkactuary-mcp dkactuary-mcp
```

Andre klienter: `"command": "uvx", "args": ["--from", "git+https://github.com/kasperlaessoe/dkactuary-mcp", "dkactuary-mcp"]`.
Uden uv: klon repoet og brug `"command": "python3", "args": ["-m", "dkactuary"], "env": {"PYTHONPATH": "/sti/dkactuary-mcp/src"}`.
Tjek installationen med `dkactuary-mcp doctor`.

## Opdatering af data

```bash
python3 scripts/build_corpus.py      # henter lovene fra retsinformation.dk og bygger korpus + sources.json
python3 scripts/build_eal_satser.py  # henter alle reguleringsbekendtgørelser og bygger EAL-tabellen
python3 -m unittest discover -s tests
```

De rå XML-filer gemmes i `data/raw/` sammen med sha256 og hentedato, så hver ændring kan følges i git.

## Køreplan

- EU-laget: Solvens II-direktivet (2009/138/EF) og forordning (EU) 2015/35 på dansk fra EUR-Lex.
- EIOPA's risikofri rentekurver: Smith-Wilson-ekstrapolation (EIOPA-BoS-24-310) som beregningsværktøj.
- Renter efter rentelovens § 5, arbejdsskade (ASL) og kapitaliseringsfaktorer.
- Afgørelser fra Erstatningsnævnet / Ankestyrelsen.

## Oprindelse og licens

dkactuary-mcp er en videreudvikling af [afsharid/turkactuary-mcp](https://github.com/afsharid/turkactuary-mcp)
(Apache-2.0), en MCP-server for tyrkisk forsikringsret. Den generiske aktuarmodul (`aktuar.py`) og stdio-protokollen
stammer derfra og er oversat og tilpasset. Korpus, EAL-beregninger og søgning er nyskrevne. Se `NOTICE`.

- Kode: Apache-2.0 (`LICENSE`).
- Lovtekster og bekendtgørelser: Love, bekendtgørelser og domme er ikke omfattet af ophavsret (ophavsretslovens § 9). Kilde: retsinformation.dk.

---

## English

An **MCP server** for Danish insurance and damages law plus actuarial calculators.

- **Law search** over 1,449 paragraphs of consolidated Danish acts and executive orders from retsinformation.dk:
  the Liability for Damages Act (erstatningsansvarsloven, EAL), the Insurance Contracts Act, the Financial Business
  Act, the damages chapter of the Road Traffic Act, the Workers' Compensation Act, interest, limitation and others.
  BM25 with a Danish Snowball stemmer; lookup by § number; a warning when later amending acts exist.
- **EAL calculators** for pain and suffering, permanent injury, loss of earning capacity and loss of provider, using
  the official yearly amounts (2008–2027) parsed from the Justice Ministry's regulation orders, with steps,
  assumptions and the § references they rest on.
- **Generic actuarial tools** (chain ladder, Bornhuetter-Ferguson, GLMs, annuities, XL layers, credibility), in exact
  `Decimal` arithmetic.

Stdlib-only Python 3.11+, no network access at runtime. Derived from
[afsharid/turkactuary-mcp](https://github.com/afsharid/turkactuary-mcp) (Apache-2.0). Decision support, not legal advice.
