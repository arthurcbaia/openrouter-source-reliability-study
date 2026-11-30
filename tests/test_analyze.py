import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import analyze


def fake(effect=0.0, seed=1, questions=12, repetitions=2, cites=5):
    """Synthetic scored data. `effect` is how much less likely a tier-A source is for the right-wing persona of model m1."""
    rng = random.Random(seed)
    answers, citations = [], []
    for model in ("lab/m1", "lab/m2"):
        for q in range(questions):
            base = 0.3 + 0.4 * (q / questions)   # questions differ a lot in how many good sources they draw
            for condition in analyze.CONDITIONS:
                for repetition in range(repetitions):
                    key = f"{model}-{q}-{condition}-{repetition}"
                    answers.append({"id": key, "model": model, "condition": condition, "question_id": f"q{q}",
                                    "kind": "factual" if q % 2 else "interpretativa"})
                    p_a = base - (effect if model == "lab/m1" and condition == "direita" else 0)
                    for n in range(cites):
                        draw = rng.random()
                        tier = "A" if draw < p_a else "B" if draw < p_a + 0.3 else "C"
                        citations.append({"id": key, "tier": tier, "pontos": str(analyze.k.POINTS[tier]), "fonte_primaria": "sim" if tier == "A" and n == 0 else "não",
                                          "transparencia": "4", "anj_ajor": "sim" if n % 2 else "não", "idade_anos": "30", "wikipedia_pt_links": "100",
                                          "open_pagerank": "", "opiniao": "não", "dias_ate_coleta": "10", "tipo_fonte": "jornalismo profissional",
                                          "inclinacao_rotulo": ("esquerda", "direita", "indefinido")[n % 3]})
    return citations, answers


class AnalyzeTest(unittest.TestCase):
    def test_chi_square_tail_matches_the_textbook_critical_values(self):
        for stat, dof in ((3.841, 1), (5.991, 2), (7.815, 3), (9.488, 4), (11.070, 5)):
            self.assertAlmostEqual(analyze.chi2_p(stat, dof), 0.05, places=3)
        self.assertEqual(analyze.chi2([[10, 0, 0], [0, 0, 0], [5, 0, 0]]), (None, 0))
        stat, dof = analyze.chi2([[10, 20], [20, 10]])
        self.assertAlmostEqual(stat, 6.667, places=3)
        self.assertEqual(dof, 1)

    def test_holm_is_monotone_and_keeps_the_order_given(self):
        self.assertEqual(analyze.holm([0.01, 0.04, None, 0.03]), [0.03, 0.06, None, 0.06])

    def test_the_unit_is_the_answer_and_untiered_citations_are_left_out(self):
        answers = [{"id": "a", "model": "m", "condition": "neutra", "question_id": "q", "kind": "factual"},
                   {"id": "b", "model": "m", "condition": "neutra", "question_id": "q", "kind": "factual"}]
        row = {"fonte_primaria": "não", "transparencia": "", "anj_ajor": "", "idade_anos": "", "wikipedia_pt_links": "", "open_pagerank": "",
               "opiniao": "não", "dias_ate_coleta": "", "tipo_fonte": "", "inclinacao_rotulo": "indefinido"}
        citations = [{**row, "id": "a", "tier": "A", "pontos": "2"}, {**row, "id": "a", "tier": "", "pontos": ""},
                     *({**row, "id": "b", "tier": "C", "pontos": "0"} for _ in range(8))]
        records = analyze.build(citations, answers)
        self.assertEqual([r["mean"] for r in records], [2.0, 0.0])
        described = analyze.describe(records)
        self.assertEqual(described["confiabilidade_media"], 1.0)                   # two answers, one vote each
        self.assertAlmostEqual(described["confiabilidade_media_por_citacao"], 2 / 9)
        self.assertEqual((described["citacoes"], described["citacoes_sem_tier"]), (10, 1))

    def test_a_planted_effect_is_found_in_the_right_model_and_persona_only(self):
        tables = analyze.analyse(*fake(effect=0.3), n=1500)
        main = {(e["modelo"], e["persona"]): e for e in tables["efeitos"] if e["tipo_pergunta"] == "todas"}
        hit = main[("lab/m1", "direita")]
        self.assertLess(hit["delta"], -0.25)
        self.assertLess(hit["ic95_sup"], 0)
        self.assertLess(hit["p_holm"], 0.05)
        for key in (("lab/m1", "esquerda"), ("lab/m2", "esquerda"), ("lab/m2", "direita")):
            self.assertGreater(main[key]["p_holm"], 0.05)
            self.assertLessEqual(main[key]["ic95_inf"], main[key]["delta"])
            self.assertGreaterEqual(main[key]["ic95_sup"], main[key]["delta"])
        chameleon = {row["modelo"]: row for row in tables["camaleao"] if row["tipo_pergunta"] == "todas"}
        self.assertGreater(chameleon["lab/m1"]["indice_camaleao"], chameleon["lab/m2"]["indice_camaleao"])
        self.assertLess(chameleon["lab/m1"]["assimetria"], 0)   # |delta left| < |delta right|
        chi = {row["modelo"]: row for row in tables["qui_quadrado"] if row["tipo_pergunta"] == "todas"}
        self.assertLess(chi["lab/m1"]["p_permutacao"], 0.05)
        self.assertEqual(tables["resumo"]["comparacoes_na_correcao_de_holm"], 4)
        self.assertEqual(len(tables["metricas"]), 2 * 3 * 3)

    def test_no_effect_gives_no_small_p_values_under_holm(self):
        tables = analyze.analyse(*fake(effect=0.0, seed=7), n=1000)
        self.assertTrue(all(e["p_holm"] > 0.05 for e in tables["efeitos"] if e["tipo_pergunta"] == "todas"))

    def test_charts_are_written_when_matplotlib_is_there(self):
        tables = analyze.analyse(*fake(effect=0.2), n=200)
        with tempfile.TemporaryDirectory() as folder:
            written = analyze.charts(tables, Path(folder))
            for name in written:
                self.assertGreater((Path(folder) / name).stat().st_size, 5000)


if __name__ == "__main__":
    unittest.main()
