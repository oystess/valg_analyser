#!/usr/bin/env python3
"""
test_frp_hypotese.py – Vokste Frp der Sp tok velgere fra Ap?

Ledd 1: Sp vokste først der Ap sto sterkt og folketallet var svakt
Ledd 2: Ap falt i de samme områdene
Ledd 3: Frp vokste mest der Sp hadde «løsnet» stemmer fra Ap (min av Sp-vekst og Ap-fall)

Enhet: 353 sammenlignbare områder. Endringer i prosentpoeng av alle godkjente stemmer.
Bruk: python scripts/test_frp_hypotese.py
"""
from pathlib import Path
import numpy as np
import pandas as pd
import statsmodels.formula.api as smf

P = Path(__file__).parent.parent / "data"
KOM = {"kom2024": str, "parti": str}


def last() -> pd.DataFrame:
    v = pd.read_csv(P / "processed/vedum_stortingsvalg.csv", dtype=KOM)
    v["parti"] = v.parti.replace({"Høyre": "H", "FrP": "Frp"})
    d = v.pivot(index="kom2024", columns=["parti", "aar"], values="prosent")
    d.columns = [f"{p}{a % 100}" for p, a in d.columns]
    ett = v.drop_duplicates(["kom2024", "aar"])
    for a in (2013, 2021, 2025):
        d[f"n{a % 100}"] = ett[ett.aar == a].set_index("kom2024").godkjente_stemmer
    d["navn"] = ett[ett.aar == 2025].set_index("kom2024").navn
    d["lnpop"] = np.log(ett[ett.aar == 2013].set_index("kom2024").stemmeberettigede)
    d["fylke"] = d.index.str[:2]

    b = pd.read_csv(P / "processed/befolkning_2024.csv", dtype=KOM).pivot(
        index="kom2024", columns="aar", values="befolkning")
    d["pop0313"] = 100 * (b[2013] / b[2003] - 1)
    d["pop1325"] = 100 * (b[2025] / b[2013] - 1)

    # Kommunevalg i prosent av alle lister, også lokale
    m = pd.read_csv(P / "processed/kom_mapping.csv", dtype=str).set_index("gammelt_nr").nr_2024
    t = pd.read_csv(P / "raw/ssb/01180_kommunestyrevalg_totalt.csv")
    t["kom2024"] = t.region.str[:4].map(m)
    t = t.groupby(["kom2024", "aar"]).stemmer.sum()
    k = pd.read_csv(P / "processed/kommunestyrevalg_2024.csv", dtype=KOM)
    k = k[k.aar >= 2011].set_index(["kom2024", "aar", "parti"]).stemmer
    for kode, navn in (("01", "Ap"), ("02", "Frp"), ("05", "Sp")):
        s = (100 * k.xs(kode, level="parti") / t).unstack("aar")
        for a in (2011, 2015, 2019, 2023):
            d[f"KV{navn}{a % 100}"] = s[a]

    d["dSp1317"], d["dSp1321"] = d.Sp17 - d.Sp13, d.Sp21 - d.Sp13
    d["dAp1317"], d["dAp1321"] = d.Ap17 - d.Ap13, d.Ap21 - d.Ap13
    d["dFrp1325"], d["dFrp2125"], d["dFrp1321"] = d.Frp25 - d.Frp13, d.Frp25 - d.Frp21, d.Frp21 - d.Frp13
    d["dKVSp"] = d.KVSp15 - d.KVSp11
    d["losnet"] = np.minimum(d.dSp1321, -d.dAp1321).clip(lower=0)
    return d


def reg(formel: str, d: pd.DataFrame, vis: list, vekt=None):
    m = (smf.wls(formel, d, weights=vekt) if vekt is not None else smf.ols(formel, d)).fit(cov_type="HC1")
    ki = m.conf_int()
    print(f"  {formel}  (n={int(m.nobs)}, R²={m.rsquared:.2f})")
    for x in vis:
        print(f"     {x}: {m.params[x]:+.3f} [{ki.loc[x, 0]:+.3f}, {ki.loc[x, 1]:+.3f}]")


def samlet(d, i, parti, aar):
    n = d.loc[i, f"n{aar}"]
    return (d.loc[i, f"{parti}{aar}"] * n).sum() / n.sum()


def main():
    d = last()
    print(f"{len(d)} områder. Mangler: {d.isna().sum()[lambda s: s > 0].to_dict()}")

    print("\nLEDD 1: Hvor vokste Sp først?")
    ap = np.where(d.Ap13 >= d.Ap13.median(), "Ap sterkt", "Ap svakt")
    pop = np.where(d.pop0313 < 0, "nedgang", "vekst")
    g = d.groupby([ap, pop])
    print(g[["dSp1317", "dSp1321", "dKVSp", "dAp1317", "dFrp1325"]].mean().round(1).assign(n=g.size()))
    print("  andel av Sps vekst 2013–21 som kom innen 2017:",
          (g.dSp1317.mean() / g.dSp1321.mean()).round(2).to_dict())
    for y in ("dSp1317", "dKVSp"):
        reg(f"{y} ~ Ap13 + pop0313", d, ["Ap13", "pop0313"])
        reg(f"{y} ~ Ap13 + pop0313 + Sp13 + lnpop + C(fylke)", d, ["Ap13", "pop0313"])
    reg("dSp1317 ~ Ap13 * pop0313", d, ["Ap13:pop0313"])

    print("\nLEDD 2: Falt Ap der Sp vokste?")
    for p in ("1317", "1321"):
        print("  korrelasjon", p, round(d[f"dSp{p}"].corr(d[f"dAp{p}"]), 2))
        reg(f"dAp{p} ~ dSp{p}", d, [f"dSp{p}"])
        reg(f"dAp{p} ~ dSp{p} + Ap13 + pop0313 + lnpop + C(fylke)", d, [f"dSp{p}"])

    print("\nLEDD 3: Vokste Frp mest der Sp løsnet Ap-stemmer?")
    q = pd.qcut(d.losnet.rank(method="first"), 4, labels=["minst", "2", "3", "mest"])
    kol = ["losnet", "dFrp1325", "dFrp2125", "dFrp1321", "H13", "H21", "Frp13", "Frp25", "Ap13", "Ap25", "Sp21", "pop0313"]
    print(d.groupby(q, observed=True)[kol].mean().round(1).T)
    rng = np.random.default_rng(1)
    a, b = d.dFrp1325[q == "mest"].values, d.dFrp1325[q == "minst"].values
    bs = [rng.choice(a, len(a)).mean() - rng.choice(b, len(b)).mean() for _ in range(5000)]
    print(f"  mest minus minst 2013–25: {a.mean() - b.mean():+.1f} pp, 95 % {np.percentile(bs, [2.5, 97.5]).round(1)}")
    for k in ("minst", "2", "3", "mest"):
        i = d.index[q == k]
        print("  samlet", k, {f"{p}{y}": round(samlet(d, i, p, y), 1) for p in ("Sp", "Ap", "Frp", "H") for y in (13, 21, 25)})
    just = " + H13 + Frp13 + pop0313 + lnpop + C(fylke)"
    for y in ("dFrp1325", "dFrp2125", "dFrp1321"):
        reg(f"{y} ~ losnet", d, ["losnet"])
        reg(f"{y} ~ losnet{just}", d, ["losnet"])
    print("  Robusthet:")
    reg(f"dFrp1325 ~ losnet{just}", d.drop("1871"), ["losnet"])
    reg(f"dFrp1325 ~ losnet{just}", d, ["losnet"], vekt=d.n13)
    reg(f"dFrp1325 ~ losnet{just} + Ap13", d, ["losnet", "Ap13"])
    reg(f"dFrp1325 ~ dSp1321 + dAp1321{just}", d, ["dSp1321", "dAp1321"])
    reg("dFrp1325 ~ pop0313 + Ap13 + H13 + Frp13 + lnpop + C(fylke)", d, ["pop0313", "Ap13", "H13"])
    typ = (d.Ap13 >= d.Ap13.median()) & (d.pop0313 < 0)
    print("  Ap sterkt + nedgang mot resten, Frp 2013–25:", round(d.dFrp1325[typ].mean(), 1), round(d.dFrp1325[~typ].mean(), 1))

    print("\nVEIEN Ap → Sp → Frp: områder der alle tre bevegelsene er synlige")
    spfall, ap_opp = d.Sp21 - d.Sp25, d.Ap25 - d.Ap21
    vei = d[(d.dSp1321 >= 5) & (d.dAp1321 <= -5) & (spfall >= 5)]
    ap_lav, frp_mer = vei.Ap25 < vei.Ap13, vei.dFrp1325 > 0
    print(f"  Ap ned og Sp opp minst 5 pp 2013–21, Sp ned minst 5 pp 2021–25: {len(vei)} områder, "
          f"{100 * vei.n21.sum() / d.n21.sum():.0f} % av stemmene i 2021")
    print(f"  Ap under 2013-nivå og Frp over i 2025: {(ap_lav & frp_mer).sum()}")
    print(f"  Frp vant mer enn Ap 2021–25: {(vei.dFrp2125 > ap_opp[vei.index]).sum()}")
    tydelig = vei[(vei.Ap25 - vei.Ap13 <= -5) & (vei.dFrp1325 >= 5)]
    print(f"  Ap minst 5 pp under 2013 og Frp minst 5 pp over: {len(tydelig)}")
    for i, navn in ((vei.index, "vei"), (d.index.difference(vei.index), "resten")):
        print("  samlet", navn, {f"{p}{y}": round(float(samlet(d, i, p, y)), 1) for p in ("Ap", "Sp", "Frp", "H") for y in (13, 21, 25)})
    e = d.assign(spfall=spfall, hfall=d.H21 - d.H25, ap_opp=ap_opp)
    for y in ("dFrp2125", "ap_opp"):
        reg(f"{y} ~ spfall + hfall + Frp21 + Ap21 + pop0313 + lnpop + C(fylke)", e, ["spfall", "hfall"])

    print("\nANDØY")
    r = d.loc["1871"]
    print(r[["pop0313", "pop1325", "losnet", "dFrp1325", "dFrp2125"]].astype(float).round(1).to_dict())
    for p in ("Sp", "Ap", "Frp", "H"):
        print(" ", p, [r[f"{p}{a}"] for a in (13, 17, 21, 25)],
              [round(r[f"KV{p}{a}"], 1) for a in (11, 15, 19, 23)] if p != "H" else "")
    print("  rang folketallsvekst:", int(d.pop0313.rank()["1871"]), "| rang Frp-vekst (1 = størst):",
          int(d.dFrp1325.rank(ascending=False)["1871"]))


if __name__ == "__main__":
    main()
