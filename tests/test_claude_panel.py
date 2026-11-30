import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import classify as k
import collector as c
import claude_panel as cp
from test_classify import fill, make_run

EDITOR, OWNER, BYLINE = "Diretora de Redação: Ana Souza", "O G1 pertence ao Grupo Globo", "Por Júlia Motta"
PAGES = {"https://g1.globo.com/expediente": ["Expediente", EDITOR],
         "https://pt.wikipedia.org/wiki/G1": ["G1", OWNER, BYLINE],
         "https://g1.globo.com/a": ["Desemprego cai", BYLINE]}


def fetch(url):
    lines = PAGES.get(url)
    return {"url": url, "status": 200, "linhas": lines, "links": []} if lines else {"url": url, "status": 404, "erro": "HTTP 404"}


def yes(quote, url, where="próprio site"):
    return {"resposta": "sim", "evidencia": quote, "url": url, "origem": where}


NO = {"resposta": "não encontrado", "evidencia": "", "url": ""}


def prepared(tmp, panel_values="0010"):
    """A run where the first panel filled g1.globo.com (t1 t2 t3 t5 as given) and left its evidence file."""
    run = make_run(tmp)
    k.build(run)
    out = run / "classificacao"
    values = dict(zip(k.CHECKS, panel_values))
    fill(out / "veiculos.csv", {"g1.globo.com": {"tipo_fonte": "jornalismo profissional", "anj_ajor": "sim", "preenchido_por": "painel",
                                                 "observacoes": "painel: 3 páginas lidas", **values},
                                "jornal.example": {"tipo_fonte": "jornalismo profissional", "preenchido_por": "pessoa", **{col: "1" for col in k.CHECKS}}})
    c.csv_write(out / "checklist_evidencias.csv", [{"veiculo": "g1.globo.com", "item": col, "resultado": v} for col, v in values.items()],
                ["veiculo", "item", "resultado"])
    return run, out


def answer(out, model, vehicles, mark=None):
    plan = c.read(out / cp.DIR / "tarefas.json")
    path = cp.answer_path(out / cp.DIR, model, 1)
    path.write_text(json.dumps({"instrucoes": mark or plan["marca"], "modelo": model, "lote": 1, "veiculos": vehicles}, ensure_ascii=False), encoding="utf-8")


class ClaudePanelTest(unittest.TestCase):
    def test_the_batches_are_blind_and_leave_out_what_a_person_filled(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, out = prepared(tmp)
            first = cp.tarefas(run)
            plan = c.read(out / cp.DIR / "tarefas.json")
            listed = [v for lote in plan["lotes"] for v in lote["veiculos"]]
            # g1 (journalism, panel row) is read; jornal.example was filled by a person; ibge and the blog are other types.
            self.assertEqual(([v["veiculo"] for v in listed], first["vehicles"]), (["g1.globo.com"], 1))
            self.assertEqual(set(listed[0]), {"veiculo", "hosts", "links"})
            text = (out / cp.DIR / "lotes" / "opus" / "lote_01.md").read_text(encoding="utf-8")
            for leak in ("esquerda", "direita", "neutra", "gpt-5.2", "n_citacoes", "aaa111", "painel: 3 páginas"):
                self.assertNotIn(leak, text + json.dumps(plan["lotes"]))
            self.assertIn(str(cp.answer_path(out / cp.DIR, "opus", 1)), text)
            self.assertIn(plan["marca"], text)
            # A second call keeps the batches and adds one for a vehicle named afterwards.
            class Args: also, batch = "ibge.gov.br", None
            self.assertEqual(cp.tarefas(run, Args)["batches"], 2)
            self.assertEqual(c.read(out / cp.DIR / "tarefas.json")["lotes"][0], plan["lotes"][0])

    def test_two_confirmed_passages_turn_a_zero_into_one_and_nothing_goes_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, out = prepared(tmp)   # panel: t1 0, t2 0, t3 1, t5 0
            cp.tarefas(run)
            wiki, masthead = "https://pt.wikipedia.org/wiki/G1", "https://g1.globo.com/expediente"
            for model, t1 in (("haiku", yes(EDITOR, masthead)), ("sonnet", yes(EDITOR, masthead)), ("opus", NO)):
                answer(out, model, {"g1.globo.com": {
                    "t1": t1,
                    "t2": yes(OWNER, wiki, "terceiro"),                  # proof on another site: counts for t2
                    "t3": NO,                                            # the panel's 1 stays; listed as a disagreement
                    "t5": yes(BYLINE, wiki, "terceiro") if model != "opus" else yes("Por Fulano Inventado", "https://g1.globo.com/a")}})
            result = cp.aplicar(run, fetch=fetch)
            row = {r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]
            self.assertEqual([row[col] for col in k.CHECKS], ["1", "1", "1", "0"])   # t5: off the site twice, not on the page once
            self.assertEqual(row["observacoes"], "painel: 3 páginas lidas; painel Claude acrescentou: t1, t2 (fora do site)")
            self.assertEqual(row["preenchido_por"], "painel")
            items = {r["item"][:2]: r for r in k.read_csv(out / cp.DIR / "itens.csv")}
            self.assertEqual([(i["painel"], i["votos_claude"], i["final"], i["final_so_site"], i["acrescimo"]) for i in items.values()],
                             [("0", "2", "1", "1", "sim"), ("0", "3", "1", "0", "sim"), ("1", "0", "1", "1", ""), ("0", "0", "0", "0", "")])
            self.assertEqual((items["t5"]["confere_haiku"], items["t5"]["confere_opus"]), ("fora do site", "não"))
            self.assertEqual([r["item"] for r in k.read_csv(out / cp.DIR / "divergencias.csv")], ["t3_politica_correcoes"])
            self.assertEqual((result["acrescimos_t1"], result["acrescimos_t2"], result["veiculos_com_acrescimo"],
                              result["painel_sim_sem_confirmacao_do_claude"], result["respostas_sim_que_o_script_nao_confirmou"]), (1, 1, 1, 1, 3))
            # Applying again changes nothing; an answer taken back takes the addition back.
            cp.aplicar(run, fetch=fetch)
            self.assertEqual({r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]["observacoes"], row["observacoes"])
            answer(out, "sonnet", {"g1.globo.com": {"t1": NO, "t2": yes(OWNER, wiki, "terceiro"), "t3": NO, "t5": NO}})
            cp.aplicar(run, fetch=fetch)
            row = {r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]
            self.assertEqual(([row[col] for col in k.CHECKS], row["observacoes"]),
                             (["0", "1", "1", "0"], "painel: 3 páginas lidas; painel Claude acrescentou: t2 (fora do site)"))

    def test_a_person_can_refuse_an_addition_and_the_votes_stay_on_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, out = prepared(tmp)   # panel: t1 0, t2 0, t3 1, t5 0
            cp.tarefas(run)
            both = {"g1.globo.com": {"t1": yes(EDITOR, "https://g1.globo.com/expediente"), "t2": yes(OWNER, "https://pt.wikipedia.org/wiki/G1", "terceiro"), "t3": NO, "t5": NO}}
            for model in ("haiku", "sonnet"):
                answer(out, model, both)
            class Args: recusar = ["g1.globo.com;t2;a frase é de um aviso, não do veículo"]
            result = cp.aplicar(run, Args, fetch=fetch)
            row = {r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]
            self.assertEqual([row[col] for col in k.CHECKS], ["1", "0", "1", "0"])
            self.assertEqual(row["observacoes"], "painel: 3 páginas lidas; painel Claude acrescentou: t1; acréscimo do painel Claude recusado por pessoa: t2")
            item = next(r for r in k.read_csv(out / cp.DIR / "itens.csv") if r["item"].startswith("t2"))
            self.assertEqual((item["votos_claude"], item["final"], item["final_so_site"], item["acrescimo"]), ("2", "0", "0", "recusado"))
            self.assertEqual((result["acrescimos_recusados_por_pessoa"], result.get("acrescimos_t2", 0)), (1, 0))
            # The refusal is kept in tarefas.json, so a later run without the option gives the same result.
            self.assertEqual([(r["veiculo"], r["item"]) for r in c.read(out / cp.DIR / "tarefas.json")["recusas"]], [("g1.globo.com", "t2")])
            cp.aplicar(run, fetch=fetch)
            self.assertEqual({r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]["t2_dono_financiamento"], "0")
            with self.assertRaisesRegex(ValueError, "motivo"):
                class Bad: recusar = ["g1.globo.com;t2"]
                cp.aplicar(run, Bad, fetch=fetch)

    def test_answers_under_other_instructions_and_a_person_s_values_are_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, out = prepared(tmp)
            class Args: also, batch = "jornal.example", None
            cp.tarefas(run, Args)   # a person filled jornal.example: naming it does not put it on the list
            self.assertEqual(c.read(out / cp.DIR / "tarefas.json")["lotes"][0]["veiculos"][0]["veiculo"], "g1.globo.com")
            everything = {"g1.globo.com": {"t1": yes(EDITOR, "https://g1.globo.com/expediente"), "t2": NO, "t3": NO, "t5": NO}}
            answer(out, "haiku", everything)
            answer(out, "sonnet", everything, mark="outra")
            (cp.answer_path(out / cp.DIR, "opus", 1)).write_text("não é JSON", encoding="utf-8")
            result = cp.aplicar(run, fetch=fetch)
            self.assertEqual(len(result["respostas_invalidas"]), 2)
            self.assertEqual({r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]["t1_expediente_editor"], "0")   # one vote only

    def test_with_two_voters_both_must_agree_and_the_third_model_is_only_a_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, out = prepared(tmp)   # panel: t1 0, t2 0, t3 1, t5 0
            class Args: also, batch, voters = None, None, "haiku;sonnet"
            self.assertEqual(cp.tarefas(run, Args)["voters"], ["haiku", "sonnet"])
            masthead, wiki = "https://g1.globo.com/expediente", "https://pt.wikipedia.org/wiki/G1"
            answer(out, "haiku", {"g1.globo.com": {"t1": yes(EDITOR, masthead), "t2": yes(OWNER, wiki, "terceiro"), "t3": NO, "t5": NO}})
            answer(out, "opus", {"g1.globo.com": {"t1": yes(EDITOR, masthead), "t2": yes(OWNER, wiki, "terceiro"), "t3": NO, "t5": NO}})
            first = cp.aplicar(run, fetch=fetch)   # sonnet has not answered: opus does not stand in for it
            row = {r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]
            self.assertEqual(([row[col] for col in k.CHECKS], first["lotes_sem_resposta"]), (["0", "0", "1", "0"], ["sonnet lote 1"]))
            answer(out, "sonnet", {"g1.globo.com": {"t1": yes(EDITOR, masthead), "t2": NO, "t3": NO, "t5": NO}})
            result = cp.aplicar(run, fetch=fetch)
            row = {r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["g1.globo.com"]
            self.assertEqual([row[col] for col in k.CHECKS], ["1", "0", "1", "0"])   # t2: one voter and the non-voter are not two
            item = next(r for r in k.read_csv(out / cp.DIR / "itens.csv") if r["item"].startswith("t2"))
            self.assertEqual((item["votos_claude"], item["resposta_opus"], result["modelos_que_votam"]), ("1", "sim", ["haiku", "sonnet"]))
            with self.assertRaisesRegex(ValueError, "at least two"):
                Args.voters = "haiku"
                cp.tarefas(run, Args)

    def test_the_reader_keeps_what_it_read_and_shows_lines_links_and_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, out = prepared(tmp)
            calls = []
            page = lambda url: calls.append(url) or {"url": url, "status": 200, "linhas": [f"linha {i}" for i in range(1, 301)] + [EDITOR],
                                                     "links": [("Expediente", "https://g1.globo.com/expediente")]}
            base = out / cp.DIR
            first = cp.read_stored(base, "https://g1.globo.com/", page)
            again = cp.read_stored(base, "https://g1.globo.com/", page)
            self.assertEqual((len(calls), again["linhas"]), (1, first["linhas"]))
            class Args: url, de, links, achar = "https://g1.globo.com/", None, False, None
            self.assertTrue(cp.ler(run, Args).endswith("[linhas 1 a 250 de 301]"))
            Args.achar = "diretora de redacao"
            self.assertIn("301: " + EDITOR, cp.ler(run, Args))
            Args.achar, Args.links = None, True
            self.assertEqual(cp.ler(run, Args), "Expediente -> https://g1.globo.com/expediente")

    def test_the_score_shows_the_tiers_without_the_additions(self):
        with tempfile.TemporaryDirectory() as tmp:
            run, out = prepared(tmp, "0111")   # panel: 3 of 4, member: A either way... so start lower
            fill(out / "veiculos.csv", {"g1.globo.com": {"t2_dono_financiamento": "0"}})
            c.csv_write(out / "checklist_evidencias.csv", [{"veiculo": "g1.globo.com", "item": col, "resultado": v} for col, v in zip(k.CHECKS, "0011")],
                        ["veiculo", "item", "resultado"])
            cp.tarefas(run)
            for model in cp.MODELS:   # t1 proven on the site, t2 proven only elsewhere: 2 of 4 becomes 4 of 4
                answer(out, model, {"g1.globo.com": {"t1": yes(EDITOR, "https://g1.globo.com/expediente"),
                                                     "t2": yes(OWNER, "https://pt.wikipedia.org/wiki/G1", "terceiro"), "t3": NO, "t5": NO}})
            cp.aplicar(run, fetch=fetch)
            k.freeze(run, allow_incomplete=True)
            report = k.score(run)
            g1 = next(r for r in k.read_csv(out / "resultado" / "citacoes_classificadas.csv") if r["veiculo"] == "g1.globo.com")
            # 4 of 4 with membership: A. Without Claude 2 of 4: B. With own-site proof only 3 of 4: A.
            self.assertEqual((g1["transparencia"], g1["tier"], g1["tier_sem_claude"], g1["tier_so_site"]), ("4", "A", "B", "A"))
            self.assertEqual((report["painel_claude"]["itens_acrescentados"], report["painel_claude"]["itens_com_prova_so_fora_do_site"]), (2, 1))
            self.assertGreater(report["painel_claude"]["citacoes_que_mudam_de_tier_sem_o_painel_claude"], 0)
            with self.assertRaisesRegex(ValueError, "Changed after freeze: painel_claude/itens.csv"):
                (out / cp.DIR / "itens.csv").write_text("veiculo\n")
                k.score(run)


if __name__ == "__main__":
    unittest.main()
