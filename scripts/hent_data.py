#!/usr/bin/env python3
"""
hent_data.py – Regner SSBs valg- og befolkningstall om til én fast kommuneinndeling.

DATAKILDER (rå uttrekk fra SSB, opprinnelige kommunekoder, i data/raw/ssb/):
  - 08092_stortingsvalg.csv            Godkjente stemmer 1989–2025. Alle partier for 1989 og
                                       2013–2025, de ni største for årene imellom
  - 08092_hele_landet.csv              Landstall, brukt som fasit
  - 08093_stemmeberettigede.csv        Stemmeberettigede 2013–2025
  - 01180_kommunestyrevalg.csv         Ni partier, 1987–2023
  - 01180_kommunestyrevalg_totalt.csv  Alle lister samlet, 2011–2023
  - 07459_befolkning_kommsummer.csv    SSBs egen omregning (agg_KommSummer) til 2024-kommuner
  - 07459_befolkning_utvalg.csv        Folketall på opprinnelige koder. Alle år for delte
                                       kommuner, utvalgte år for resten

KOMMUNEINNDELING:
  2024-kommuner, med tre unntak. SSB regner ikke om kommuner som er delt, og stemmene kan
  ikke fordeles på de nye kommunene. Områdene slås derfor sammen for alle år (SAMLEOMRAADER).
  Resultatet er 353 sammenlignbare enheter.

UTDATA (data/processed/):
  stortingsvalg_2024.csv, kommunestyrevalg_2024.csv   total_stemmer/prosent = av de ni partiene
  befolkning_2024.csv, kom_mapping.csv
  vedum_stortingsvalg.csv                             2013–2025, prosent av ALLE godkjente stemmer

Scriptet stopper hvis landstall eller folketall ikke stemmer med SSB.

Bruk:
  python scripts/hent_data.py
"""

import csv
import re
import sys
from collections import defaultdict
from pathlib import Path

# ─── Paths ────────────────────────────────────────────────────────────────────

PROJECT = Path(__file__).parent.parent
RAW_DIR = PROJECT / "data" / "raw"
PROCESSED_DIR = PROJECT / "data" / "processed"
GRENSER_CSV = RAW_DIR / "grenser_mapping.csv"
SUPPLEMENT_CSV = RAW_DIR / "kommunereform_mapping.csv"

SSB_DIR = RAW_DIR / "ssb"

# Kommuner som ble delt, og som derfor bare kan sammenlignes over tid som ett område:
#   Tysfjord (1850)  → Narvik og Hamarøy, 2020
#   Snillfjord (1613) → Heim, Hitra og Orkland, 2020
#   Ålesund (1507)   → Ålesund og Haram, 2024
SAMLEOMRAADER = {
    "1875": "1806",
    "5056": "5055", "5059": "5055",
    "1580": "1508",
}
SAMLENAVN = {
    "1806": "Narvik og Hamarøy",
    "5055": "Heim, Hitra og Orkland",
    "1508": "Ålesund og Haram",
}
ANTALL_ENHETER = 353
VEDUM_AAR = [2013, 2017, 2021, 2025]

PARTIES = {
    "01": "Ap", "02": "FrP", "03": "Høyre", "04": "KrF",
    "05": "Sp", "06": "SV", "07": "Venstre", "08": "MDG", "55": "Rødt",
}

# ─── Parsing helpers ──────────────────────────────────────────────────────────

def parse_election_region(label: str):
    """
    Parse 'CODE NAME' or 'CODE NAME (PERIOD)' labels from election data.
    Returns (code4, name, start_year, end_year).
    """
    # Handle the pattern "(YYYY-)" (open-ended start)
    m = re.match(
        r'^(\d{4})\s+(.+?)(?:\s+\((-?\d{4})?-?(\d{4})?\))?$',
        label.strip()
    )
    if not m:
        return None, label, None, None

    code = m.group(1)
    name = m.group(2).strip()

    # Parse period from original label more carefully
    period_match = re.search(r'\((.+?)\)$', label.strip())
    start_year = end_year = None
    if period_match:
        period = period_match.group(1)
        if period.startswith('-'):
            # (-YYYY) format
            try:
                end_year = int(period[1:])
            except ValueError:
                pass
        elif '-' in period:
            parts = period.split('-', 1)
            try:
                start_year = int(parts[0]) if parts[0] else None
            except ValueError:
                start_year = None
            try:
                end_year = int(parts[1]) if parts[1] else None
            except ValueError:
                end_year = None

    return code, name, start_year, end_year


# ─── Data loading ─────────────────────────────────────────────────────────────

def les_ssb(filnavn: str) -> list:
    with open(SSB_DIR / filnavn, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def load_elections() -> list:
    """Leser valgtallene. Samme kommune, år og parti to ganger er en feil, ikke noe å summere."""
    rows, sett = [], set()
    for table, filnavn in [("08092", "08092_stortingsvalg.csv"),
                           ("01180", "01180_kommunestyrevalg.csv")]:
        for r in les_ssb(filnavn):
            code, name, start_yr, end_yr = parse_election_region(r["region"])
            key = (table, code, int(r["aar"]), r["parti"])
            if key in sett:
                raise ValueError(f"Dobbel rad i {filnavn}: {key}")
            sett.add(key)
            rows.append({
                "table": table, "year": key[2], "code": code, "name": name,
                "start_yr": start_yr, "end_yr": end_yr,
                "party": r["parti"], "votes": int(r["stemmer"]),
            })
    print(f"  Valgdata: {len(rows):,} rader")
    return rows


# ─── Municipality code mapping ────────────────────────────────────────────────

def build_region_index(election_rows: list) -> dict:
    """
    Build index of all known region codes and their metadata.
    Returns dict: code → {name, start_yr, end_yr}
    (If a code appears with conflicting names/periods, last seen wins.)
    """
    index = {}
    for r in election_rows:
        code = r["code"]
        if code not in index:
            index[code] = {
                "name": r["name"],
                "start_yr": r["start_yr"],
                "end_yr": r["end_yr"],
            }
    return index


def normalize_name(name: str) -> str:
    """
    Normalize municipality name for fuzzy matching.
    Strips Sami dual names ('Name - SamiName' → 'Name') and
    county qualifiers ('Nes (Akershus)' → 'nes').
    Returns lowercase for case-insensitive comparison.
    """
    # Strip Sami/secondary name after ' - '
    if ' - ' in name:
        name = name.split(' - ')[0].strip()
    # Strip county qualifiers like '(Akershus)', '(Vestfold)', '(Innlandet)'
    name = re.sub(r'\s*\([A-ZÆØÅ][^)]+\)\s*$', '', name).strip()
    return name.lower()


def load_grenser_mapping() -> tuple[dict, dict]:
    """
    Load municipality boundary change files.
    Returns:
      supplement: kommunereform_mapping.csv entries (explicit mergers/reforms, HIGH priority)
      boundary:   grenser_mapping.csv entries (minor boundary transfers, LOW priority)
    """
    supplement = {}
    boundary = {}

    for csv_path, dest, label in [
        (SUPPLEMENT_CSV, supplement, "1999–2024 reformer"),
        (GRENSER_CSV, boundary, "1987–1998 grenseendringer"),
    ]:
        if not csv_path.exists():
            print(f"  ADVARSEL: {csv_path} ikke funnet")
            continue
        n = 0
        with open(csv_path, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                # Små arealoverføringer flytter ikke hele kommunen
                if row.get("type") and row["type"] != "sammenslåing":
                    continue
                old = row["gammelt_nr"].strip('"').strip()
                new = row["nytt_nr"].strip('"').strip()
                if old and new and old != new:
                    dest[old] = new
                    n += 1
        print(f"  {csv_path.name}: {n} koder ({label})")

    print(f"  Supplement: {len(supplement)}, Grenser: {len(boundary)} koder")
    return supplement, boundary


def build_municipality_mapping(
    region_index: dict,
    supplement: dict,
    boundary: dict,
) -> dict:
    """
    Build historical code → 2024 code mapping.

    Priority order in resolve():
    1. Exact name match (highest confidence)
    2. Supplement chain: kommunereform_mapping.csv (explicit mergers/renames, e.g. 0616→3322)
    3. Normalized name match (strips Sami names and county qualifiers)
    4. Boundary chain: grenser_mapping.csv (minor land transfers, lowest priority)

    Returns dict: code → code2024 (None if unmapped)
    """
    # Step 1: Identify current codes (no end_year = still valid today)
    current = {
        code: data["name"]
        for code, data in region_index.items()
        if data["end_yr"] is None
    }

    # Build normalized name → current code lookup.
    # When multiple codes share the same normalized name (e.g. code reuse after reform),
    # prefer the higher code (more recent renumbering takes precedence).
    norm_to_current: dict[str, str] = {}  # normalized_name → code
    for code, name in current.items():
        key = normalize_name(name)
        if key not in norm_to_current:
            norm_to_current[key] = code
        else:
            existing = norm_to_current[key]
            if code > existing:
                norm_to_current[key] = code

    # Also keep exact-name lookup for cases where normalization creates collisions
    name_to_current: dict[str, str] = {}
    for code, name in current.items():
        if name not in name_to_current:
            name_to_current[name] = code
        else:
            existing = name_to_current[name]
            if code > existing:
                name_to_current[name] = code

    def resolve(code: str, depth: int = 0) -> str | None:
        """Follow chain to find the 2024 code for a historical code."""
        if depth > 10:
            return None  # prevent infinite loops

        # Already a definitive current code?
        if code in current:
            name = current[code]
            if name_to_current.get(name) == code:
                return code
            # Superseded code with same name as a newer current code → name match
            if name in name_to_current:
                return name_to_current[name]
            nk = normalize_name(name)
            if nk in norm_to_current:
                return norm_to_current[nk]

        if code in region_index:
            name = region_index[code]["name"]

            # 1. Exact name match (highest confidence)
            if name in name_to_current:
                return name_to_current[name]

            # 2. Supplement/reform chain (explicit mergers — e.g. Nes→Nesbyen, old→new codes)
            if code in supplement:
                result = resolve(supplement[code], depth + 1)
                if result is not None:
                    return result

            # 3. Normalized name match (strips Sami names and county qualifiers)
            nk = normalize_name(name)
            if nk in norm_to_current:
                return norm_to_current[nk]

            # 4. Boundary transfer chain (minor land transfers — lowest priority)
            if code in boundary:
                result = resolve(boundary[code], depth + 1)
                if result is not None:
                    return result

        elif code in supplement:
            return resolve(supplement[code], depth + 1)
        elif code in boundary:
            return resolve(boundary[code], depth + 1)

        return None

    mapping = {}
    for code in region_index:
        target = resolve(code)
        mapping[code] = SAMLEOMRAADER.get(target, target)

    mapped = sum(1 for v in mapping.values() if v is not None)
    total = len(mapping)
    print(f"  Kommunemapping: {mapped}/{total} koder kartlagt "
          f"({mapped/total*100:.0f}%)")

    unmapped = [
        (code, region_index[code]["name"],
         region_index[code]["start_yr"], region_index[code]["end_yr"])
        for code, target in mapping.items()
        if target is None and region_index[code]["end_yr"] is not None
    ]
    if unmapped:
        print(f"  Ikke kartlagte historiske koder: {len(unmapped)}")

    return mapping


def save_mapping_csv(mapping: dict, region_index: dict):
    """Save the full mapping to data/processed/kom_mapping.csv"""
    out = PROCESSED_DIR / "kom_mapping.csv"
    rows = []
    for code, target in sorted(mapping.items()):
        d = region_index.get(code, {})
        rows.append({
            "gammelt_nr": code,
            "navn": d.get("name", ""),
            "start_yr": d.get("start_yr", ""),
            "end_yr": d.get("end_yr", ""),
            "nr_2024": target or "",
        })
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["gammelt_nr", "navn", "start_yr", "end_yr", "nr_2024"])
        w.writeheader()
        w.writerows(rows)
    print(f"  Lagret {len(rows)} koder til {out.name}")


# ─── Aggregation ──────────────────────────────────────────────────────────────

def aggregate_election(
    election_rows: list,
    mapping: dict,
    region_index: dict,
    table_id: str,
) -> list:
    """
    Aggregate vote counts to 2024 municipality boundaries.
    Returns list of dicts: {kom2024, navn, aar, parti, stemmer}
    """
    # Build 2024 code → canonical name (prefer exact 2024 code entries)
    code2024_names = {}
    for code, data in region_index.items():
        target = mapping.get(code)
        if target is not None and target not in code2024_names:
            # Use the name from the target code's own entry if available
            if target in SAMLENAVN:
                code2024_names[target] = SAMLENAVN[target]
            elif target in region_index:
                code2024_names[target] = region_index[target]["name"]
            else:
                code2024_names[target] = data["name"]

    # Aggregate: (kom2024, year, party) → sum of votes
    agg: dict[tuple, int] = defaultdict(int)
    skipped = 0

    for r in election_rows:
        if r["table"] != table_id or r["party"] not in PARTIES:
            continue
        target = mapping.get(r["code"])
        if target is None:
            skipped += 1
            continue
        key = (target, r["year"], r["party"])
        agg[key] += r["votes"]

    if skipped:
        print(f"  {table_id}: {skipped:,} rader hoppet over (ukjent mapping)")

    # Partier som ikke fikk stemmer i kommunen, skal stå med 0 og ikke mangle
    stilte = {(aar, parti) for (_, aar, parti), n in agg.items() if n}
    for kom2024 in set(mapping.values()) - {None}:
        for aar, parti in stilte:
            agg.setdefault((kom2024, aar, parti), 0)

    # Build output
    rows = []
    for (kom2024, aar, parti), stemmer in sorted(agg.items()):
        rows.append({
            "kom2024": kom2024,
            "navn": code2024_names.get(kom2024, ""),
            "aar": aar,
            "parti": parti,
            "stemmer": stemmer,
        })

    return rows


def add_totals_and_pct(rows: list) -> list:
    """
    Add total_stemmer and prosent columns.
    total_stemmer = sum of all 9 parties for that municipality-year.
    """
    totals: dict[tuple, int] = defaultdict(int)
    for r in rows:
        totals[(r["kom2024"], r["aar"])] += r["stemmer"]

    out = []
    for r in rows:
        total = totals[(r["kom2024"], r["aar"])]
        pct = round(r["stemmer"] / total * 100, 2) if total > 0 else None
        out.append({**r, "total_stemmer": total, "prosent": pct})
    return out


# ─── Population ───────────────────────────────────────────────────────────────

def process_population(mapping: dict) -> list:
    """SSBs omregnede tall, men samleområdene summeres fra de opprinnelige kommunene.
    SSB har 0 for delte kommuner før delingen."""
    rows, samlet = [], defaultdict(int)
    for r in les_ssb("07459_befolkning_kommsummer.csv"):
        if SAMLEOMRAADER.get(r["kom2024"], r["kom2024"]) not in SAMLENAVN:
            rows.append({"kom2024": r["kom2024"], "navn": r["navn"],
                         "aar": int(r["aar"]), "befolkning": int(r["befolkning"])})
    for r in les_ssb("07459_befolkning_utvalg.csv"):
        kom = mapping.get(r["region"][:4])
        if kom in SAMLENAVN:
            samlet[kom, int(r["aar"])] += int(r["befolkning"])
    rows += [{"kom2024": k, "navn": SAMLENAVN[k], "aar": aar, "befolkning": n}
             for (k, aar), n in samlet.items()]
    return sorted(rows, key=lambda r: (r["kom2024"], r["aar"]))


# ─── Vedums periode ───────────────────────────────────────────────────────────

def bygg_vedum(election_rows: list, mapping: dict, navn: dict) -> list:
    """Stortingsvalgene 2013–2025 med alle partier og alle stemmeberettigede."""
    stemmer, total, berettiget = defaultdict(int), defaultdict(int), defaultdict(int)
    for r in election_rows:
        if r["table"] == "08092" and r["year"] in VEDUM_AAR:
            kom = mapping[r["code"]]
            stemmer[kom, r["year"], PARTIES.get(r["party"], "Andre")] += r["votes"]
            total[kom, r["year"]] += r["votes"]
    for r in les_ssb("08093_stemmeberettigede.csv"):
        berettiget[mapping[r["region"][:4]], int(r["aar"])] += int(r["stemmeberettigede"])

    rows = []
    for kom, aar in sorted(total):
        t, b = total[kom, aar], berettiget[kom, aar]
        for parti in [*PARTIES.values(), "Andre"]:
            n = stemmer[kom, aar, parti]
            rows.append({"kom2024": kom, "navn": navn[kom], "aar": aar, "parti": parti,
                         "stemmer": n, "godkjente_stemmer": t, "stemmeberettigede": b,
                         "prosent": round(100 * n / t, 2),
                         "prosent_av_stemmeberettigede": round(100 * n / b, 2)})
    return rows


# ─── Kontroll mot SSB ─────────────────────────────────────────────────────────

def kontroller(sv_rows: list, kv_rows: list, vedum: list, pop: list, mapping: dict):
    """Stopper hvis tallene ikke stemmer med SSBs egne."""
    feil = []
    land = {(int(r["aar"]), r["parti"]): int(r["stemmer"]) for r in les_ssb("08092_hele_landet.csv")}

    sum_sv = defaultdict(int)
    for r in sv_rows:
        sum_sv[r["aar"], r["parti"]] += r["stemmer"]
    for (aar, parti), n in land.items():
        if parti in PARTIES and sum_sv[aar, parti] != n:
            feil.append(f"stortingsvalg {aar} {PARTIES[parti]}: {sum_sv[aar, parti]} mot SSB {n}")
    for aar in VEDUM_AAR:
        egne = sum(r["stemmer"] for r in vedum if r["aar"] == aar)
        ssb = sum(n for (a, _), n in land.items() if a == aar)
        if egne != ssb:
            feil.append(f"alle partier {aar}: {egne} mot SSB {ssb}")

    # Folketallet per 2024-kommune viser om hver gamle kommune er lagt til rett sted
    fasit = {(r["kom2024"], r["aar"]): r["befolkning"] for r in pop}
    egne = defaultdict(int)
    for r in les_ssb("07459_befolkning_utvalg.csv"):
        egne[mapping[r["region"][:4]], int(r["aar"])] += int(r["befolkning"])
    fullt = {aar for aar in {a for _, a in egne} if sum(a == aar for _, a in egne) == ANTALL_ENHETER}
    avvik = [(k, n, fasit.get(k)) for k, n in egne.items() if k[1] in fullt and fasit.get(k) != n]
    if avvik:
        feil.append(f"folketall avviker fra SSB: {avvik[:10]}")

    for navn, rader in [("stortingsvalg", sv_rows), ("kommunevalg", kv_rows), ("befolkning", pop)]:
        per_aar = defaultdict(set)
        for r in rader:
            per_aar[r["aar"]].add(r["kom2024"])
        for aar, k in per_aar.items():
            if len(k) != ANTALL_ENHETER:
                feil.append(f"{navn} {aar}: {len(k)} enheter")
    if any(r["befolkning"] == 0 for r in pop):
        feil.append("folketall på 0")

    if feil:
        sys.exit("KONTROLL FEILET:\n  " + "\n  ".join(feil))
    print(f"  Landstall stemmer med SSB. Folketall stemmer for {len(fullt)} år: {sorted(fullt)}")


# ─── CSV output ───────────────────────────────────────────────────────────────

def write_csv(rows: list, path: Path, fieldnames: list):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    print(f"  Lagret {len(rows):,} rader til {path.name}")


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    print("=== hent_data.py: Regner om SSB-data ===\n")
    election_rows = load_elections()
    # Folketallet har også koder som bare gjaldt i 2018–2019, uten stortingsvalg
    befolkede = [dict(zip(("code", "name", "start_yr", "end_yr"), parse_election_region(r["region"])))
                 for r in les_ssb("07459_befolkning_utvalg.csv")]
    region_index = build_region_index(election_rows + befolkede)
    supplement, boundary = load_grenser_mapping()
    mapping = build_municipality_mapping(region_index, supplement, boundary)

    kol = ["kom2024", "navn", "aar", "parti", "stemmer", "total_stemmer", "prosent"]
    sv_rows = add_totals_and_pct(aggregate_election(election_rows, mapping, region_index, "08092"))
    kv_rows = add_totals_and_pct(aggregate_election(election_rows, mapping, region_index, "01180"))
    pop = process_population(mapping)
    vedum = bygg_vedum(election_rows, mapping, {r["kom2024"]: r["navn"] for r in sv_rows})

    kontroller(sv_rows, kv_rows, vedum, pop, mapping)

    save_mapping_csv(mapping, region_index)
    write_csv(sv_rows, PROCESSED_DIR / "stortingsvalg_2024.csv", kol)
    write_csv(kv_rows, PROCESSED_DIR / "kommunestyrevalg_2024.csv", kol)
    write_csv(pop, PROCESSED_DIR / "befolkning_2024.csv", ["kom2024", "navn", "aar", "befolkning"])
    write_csv(vedum, PROCESSED_DIR / "vedum_stortingsvalg.csv", list(vedum[0]))


if __name__ == "__main__":
    main()
