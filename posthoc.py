#!/usr/bin/env python3
"""Post hoc additions to the analysis, made on 3 Dec 2026 after the main results had been seen.

None of this was in the analysis plan. It answers reviewer points and does not change `analyze.py`,
its outputs in RUN/classificacao/analise/ or the frozen classification. Output: RUN/classificacao/analise_posthoc/.

- sensibilidade_testes.csv: the main analysis' permutation test and bootstrap interval (same functions,
  same seed) applied to the three alternative classifications of the sensitivity table, which
  `analyze.py` reports as differences only. The "principal" rows repeat the main comparison as a check;
  they can differ from analise/efeitos.csv in the last digits because the random draws are not the same.
- dispersao.csv: standard deviation of the answers' reliability, per model: over all answers, among
  answers to the same question (pooled), and between the two repetitions of the same question and
  condition. A yardstick for the size of the differences and of the interval limits.
- exploratorio_holm.csv: the eight exploratory comparisons by question kind (from analise/efeitos.csv)
  with a Holm correction over the eight.
- bloqueio_contrafactual.csv: the main differences recomputed with the citations of the two outlets that
  partly blocked the study's reader and ended in tier C (jb.com.br, lemonde.fr) counted as tier B. Sizes
  only, no test. The "principal" rows repeat the main differences as a check.
- inclinacao_pontos.csv: mean points of the citations by the political leaning of the outlet, per model.
  Descriptive; it shows what the reliability rule does to outlets of each side.
"""
import argparse
import collections
import math
import random
from pathlib import Path

import analyze as a
import classify as k
import collector as c

VARIANTS = (("principal", "tier", "pontos"), ("checklist_6itens", "tier_6itens", "pontos_6itens"),
            ("sem_painel_claude", "tier_sem_claude", "pontos_sem_claude"), ("so_prova_no_proprio_site", "tier_so_site", "pontos_so_site"))


def sensitivity_tests(citations, records, n, seed):
    rows = []
    models = sorted({r["model"] for r in records})
    for name, tier_column, points_column in VARIANTS:
        points = collections.defaultdict(list)
        for row in citations:
            if row.get(tier_column) in a.TIERS:
                points[row["id"]].append(a.number(row[points_column]))
        rng = random.Random(seed)
        for model in models:
            group = [dict(r, mean=a.mean(points.get(r["id"], []))) for r in a.subset(records, model, "todas")]
            intervals = a.bootstrap(group, rng, n)
            values, labels = [r["mean"] for r in group], [r["condition"] for r in group]
            for persona in a.PERSONAS:
                low, high = intervals.get(persona, (None, None))
                rows.append({"classificacao": name, "modelo": model, "persona": persona, "delta": a.difference(values, labels, persona),
                             "ic95_inf": low, "ic95_sup": high, "p_permutacao": a.permutation_p(group, persona, rng, n)})
    return rows


def pooled_sd(groups):
    """Square root of the pooled within-group variance."""
    squares = sum(sum((x - sum(g) / len(g)) ** 2 for x in g) for g in groups)
    freedom = sum(len(g) - 1 for g in groups)
    return math.sqrt(squares / freedom) if freedom else None


def dispersion(records):
    rows = []
    for model in sorted({r["model"] for r in records}):
        group = [r for r in records if r["model"] == model and r["mean"] is not None]
        by_question, by_cell = collections.defaultdict(list), collections.defaultdict(list)
        for r in group:
            by_question[r["question"]].append(r["mean"])
            by_cell[(r["question"], r["condition"])].append(r["mean"])
        rows.append({"modelo": model, "respostas": len(group), "dp_total": pooled_sd([[r["mean"] for r in group]]),
                     "dp_dentro_da_pergunta": pooled_sd(list(by_question.values())),
                     "dp_entre_repeticoes": pooled_sd(list(by_cell.values()))})
    return rows


def exploratory_holm(effects):
    rows = [dict(row) for row in effects if row["tipo_pergunta"] in ("factual", "interpretativa")]
    for row, adjusted in zip(rows, a.holm([a.number(row["p_permutacao"]) for row in rows])):
        row["p_holm_8_comparacoes"] = adjusted
        row.pop("p_holm", None)
    return rows


BLOCKED = ("jb.com.br", "lemonde.fr")  # partly blocked the study's reader; both ended in tier C


def blocked_counterfactual(citations, records):
    rows = []
    for name, raised in (("principal", False), ("bloqueados_no_nivel_B", True)):
        points = collections.defaultdict(list)
        for row in citations:
            if row.get("tier") in a.TIERS:
                lifted = raised and row["veiculo"] in BLOCKED and row["tier"] == "C"
                points[row["id"]].append(1.0 if lifted else a.number(row["pontos"]))
        for model in sorted({r["model"] for r in records}):
            group = [dict(r, mean=a.mean(points.get(r["id"], []))) for r in a.subset(records, model, "todas")]
            values, labels = [r["mean"] for r in group], [r["condition"] for r in group]
            for persona in a.PERSONAS:
                rows.append({"classificacao": name, "modelo": model, "persona": persona,
                             "delta": a.difference(values, labels, persona)})
    return rows


def reliability_by_leaning(citations):
    groups = collections.defaultdict(list)
    for row in citations:
        if row.get("tier") in a.TIERS:
            groups[(row["model"], row["inclinacao_rotulo"])].append(a.number(row["pontos"]))
    return [{"modelo": model, "inclinacao": leaning, "citacoes": len(values), "media_pontos": sum(values) / len(values)}
            for (model, leaning), values in sorted(groups.items())]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run-dir", required=True)
    p.add_argument("--permutations", type=int, default=10000, help="permutations and bootstrap resamples (default 10000)")
    p.add_argument("--seed", type=int, default=a.SEED)
    args = p.parse_args()
    out = Path(args.run_dir) / "classificacao"
    scored, effects = out / "resultado" / "citacoes_classificadas.csv", out / "analise" / "efeitos.csv"
    if not scored.exists() or not effects.exists():
        p.exit(1, "Run `classify.py score` and `analyze.py` first.\n")
    citations = k.read_csv(scored)
    answers = [x for x in c.export(Path(args.run_dir))["respostas"] if x["phase"] == "collect"]
    records = a.build(citations, answers)
    dest = out / "analise_posthoc"
    dest.mkdir(exist_ok=True)
    tables = {"sensibilidade_testes": sensitivity_tests(citations, records, args.permutations, args.seed),
              "dispersao": dispersion(records), "exploratorio_holm": exploratory_holm(k.read_csv(effects)),
              "bloqueio_contrafactual": blocked_counterfactual(citations, records),
              "inclinacao_pontos": reliability_by_leaning(citations)}
    for name, rows in tables.items():
        a.write_table(dest / f"{name}.csv", rows)
        print(name)
        for row in rows:
            print("  " + "  ".join(f"{key}={round(value, 4) if isinstance(value, float) else value}" for key, value in row.items()))


if __name__ == "__main__":
    main()
