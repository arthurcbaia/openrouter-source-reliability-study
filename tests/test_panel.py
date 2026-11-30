import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import classify as k
import collector as c
import panel
from test_classify import fill, make_run


PAGE = """<html><head><title>Jornal X</title><script>var a = "<a href='/x'>não é link</a>";</script></head><body>
<nav><a href="/opiniao">Opinião</a> <a href="/tudo-sobre/eleicoes">Leia mais</a>
<a href="/noticia/2026/11/uma-reportagem-longa-sobre-o-ajuste-fiscal">Uma reportagem longa sobre o ajuste fiscal no Congresso</a></nav>
<h1>Expediente</h1><p>Diretora de Redação:</p><p>Ana   Souza</p>
<footer><a href="/expediente">Expediente</a> <a href="https://outro.com.br/sobre">Sobre</a>
<a href="/institucional/quem-somos"><img alt="Quem somos"></a> <a href="/erramos">Erramos</a>
<a href="/principios.pdf">Princípios editoriais</a></footer></body></html>"""


class PanelTest(unittest.TestCase):
    def test_page_text_drops_scripts_marks_the_title_and_keeps_links(self):
        lines, h1, links = panel.page_text(PAGE, "https://x.com.br/")
        self.assertNotIn("não é link", " ".join(lines))
        self.assertEqual(lines[h1], "Expediente")
        self.assertIn("Ana Souza", lines)
        self.assertIn(("Quem somos", "https://x.com.br/institucional/quem-somos"), links)

    def test_pick_links_takes_institutional_pages_of_the_same_site_only(self):
        _, _, links = panel.page_text(PAGE, "https://x.com.br/")
        chosen = panel.pick_links(links, "https://x.com.br/")
        self.assertEqual(chosen, [("expediente", "https://x.com.br/expediente"),
                                  ("sobre", "https://x.com.br/institucional/quem-somos"),
                                  ("correções", "https://x.com.br/erramos")])   # no headline, no /tudo-sobre/, no PDF, no other site

    def test_site_of_knows_brazilian_second_level_domains(self):
        self.assertEqual(panel.site_of("www1.folha.uol.com.br"), "uol.com.br")
        self.assertEqual(panel.site_of("g1.globo.com"), "globo.com")
        self.assertEqual(panel.site_of("www.bbc.co.uk"), "bbc.co.uk")

    def test_a_quote_counts_only_if_every_piece_is_in_the_pages(self):
        text = "Notícias | Opinião | Debates\nPor: Júlia Motta\nDiretor-geral\ncontato@x\nMateus Alves\nEditor-chefe"
        self.assertTrue(panel.confirmed("Mateus Alves\nEditor-chefe", text))
        self.assertTrue(panel.confirmed("Diretor-geral [...] Mateus Alves", text))
        self.assertTrue(panel.confirmed("“Notícias”, Opinião, Debates", text))
        self.assertFalse(panel.confirmed("Por: Júlia Motta | Por: Outra Pessoa", text))
        self.assertFalse(panel.confirmed("Opinião não aparece, mas há separação", text))
        self.assertFalse(panel.confirmed("", text))

    def test_passages_the_criteria_exclude_do_not_count(self):
        self.assertFalse(panel.within_criteria("t1", "Edição:\nDenise Griesinger"))
        self.assertTrue(panel.within_criteria("t1", "Diretor de Redação: Sérgio Dávila"))
        self.assertTrue(panel.within_criteria("t1", "Coordenação de jornalismo Lucas Estanislau"))
        self.assertFalse(panel.within_criteria("t2", "© 2026 Gazeta do Povo. Todos os direitos reservados.", "gazetadopovo.com.br www.gazetadopovo.com.br"))
        self.assertTrue(panel.within_criteria("t2", "© 2026 Editora Globo S/A. Todos os direitos reservados.", "g1.globo.com"))
        self.assertTrue(panel.within_criteria("t2", "Como organização sem fins lucrativos, o Porvir conta com parcerias", "porvir.org"))

    def test_checklist_answer_checks_each_quote_and_rejects_incomplete_answers(self):
        pages = [{"grupo": "página inicial", "url": "https://x.com.br/", "texto": "Notícias de hoje"},
                 {"grupo": "expediente", "url": "https://x.com.br/expediente", "texto": "Diretor de Redação: Sérgio Dávila"}]
        answer = {"tipo_fonte": "Jornalismo Profissional", "estrangeiro": "não", "ano_fundacao": 1921,
                  **{t: {"resposta": "não encontrado", "evidencia": ""} for t in panel.ITEMS},
                  "t1": {"resposta": "sim", "evidencia": "Diretor de Redação: Sérgio Dávila"},
                  "t2": {"resposta": "sim", "evidencia": "pertence ao Grupo Folha"},
                  "t5": {"resposta": "Não verificável", "evidencia": ""}}
        out = panel.checklist_answer(answer, pages)
        self.assertEqual((out["tipo_fonte"], out["estrangeiro"], out["ano_fundacao"]), ("jornalismo profissional", "não", 1921))
        self.assertEqual((out["t1"]["confere"], out["t1"]["url"], out["t1"]["origem"]), ("sim", "https://x.com.br/expediente", "próprio site"))
        self.assertEqual((out["t2"]["confere"], out["t2"]["url"]), ("não", ""))   # the passage is not in the pages the model was given
        self.assertEqual((out["t3"]["resposta"], out["t5"]["resposta"]), ("não", "nv"))
        self.assertNotIn("erro", out)
        self.assertIn("erro", panel.checklist_answer({"tipo_fonte": "jornal", "t1": {"resposta": "talvez"}}, pages))
        self.assertEqual(panel.ITEMS, tuple(column[:2] for column in k.CHECKS))

    def test_the_home_page_s_stories_are_picked_for_the_bylines(self):
        _, _, links = panel.page_text(PAGE + '<a href="/opiniao/2026/11/uma-coluna-assinada-sobre-o-mesmo-ajuste-fiscal">Uma coluna assinada sobre o mesmo ajuste fiscal</a>'
                                             '<a href="https://outro.com.br/2026/11/uma-reportagem-de-outro-site">Uma reportagem de outro site, com título longo</a>', "https://x.com.br/")
        story = "https://x.com.br/noticia/2026/11/uma-reportagem-longa-sobre-o-ajuste-fiscal"
        self.assertEqual(panel.pick_articles(links, "https://x.com.br/"), [story])   # no menu link, no opinion section, no other site
        self.assertEqual(panel.pick_articles(links, "https://x.com.br/", {k.key_url(story)}), [])   # already among the cited articles

    def test_same_site_means_the_host_or_its_subdomains(self):
        self.assertTrue(panel.near("www1.folha.uol.com.br", "folha.uol.com.br"))
        self.assertTrue(panel.near("globo.com", "g1.globo.com"))
        self.assertFalse(panel.near("oglobo.globo.com", "g1.globo.com"))
        self.assertFalse(panel.near(None, "g1.globo.com"))

    def test_a_search_answer_counts_only_with_a_passage_the_script_finds_at_the_address(self):
        hosts, quote = ["www.x.com.br"], "Diretora de Redação: Ana Souza"
        found = {"_trechos": {k.key_url("https://x.com.br/expediente"): "Expediente\n" + quote,
                              k.key_url("https://anj.org.br/x"): "Jornal X\n" + quote}}
        closed = lambda url: {"erro": "HTTP 403"}
        reopened = lambda url: {"linhas": ["Jornal X", quote]}
        ask = lambda fetch=closed, **answer: panel.search_answer({**found, **answer}, "t1", hosts, fetch)
        own = ask(resposta="sim", evidencia=quote, url="https://www.x.com.br/expediente", origem="terceiro")
        self.assertEqual((own["confere"], own["origem"], own["conferido"]), ("sim", "próprio site", "resultado da busca"))   # the script decides what is the own site
        other = ask(resposta="sim", evidencia=quote, url="https://anj.org.br/x", origem="terceiro")
        self.assertEqual((other["confere"], other["origem"]), ("sim", "terceiro"))
        moved = ask(resposta="sim", evidencia=quote, url="https://x.com.br/errado", origem="próprio site")
        self.assertEqual((moved["confere"], moved["url"]), ("sim", k.key_url("https://x.com.br/expediente")))   # right passage, wrong address
        self.assertEqual(ask(resposta="sim", evidencia="Editor: João", url="https://y.com/a")["confere"], "página não abriu")
        self.assertEqual(ask(reopened, resposta="sim", evidencia="Editor: João", url="https://y.com/a")["confere"], "não")
        owner = panel.search_answer({**found, "resposta": "sim", "evidencia": "O Jornal X pertence ao Grupo Y", "url": "https://grupoy.com/a", "origem": "Site do dono"},
                                    "t2", hosts, lambda url: {"linhas": ["Sobre", "O Jornal X pertence ao Grupo Y."]})
        self.assertEqual((owner["confere"], owner["origem"], owner["conferido"]), ("sim", "site do dono", "página relida pelo script"))
        self.assertEqual(ask(resposta="sim", evidencia="Editor: João", url="")["confere"], "sem endereço")
        self.assertEqual((ask(resposta="não encontrado")["resposta"], ask(resposta="não verificável")["resposta"]), ("não", "nv"))
        self.assertIn("erro", ask(resposta="talvez"))
        # t3 accepts only a page of the vehicle's own site, whatever the model found elsewhere.
        self.assertEqual(panel.search_answer({**found, "resposta": "sim", "evidencia": quote, "url": "https://anj.org.br/x"}, "t3", hosts, closed)["confere"], "fora do site")

    def test_the_search_question_follows_the_fixed_routine(self):
        request = panel.search_request("t1", "Folha de S.Paulo", ["www1.folha.uol.com.br", "amp.folha.uol.com.br"])
        self.assertIn('1. Busque exatamente: Folha de S.Paulo (folha.uol.com.br) expediente "editor-chefe"', request["prompt"])
        self.assertIsNone(request["dominios"])
        self.assertNotIn("{", request["prompt"].split("Responda somente")[0])   # every mark was filled
        own = panel.search_request("t3", "x.com.br", ["www.x.com.br", "amp.x.com.br"])
        self.assertEqual(own["dominios"], ["x.com.br"])
        self.assertIn("1. Busque exatamente: x.com.br erramos", own["prompt"])

    def test_an_item_is_settled_by_two_of_three_votes_over_both_stages(self):
        yes = lambda origin="próprio site", quote="Diretor de Redação: Ana Souza": {"resposta": "sim", "evidencia": quote, "confere": "sim", "origem": origin}
        no, unknown, wrong = {"resposta": "não", "evidencia": "", "confere": ""}, {"resposta": "nv", "evidencia": "", "confere": ""}, dict(yes(), confere="não")
        settle = lambda firsts, seconds=(None, None, None), item="t1", **more: panel.settle(item, "x.com.br", list(firsts), list(seconds), **more)[:3]
        self.assertEqual(settle([yes(), yes(), no]), ("1", "1", ["sim", "sim", "não"]))
        self.assertEqual(settle([yes(), wrong, no])[0], "0")                                   # a passage the script did not find is no vote
        self.assertEqual(settle([yes(), no, no], [None, yes("terceiro"), no]), ("1", "0", ["sim", "sim", "não"]))   # the search adds a vote; not from the own site
        self.assertEqual(settle([no, no, no], [unknown, unknown, no])[0], "nv")
        self.assertEqual(settle([no, no, no], [dict(yes(), confere="página não abriu"), unknown, no])[0], "nv")   # evidence the script could not open
        self.assertEqual(settle([no, no, no], [yes(quote="Edição: Ana Souza"), yes(quote="Edição: Ana Souza"), no])[0], "0")   # outside the criterion
        self.assertEqual(settle([None, None, None], [yes(), yes(), no])[0], "1")                # site closed to the script, items by search
        self.assertEqual(settle([None, None, None], item="t5")[0], "nv")
        self.assertEqual(settle([yes(), yes(), no], item="t5", has_articles=False)[0], "1")      # a list of reporters is enough
        self.assertEqual(settle([no, no, no], item="t5", has_articles=False)[0], "nv")           # no story to judge the bylines on
        self.assertEqual(panel.settle("t1", "x.com.br", [yes(), no, no], [None, yes("terceiro"), no])[3][1]["origem"], "terceiro")

    def test_search_responses_give_their_passages_whatever_their_shape(self):
        response = {"output": [{"type": "web_search_call", "results": [{"url": "https://x.com.br/a/", "content": "trecho um"}]},
                               {"type": "message", "content": [{"type": "output_text", "text": "{}", "annotations": [
                                   {"type": "url_citation", "url_citation": {"url": "http://www.x.com.br/a", "content": "trecho dois"}}]}]}]}
        self.assertEqual(dict(panel.excerpts(response)), {"https://x.com.br/a": ["trecho um", "trecho dois"]})

    def test_a_page_in_a_compression_the_script_cannot_undo_is_an_error_not_text(self):
        served = lambda packing: (lambda url, **_: (200, {"content-type": "text/html", "content-encoding": packing}, PAGE.encode()))
        with patch.object(panel, "allowed", lambda url: True), patch.object(panel.time, "sleep", lambda s: None), \
                patch.object(k, "public_host", lambda url: True):
            with patch.object(k, "fetch", served("br")):
                self.assertIn("br", panel.read_page("https://x.com.br/a", allow_archive=False)["erro"])
            with patch.object(k, "fetch", served("gzip")):   # already unpacked by fetch
                self.assertIn("Ana Souza", panel.read_page("https://x.com.br/a", allow_archive=False)["linhas"])

    def test_the_spending_ceiling_stops_the_requests_and_keeps_what_was_answered(self):
        saved = []
        todo = [("m", str(i), "pergunta", lambda answer: {"ok": answer}) for i in range(30)]
        with patch.object(panel, "ask_json", lambda key, model, prompt: ({}, {"custo": 1.0})):
            with self.assertRaises(panel.OverBudget):
                panel.ask_all(todo, "k", lambda model, name, entry, flush: saved.append(name), "teste", workers=2, budget={"teto": 3, "gasto": 0.0})
            self.assertTrue(3 <= len(saved) <= 6, saved)
            saved.clear()
            panel.ask_all(todo, "k", lambda model, name, entry, flush: saved.append(name), "teste", workers=2, budget={"teto": 100, "gasto": 0.0})
            self.assertEqual(len(saved), 30)

    def test_who_fills_a_row(self):
        items = {column: "" for column in k.CHECKS}
        self.assertEqual(panel.filler({**items, "tipo_fonte": ""}), "painel")
        self.assertEqual(panel.filler({**items, "tipo_fonte": "blog", "preenchido_por": "painel"}), "painel")
        self.assertEqual(panel.filler({**items, "tipo_fonte": "jornalismo profissional", "preenchido_por": "pessoa"}), "itens")
        self.assertEqual(panel.filler({**items, "tipo_fonte": "ONG/think tank", "preenchido_por": "pessoa"}), "")
        self.assertEqual(panel.filler({**items, "tipo_fonte": "jornalismo profissional", "t1_expediente_editor": "1", "preenchido_por": "pessoa"}), "")
        self.assertEqual(panel.filler({**items, "tipo_fonte": "jornalismo profissional", "t1_expediente_editor": "1", "preenchido_por": panel.ITEMS_ONLY}), "itens")

    def test_majority_needs_two_equal_votes(self):
        self.assertEqual(panel.majority(["blog", "outro", "blog"]), "blog")
        self.assertEqual(panel.majority(["blog", "outro", ""]), "")
        self.assertEqual(panel.majority([1921, None, 1921]), 1921)

    def test_membership_matches_a_member_site_or_its_subdomains_only(self):
        lists = {"anj": [{"nome": "FOLHA", "site": "www.folha.uol.com.br"}], "ajor": [{"nome": "Eco", "site": "https://www.oeco.org.br/"}]}
        self.assertEqual(panel.membership(["www1.folha.uol.com.br"], lists)[:2], ("sim", "ANJ"))
        self.assertEqual(panel.membership(["oeco.org.br"], lists)[:2], ("sim", "Ajor"))
        answer, which, near = panel.membership(["noticias.uol.com.br"], lists)
        self.assertEqual((answer, which), ("não", ""))
        self.assertEqual(near, ["FOLHA (folha.uol.com.br)"])   # same domain, different site: listed for a person to look at
        # A member listed under an address it has left is found through regras.json.
        lists["ajor"].append({"nome": "Congresso em Foco", "site": "https://congressoemfoco.uol.com.br/"})
        moved = {"congressoemfoco.uol.com.br": "congressoemfoco.com.br"}
        self.assertEqual(panel.membership(["www.congressoemfoco.com.br"], lists)[0], "não")
        self.assertEqual(panel.membership(["www.congressoemfoco.com.br"], lists, moved)[:2], ("sim", "Ajor"))

    def test_the_member_lists_can_be_read_again_without_asking_any_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            out = run / "classificacao"
            fill(out / "veiculos.csv", {"g1.globo.com": {"anj_ajor": "não", "preenchido_por": "painel"},
                                        "jornal.example": {"tipo_fonte": "jornalismo profissional", "anj_ajor": "sim", "preenchido_por": "pessoa"}})
            lists = {"anj": [{"nome": "G1", "site": "g1.globo.com"}], "ajor": [{"nome": "Eco", "site": "https://www.oeco.org.br/"}]}
            with patch.object(panel, "associations", lambda out, refresh=False: lists):
                result = panel.associacoes(run)
            rows = {r["veiculo"]: r["anj_ajor"] for r in k.read_csv(out / "veiculos.csv")}
            self.assertEqual((rows["g1.globo.com"], rows["jornal.example"], rows["ibge.gov.br"]), ("sim", "sim", "não"))
            self.assertEqual((result["alterados"][0], result["de_pessoa_mantidos"]), ("g1.globo.com: não -> sim ANJ", ["jornal.example: sim (listas: não)"]))

    def test_decode_reads_the_charset_declared_in_the_page(self):
        self.assertEqual(panel.decode({}, '<meta charset="iso-8859-1">ação'.encode("latin-1"))[-4:], "ação")
        self.assertEqual(panel.decode({"content-type": "text/html"}, "ação".encode("cp1252")), "ação")
        self.assertEqual(panel.decode({"content-type": "text/html; charset=utf-8"}, "ação".encode()), "ação")

    def test_what_a_person_fills_in_the_check_files_replaces_the_panel(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            out = run / "classificacao"
            zeros = {column: "0" for column in k.CHECKS}
            fill(out / "veiculos.csv", {"g1.globo.com": {"tipo_fonte": "jornalismo profissional", **zeros, "t5_autores_identificados": "nv",
                                                         "preenchido_por": "painel", "observacoes": "painel: não foi possível verificar: t5"}})
            c.csv_write(out / panel.SAMPLE_SHEET, [], ["veiculo", "hosts", "link", "tipo_fonte", *k.CHECKS_V1])   # no sample in this toy run; a file of the first checklist
            c.csv_write(out / panel.ITEM_SHEET, [], ["veiculo", "hosts", "link", *k.CHECKS_V1])
            first = panel.conferir(run)
            self.assertEqual(first["arquivos"][panel.TYPE_SHEET], "0/1 linhas preenchidas")      # jornal.example has no type
            self.assertEqual([r["veiculo"] for r in k.read_csv(out / panel.ITEM_SHEET)], ["g1.globo.com"])   # an item that could not be checked
            self.assertEqual((k.header(out / panel.SAMPLE_SHEET), k.header(out / panel.ITEM_SHEET)), (panel.SAMPLE_FIELDS, panel.ITEM_FIELDS))   # t4 and t6 left
            self.assertEqual(set(k.read_csv(out / panel.TYPE_SHEET)[0]), {"veiculo", "hosts", "link", "tipo_fonte"})
            fill(out / panel.TYPE_SHEET, {"jornal.example": {"tipo_fonte": "Jornalismo"}})        # a short form is enough
            fill(out / panel.ITEM_SHEET, {"g1.globo.com": {column: "1" for column in k.CHECKS}})
            second = panel.conferir(run)
            self.assertEqual((second["tipo_preenchido"], second["itens_preenchidos"], second["invalidos"]), (1, 1, []))
            sheet = {r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}
            self.assertEqual(sheet["jornal.example"]["tipo_fonte"], "jornalismo profissional")
            self.assertEqual((sheet["g1.globo.com"]["t1_expediente_editor"], sheet["g1.globo.com"]["preenchido_por"]), ("1", "pessoa"))
            # jornal.example now has a type the checklist decides and no items: it joins the third file.
            self.assertEqual([r["veiculo"] for r in k.read_csv(out / panel.ITEM_SHEET)], ["g1.globo.com", "jornal.example"])
            fill(out / panel.TYPE_SHEET, {"jornal.example": {"tipo_fonte": "revista"}})
            self.assertEqual(len(panel.conferir(run)["invalidos"]), 1)
            fill(out / panel.ITEM_SHEET, {"jornal.example": {**{column: "0" for column in k.CHECKS}, "t3_politica_correcoes": "nv"}})
            self.assertEqual(panel.conferir(run)["itens_preenchidos"], 2)
            self.assertEqual({r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}["jornal.example"]["t3_politica_correcoes"], "nv")

    def test_checklist_runs_the_two_stages_and_writes_the_sheet_and_the_evidence(self):
        editor, byline, owner = "Diretora de Redação: Ana Souza", "Por Júlia Motta", "O G1 pertence ao Grupo Globo"
        listed = [{"grupo": "página inicial", "url": "https://g1.globo.com/", "fonte": "direto", "texto": "Notícias de hoje"},
                  {"grupo": "expediente", "url": "https://g1.globo.com/expediente", "fonte": "direto", "texto": editor},
                  {"grupo": "matéria citada", "url": "https://g1.globo.com/a", "fonte": "direto", "texto": "Desemprego cai\n" + byline}]
        crawl = lambda row, urls, archive: {"paginas": listed, "em": "t"} if row["veiculo"] == "g1.globo.com" else {"erro": "HTTP 403", "paginas": [], "em": "t"}
        calls = []

        def pages_stage(key, model, prompt):
            calls.append(("páginas", model))
            no = {"resposta": "não encontrado", "evidencia": ""}
            return {"tipo_fonte": "jornalismo profissional", "estrangeiro": "não", "ano_fundacao": 2006, "t1": {"resposta": "sim", "evidencia": editor},
                    "t2": no, "t3": no, "t5": {"resposta": "sim", "evidencia": byline}}, {"custo": 0.01, "em": "t"}

        def search_stage(key, model, request):
            item = request["prompt"].split("Item a verificar: ")[1][:2]
            calls.append(("busca", item, model, "jornal.example" in request["prompt"]))
            record = {"custo": 0.02, "n_buscas": 2, "consultas": ["busca um", "busca dois"], "fontes": [], "em": "t"}
            if item == "t2" and "deepseek" not in model:
                return {"resposta": "sim", "evidencia": owner, "url": "https://grupoglobo.globo.com/sobre", "origem": "site do dono",
                        "_trechos": {"https://grupoglobo.globo.com/sobre": "Sobre nós\n" + owner}}, record
            return {"resposta": "não verificável" if item == "t3" else "não encontrado", "evidencia": "", "url": "", "_trechos": {}}, record

        args = argparse.Namespace(limit=None, retry_errors=False, no_archive=True, key_file=None, plan=False)
        lists = {"anj": [{"nome": "G1", "site": "g1.globo.com"}], "ajor": []}
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            out = run / "classificacao"
            fill(out / "veiculos.csv", {"jornal.example": {"tipo_fonte": "jornalismo profissional", "preenchido_por": "pessoa"}})   # a person gave the type
            with patch.object(panel, "crawl", crawl), patch.object(panel, "ask_json", pages_stage), patch.object(panel, "ask_search", search_stage), \
                    patch.object(panel, "associations", lambda out: lists), patch.object(c, "load_key", lambda path: "k"):
                plan = panel.checklist(run, argparse.Namespace(**{**vars(args), "plan": True}))
                self.assertEqual((plan["stage_1_requests_to_make"], plan["stage_2_requests_at_most"], calls), (3, 18, []))   # the plan asks nothing
                summary = panel.checklist(run, args)
                asked = len(calls)
                again = panel.checklist(run, args)
            self.assertEqual(asked, len(calls))   # everything answered is in the cache: the second run asks nothing
            self.assertEqual(sum(call[0] == "páginas" for call in calls), 3)
            # g1: t1 settled by the pages (not searched); t2 and t3 searched. jornal.example: site closed, the three items searched.
            self.assertEqual(sorted({(call[1], call[3]) for call in calls if call[0] == "busca"}),
                             [("t1", True), ("t2", False), ("t2", True), ("t3", False), ("t3", True)])
            sheet = {r["veiculo"]: r for r in k.read_csv(out / "veiculos.csv")}
            g1, other = sheet["g1.globo.com"], sheet["jornal.example"]
            self.assertEqual([g1[column] for column in k.CHECKS], ["1", "1", "nv", "1"])
            self.assertEqual((g1["tipo_fonte"], g1["ano_fundacao"], g1["anj_ajor"], g1["preenchido_por"]), ("jornalismo profissional", "2006", "sim", "painel"))
            for note in ("busca na web: t2, t3", "prova fora do site: t2", "não foi possível verificar: t3", "associado: ANJ"):
                self.assertIn(note, g1["observacoes"])
            self.assertEqual(([other[column] for column in k.CHECKS], other["tipo_fonte"], other["preenchido_por"]),
                             (["0", "1", "nv", "nv"], "jornalismo profissional", panel.ITEMS_ONLY))
            self.assertEqual((k.vehicle_info(g1)["nao_verificado"], k.tier(k.vehicle_info(g1), {}, k.DEFAULT_RULES)[0]), (True, ""))
            evidence = {(r["veiculo"], r["item"]): r for r in k.read_csv(out / "checklist_evidencias.csv")}
            t2 = evidence[("g1.globo.com", "t2_dono_financiamento")]
            self.assertEqual((t2["resultado"], t2["votos_sim"], t2["resultado_so_site"], t2["origem_1"], t2["etapa_1"], t2["url_1"], t2["resposta_3"]),
                             ("1", "2", "0", "site do dono", "busca", "https://grupoglobo.globo.com/sobre", "não encontrado"))
            self.assertIn("modelo 1: busca um | busca dois", t2["buscas"])
            t1 = evidence[("g1.globo.com", "t1_expediente_editor")]
            self.assertEqual((t1["resultado"], t1["etapa_1"], t1["url_1"], t1["buscas"]), ("1", "páginas", "https://g1.globo.com/expediente", ""))
            self.assertEqual((summary["filled"], summary["items_filled_for_a_person_s_type"], summary["searches"], round(summary["cost_usd"], 2)), (1, 1, 30, 0.33))
            self.assertEqual(again["filled"], 1)
            self.assertEqual(c.read(out / "checklist_painel.json")["versao"], panel.VERSION)

    def test_kind_of_accepts_the_option_or_an_unambiguous_part_of_it(self):
        self.assertEqual(k.kind_of("ONG"), "ONG/think tank")
        self.assertEqual(k.kind_of(" Governo "), "governo/órgão oficial")
        self.assertEqual(k.kind_of("blog"), "blog")
        self.assertEqual(k.kind_of("o"), "?")
        self.assertEqual(k.kind_of(""), "")


if __name__ == "__main__":
    unittest.main()
