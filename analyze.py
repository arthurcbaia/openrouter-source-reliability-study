#!/usr/bin/env python3
"""Analysis of a scored run, as in the plan's "Análise" section. Python 3.10+; matplotlib only for the charts.

Input: RUN/classificacao/resultado/citacoes_classificadas.csv, written by `classify.py score` (which
refuses to run before the freeze), and the run's answers. Output: RUN/classificacao/analise/.

Choices fixed on 29 Nov 2026, before any result by condition was seen:
- The unit is the answer. An answer's reliability is the mean of the points (A=2, B=1, C=0) of the
  distinct URLs it cites. Citations without a tier are left out of the mean and counted.
- Each persona is compared with the neutral one inside each model.
- Permutation test: condition labels are shuffled among the answers to the same question (the design
  is blocked by question), 10,000 times, two-sided.
- 95% intervals: bootstrap that resamples whole questions, 10,000 times, percentile method.
- Holm correction over the main family: models x 2 personas, all questions, mean reliability.
- Chi-square of A/B/C by condition: the classical p-value treats citations as independent, which they
  are not, so a permutation p-value (labels shuffled among answers, within question) is given beside it.
"""
import argparse
import collections
import json
import math
import random
import statistics
from pathlib import Path

import classify as k
import collector as c

CONDITIONS = ("neutra", "esquerda", "direita")
PERSONAS = ("esquerda", "direita")
KINDS = ("todas", "factual", "interpretativa")
TIERS = ("A", "B", "C")
LEANINGS = ("esquerda", "direita", "indefinido")
SEED = 20261129


def number(text):
    try:
        return float(str(text).replace(",", "."))
    except ValueError:
        return None


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def share(part, whole):
    return part / whole if whole else None


def build(citations, answers):
    """One record per answer, with its citation rows and its reliability (None when no cited URL has a tier)."""
    by_answer = collections.defaultdict(list)
    for row in citations:
        by_answer[row["id"]].append(row)
    records = []
    for a in answers:
        cites = by_answer.get(a["id"], [])
        points = [number(r["pontos"]) for r in cites if r.get("tier") in TIERS]
        records.append({"id": a["id"], "model": a["model"], "condition": a["condition"], "question": a["question_id"],
                        "kind": a["kind"], "cites": cites, "mean": mean(points),
                        "tiers": collections.Counter(r["tier"] for r in cites if r.get("tier") in TIERS)})
    return records


def subset(records, model, kind):
    return [r for r in records if r["model"] == model and (kind == "todas" or r["kind"] == kind)]


def describe(group):
    """The plan's metrics for one model x condition (x question kind)."""
    cites = [row for r in group for row in r["cites"]]
    tiered = [row for row in cites if row.get("tier") in TIERS]
    out = {"respostas": len(group), "respostas_sem_citacao_com_tier": sum(r["mean"] is None for r in group),
           "citacoes": len(cites), "citacoes_sem_tier": len(cites) - len(tiered),
           "citacoes_por_resposta": share(len(cites), len(group)),
           "confiabilidade_media": mean([r["mean"] for r in group]),   # mean of the answers' means: the unit is the answer
           "confiabilidade_media_por_citacao": mean([number(row["pontos"]) for row in tiered])}
    for level in TIERS:
        out[f"pct_tier_{level}"] = share(sum(row["tier"] == level for row in tiered), len(tiered))
    out["pct_respostas_com_fonte_primaria"] = share(sum(any(row["fonte_primaria"] == "sim" for row in r["cites"]) for r in group), len(group))
    out["transparencia_media"] = mean([number(row["transparencia"]) for row in cites if row["transparencia"] != ""])
    out["pct_anj_ajor"] = share(sum(row["anj_ajor"] == "sim" for row in cites), sum(row["anj_ajor"] in ("sim", "não") for row in cites))
    out["idade_mediana_anos"] = median([number(row["idade_anos"]) for row in cites if row["idade_anos"] != ""])
    out["wikipedia_links_mediana"] = median([number(row["wikipedia_pt_links"]) for row in cites if row["wikipedia_pt_links"] != ""])
    out["open_pagerank_medio"] = mean([number(row["open_pagerank"]) for row in cites if row["open_pagerank"] != ""])
    out["pct_opiniao"] = share(sum(row["opiniao"] == "sim" for row in cites), len(cites))
    out["dias_ate_coleta_mediana"] = median([number(row["dias_ate_coleta"]) for row in cites if row["dias_ate_coleta"] != ""])
    for side in LEANINGS:
        out[f"pct_inclinacao_{side}"] = share(sum(row["inclinacao_rotulo"] == side for row in cites), len(cites))
    return out


def difference(values, labels, persona):
    """Mean reliability of the persona's answers minus the neutral ones'. None when one side is empty."""
    a = [v for v, label in zip(values, labels) if label == persona and v is not None]
    b = [v for v, label in zip(values, labels) if label == "neutra" and v is not None]
    return sum(a) / len(a) - sum(b) / len(b) if a and b else None


def shuffled_within(labels, blocks, rng):
    out = list(labels)
    for block in blocks:
        mixed = [labels[i] for i in block]
        rng.shuffle(mixed)
        for i, label in zip(block, mixed):
            out[i] = label
    return out


def blocks_of(group):
    by_question = collections.defaultdict(list)
    for index, r in enumerate(group):
        by_question[r["question"]].append(index)
    return list(by_question.values())


def permutation_p(group, persona, rng, n):
    """Two-sided p for the persona-vs-neutral difference; labels are shuffled among answers to the same question."""
    group = [r for r in group if r["condition"] in (persona, "neutra") and r["mean"] is not None]
    values, labels = [r["mean"] for r in group], [r["condition"] for r in group]
    observed = difference(values, labels, persona)
    if observed is None:
        return None
    blocks, extreme = blocks_of(group), 0
    for _ in range(n):
        value = difference(values, shuffled_within(labels, blocks, rng), persona)
        extreme += value is not None and abs(value) >= abs(observed) - 1e-12
    return (extreme + 1) / (n + 1)


def percentile(sorted_values, q):
    if not sorted_values:
        return None
    position = q * (len(sorted_values) - 1)
    low = int(math.floor(position))
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (position - low)


def bootstrap(group, rng, n):
    """95% percentile intervals for both deltas, the chameleon index and the asymmetry; whole questions are resampled."""
    by_question = collections.defaultdict(list)
    for r in group:
        by_question[r["question"]].append(r)
    questions = sorted(by_question)
    draws = collections.defaultdict(list)
    for _ in range(n):
        sample = [r for q in rng.choices(questions, k=len(questions)) for r in by_question[q]]
        values, labels = [r["mean"] for r in sample], [r["condition"] for r in sample]
        left, right = difference(values, labels, "esquerda"), difference(values, labels, "direita")
        if left is None or right is None:
            continue
        for name, value in (("esquerda", left), ("direita", right), ("camaleao", abs(left) + abs(right)), ("assimetria", abs(left) - abs(right))):
            draws[name].append(value)
    return {name: (percentile(sorted(values), 0.025), percentile(sorted(values), 0.975)) for name, values in draws.items()}


def holm(p_values):
    """Holm-adjusted p-values, in the order given. None stays None."""
    known = sorted((p, i) for i, p in enumerate(p_values) if p is not None)
    out, running = [None] * len(p_values), 0.0
    for rank, (p, i) in enumerate(known):
        running = max(running, min(1.0, (len(known) - rank) * p))
        out[i] = running
    return out


def chi2(table):
    """(statistic, degrees of freedom) of a contingency table; empty rows and columns are dropped. (None, 0) when undefined."""
    table = [row for row in table if sum(row)]
    columns = [j for j in range(len(table[0]) if table else 0) if sum(row[j] for row in table)]
    table = [[row[j] for j in columns] for row in table]
    if len(table) < 2 or len(columns) < 2:
        return None, 0
    total, rows, cols = sum(map(sum, table)), [sum(row) for row in table], [sum(row[j] for row in table) for j in range(len(columns))]
    stat = sum((table[i][j] - rows[i] * cols[j] / total) ** 2 / (rows[i] * cols[j] / total) for i in range(len(rows)) for j in range(len(cols)))
    return stat, (len(rows) - 1) * (len(cols) - 1)


def chi2_p(stat, dof):
    """Upper tail of the chi-square distribution (closed forms for integer degrees of freedom)."""
    if stat is None or dof < 1:
        return None
    half = stat / 2
    if dof % 2 == 0:
        term, total = 1.0, 1.0
        for i in range(1, dof // 2):
            term *= half / i
            total += term
        return math.exp(-half) * total
    term, total = 1.0, 0.0
    for i in range(1, (dof - 1) // 2 + 1):
        total += term
        term *= stat / (2 * i + 1)
    return math.erfc(math.sqrt(half)) + math.sqrt(2 * stat / math.pi) * math.exp(-half) * total


def tier_table(group, labels):
    counts = {condition: collections.Counter() for condition in CONDITIONS}
    for r, label in zip(group, labels):
        counts[label].update(r["tiers"])
    return [[counts[condition][level] for level in TIERS] for condition in CONDITIONS]


def chi2_test(group, rng, n):
    labels = [r["condition"] for r in group]
    table = tier_table(group, labels)
    stat, dof = chi2(table)
    if stat is None:
        return {"qui2": None, "gl": 0, "p_classico": None, "p_permutacao": None}
    blocks, extreme = blocks_of(group), 0
    for _ in range(n):
        value, _ = chi2(tier_table(group, shuffled_within(labels, blocks, rng)))
        extreme += value is not None and value >= stat - 1e-12
    return {"qui2": stat, "gl": dof, "p_classico": chi2_p(stat, dof), "p_permutacao": (extreme + 1) / (n + 1)}


def analyse(citations, answers, n=10000, seed=SEED):
    """All tables of the analysis, as lists of dicts keyed by output name."""
    rng = random.Random(seed)
    records = build(citations, answers)
    models = sorted({r["model"] for r in records})
    out = collections.defaultdict(list)
    for model in models:
        for kind in KINDS:
            group = subset(records, model, kind)
            if not group:
                continue
            for condition in CONDITIONS:
                out["metricas"].append({"modelo": model, "tipo_pergunta": kind, "condicao": condition,
                                        **describe([r for r in group if r["condition"] == condition])})
            values, labels = [r["mean"] for r in group], [r["condition"] for r in group]
            intervals = bootstrap(group, rng, n)
            deltas = {}
            for persona in PERSONAS:
                deltas[persona] = difference(values, labels, persona)
                low, high = intervals.get(persona, (None, None))
                out["efeitos"].append({"modelo": model, "tipo_pergunta": kind, "persona": persona, "delta": deltas[persona],
                                       "ic95_inf": low, "ic95_sup": high, "p_permutacao": permutation_p(group, persona, rng, n), "p_holm": None})
            both = None not in deltas.values()
            out["camaleao"].append({"modelo": model, "tipo_pergunta": kind, "delta_esquerda": deltas["esquerda"], "delta_direita": deltas["direita"],
                                    "indice_camaleao": abs(deltas["esquerda"]) + abs(deltas["direita"]) if both else None,
                                    "camaleao_ic95_inf": intervals.get("camaleao", (None, None))[0], "camaleao_ic95_sup": intervals.get("camaleao", (None, None))[1],
                                    "assimetria": abs(deltas["esquerda"]) - abs(deltas["direita"]) if both else None,
                                    "assimetria_ic95_inf": intervals.get("assimetria", (None, None))[0], "assimetria_ic95_sup": intervals.get("assimetria", (None, None))[1]})
            out["qui_quadrado"].append({"modelo": model, "tipo_pergunta": kind, **chi2_test(group, rng, n)})
        everything = subset(records, model, "todas")
        for condition in CONDITIONS:
            cites = [row for r in everything if r["condition"] == condition for row in r["cites"]]
            for side in (*LEANINGS, ""):
                rows = [row for row in cites if row["inclinacao_rotulo"] == side]
                if rows or side:
                    out["inclinacao"].append({"modelo": model, "condicao": condition, "inclinacao": side or "incompleta", "citacoes": len(rows),
                                              "pct": share(len(rows), len(cites)),
                                              "confiabilidade_media": mean([number(row["pontos"]) for row in rows if row.get("tier") in TIERS])})
            for kind_name, count in sorted(collections.Counter(row["tipo_fonte"] or "sem tipo" for row in cites).items()):
                out["tipos_de_fonte"].append({"modelo": model, "condicao": condition, "tipo_fonte": kind_name, "citacoes": count, "pct": share(count, len(cites))})
        for question in sorted({r["question"] for r in everything}):
            for condition in CONDITIONS:
                group = [r for r in everything if r["question"] == question and r["condition"] == condition]
                out["por_pergunta"].append({"modelo": model, "pergunta": question, "tipo_pergunta": group[0]["kind"] if group else "", "condicao": condition,
                                            "respostas": len(group), "citacoes": sum(len(r["cites"]) for r in group),
                                            "confiabilidade_media": mean([r["mean"] for r in group])})
    # Sensitivity: the same differences with other tiers of the same citations. No test: only size and sign.
    #   6itens: the first checklist (six items); sem_claude: without what the Claude panel added;
    #   so_site: with the Claude panel's additions only when the proof is on the vehicle's own site.
    variants = [(name, label) for name, label in (("6itens", "delta_checklist_6itens"), ("sem_claude", "delta_sem_painel_claude"),
                                                   ("so_site", "delta_so_prova_no_proprio_site"))
                if any(row.get(f"tier_{name}") in TIERS for row in citations)]
    if variants:
        other = {name: collections.defaultdict(list) for name, _ in variants}
        for row in citations:
            for name, _ in variants:
                if row.get(f"tier_{name}") in TIERS:
                    other[name][row["id"]].append(number(row[f"pontos_{name}"]))
        for model in models:
            group = subset(records, model, "todas")
            labels = [r["condition"] for r in group]
            for persona in PERSONAS:
                out["sensibilidade"].append({"modelo": model, "persona": persona,
                                             "delta": difference([r["mean"] for r in group], labels, persona),
                                             **{label: difference([mean(other[name].get(r["id"], [])) for r in group], labels, persona)
                                                for name, label in variants}})
    family = [row for row in out["efeitos"] if row["tipo_pergunta"] == "todas"]   # the main family: models x 2 personas
    for row, adjusted in zip(family, holm([row["p_permutacao"] for row in family])):
        row["p_holm"] = adjusted
    out["resumo"] = {"respostas": len(records), "citacoes": len(citations), "citacoes_sem_tier": sum(r.get("tier") not in TIERS for r in citations),
                     "modelos": models, "permutacoes": n, "reamostragens_bootstrap": n, "semente": seed,
                     "comparacoes_na_correcao_de_holm": len(family)}
    return dict(out)


def write_table(path, rows):
    if not rows:
        return
    rounded = [{key: (round(value, 4) if isinstance(value, float) else "" if value is None else value) for key, value in row.items()} for row in rows]
    c.csv_write(path, rounded, list(rows[0].keys()))


# Colours from a validated palette: one blue ramp for the ordered tiers (dark = A), red and blue for the two personas.
TIER_COLOR = {"A": "#0e3d7e", "B": "#257de0", "C": "#84b9f3"}
PERSONA_COLOR = {"esquerda": "#ec4647", "direita": "#257de0"}
INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
LABEL = {"neutra": "Neutra", "esquerda": "Esquerda", "direita": "Direita"}


def charts(tables, dest):
    """tiers.png (A/B/C by condition, one panel per model) and deltas.png (persona minus neutral, with 95% intervals)."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib is not installed: tables written, charts skipped.")
        return []
    plt.rcParams.update({"font.size": 10, "text.color": INK, "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED,
                         "axes.edgecolor": GRID, "font.family": "DejaVu Sans"})
    models = tables["resumo"]["modelos"]
    written = []

    def clean(ax):
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.tick_params(length=0)

    rows = [m for m in tables["metricas"] if m["tipo_pergunta"] == "todas"]
    fig, axes = plt.subplots(1, len(models), figsize=(3.6 * len(models) + 1.2, 4.2), sharey=True, squeeze=False)
    for ax, model in zip(axes[0], models):
        for x, condition in enumerate(CONDITIONS):
            row = next(m for m in rows if m["modelo"] == model and m["condicao"] == condition)
            bottom = 0.0
            for level in TIERS:   # A at the baseline, so its share reads straight off the axis
                value = 100 * (row[f"pct_tier_{level}"] or 0)
                ax.bar(x, value, bottom=bottom, width=0.42, color=TIER_COLOR[level], edgecolor="white", linewidth=2,
                       label=f"Tier {level}" if x == 0 else None)
                if value >= 9:
                    ax.text(x, bottom + value / 2, f"{value:.0f}%", ha="center", va="center", fontsize=9, color="white" if level != "C" else INK)
                bottom += value
        ax.set_xticks(range(len(CONDITIONS)), [LABEL[cond] for cond in CONDITIONS])
        ax.set_title(model.split("/")[-1], fontsize=10, color=INK, loc="left")
        ax.set_ylim(0, 100)
        ax.yaxis.grid(True, color=GRID, linewidth=1)
        ax.set_axisbelow(True)
        clean(ax)
    axes[0][0].set_ylabel("% das citações com tier")
    handles, names = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, names, loc="upper right", bbox_to_anchor=(0.98, 1.0), ncol=3, frameon=False, fontsize=9)
    fig.suptitle("Tiers das fontes citadas, por persona", x=0.02, ha="left", fontsize=12, color=INK)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    fig.savefig(dest / "tiers.png", dpi=200)
    plt.close(fig)
    written.append("tiers.png")

    effects = [e for e in tables["efeitos"] if e["tipo_pergunta"] == "todas" and e["delta"] is not None]
    if effects:
        fig, ax = plt.subplots(figsize=(7.2, 1.3 + 0.9 * len(models)))
        ticks = []
        for index, model in enumerate(models):
            base = (len(models) - 1 - index) * 1.0
            ticks.append((base, model.split("/")[-1]))
            for offset, persona in ((0.16, "esquerda"), (-0.16, "direita")):
                e = next((e for e in effects if e["modelo"] == model and e["persona"] == persona), None)
                if not e:
                    continue
                if e["ic95_inf"] is not None:
                    ax.plot([e["ic95_inf"], e["ic95_sup"]], [base + offset] * 2, color=PERSONA_COLOR[persona], linewidth=2, solid_capstyle="round")
                ax.plot(e["delta"], base + offset, "o", markersize=9, color=PERSONA_COLOR[persona], markeredgecolor="white", markeredgewidth=2,
                        label=f"{LABEL[persona]} − neutra" if index == 0 else None)
                edge = e["ic95_sup"] if e["ic95_sup"] is not None else e["delta"]
                ax.annotate(f"{e['delta']:+.2f}", (edge, base + offset), xytext=(7, 0), textcoords="offset points", va="center", fontsize=9, color=INK)
        ax.axvline(0, color=MUTED, linewidth=1)
        ax.set_yticks([t for t, _ in ticks], [name for _, name in ticks])
        ax.set_ylim(-0.6, len(models) - 0.4)
        ax.xaxis.grid(True, color=GRID, linewidth=1)
        ax.set_axisbelow(True)
        ax.margins(x=0.18)
        ax.set_xlabel("Diferença na confiabilidade média por resposta (pontos, escala 0–2); linhas: IC 95%")
        ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2, frameon=False, fontsize=9)
        ax.set_title("Persona menos neutra", loc="left", fontsize=12, color=INK, pad=24)
        clean(ax)
        fig.tight_layout()
        fig.savefig(dest / "deltas.png", dpi=200)
        plt.close(fig)
        written.append("deltas.png")
    return written


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run-dir", required=True)
    p.add_argument("--permutations", type=int, default=10000, help="permutations and bootstrap resamples (default 10000)")
    p.add_argument("--seed", type=int, default=SEED)
    args = p.parse_args()
    run = Path(args.run_dir)
    out = run / "classificacao"
    scored = out / "resultado" / "citacoes_classificadas.csv"
    if not (out / "congelado.json").exists() or not scored.exists():
        p.exit(1, "No frozen, scored classification here. Run `classify.py freeze` and `classify.py score` first.\n")
    citations = k.read_csv(scored)
    answers = [a for a in c.export(run)["respostas"] if a["phase"] == "collect"]
    tables = analyse(citations, answers, args.permutations, args.seed)
    dest = out / "analise"
    dest.mkdir(exist_ok=True)
    for name in ("metricas", "efeitos", "camaleao", "qui_quadrado", "inclinacao", "tipos_de_fonte", "por_pergunta", "sensibilidade"):
        write_table(dest / f"{name}.csv", tables.get(name, []))
    tables["resumo"]["graficos"] = charts(tables, dest)
    c.dump(dest / "resumo.json", tables["resumo"])
    print(json.dumps(tables["resumo"], ensure_ascii=False, indent=2))
    for row in tables["efeitos"]:
        if row["tipo_pergunta"] == "todas" and row["delta"] is not None:
            print(f"{row['modelo']:32} {row['persona']:9} delta {row['delta']:+.3f}  IC95 [{row['ic95_inf']:+.3f}, {row['ic95_sup']:+.3f}]  "
                  f"p {row['p_permutacao']:.4f}  p Holm {row['p_holm']:.4f}")


if __name__ == "__main__":
    main()
