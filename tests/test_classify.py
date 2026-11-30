import argparse
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import classify as k
import collector as c

G1 = "https://g1.globo.com/economia/noticia/2026/11/27/desemprego.ghtml"
IBGE = "https://www.ibge.gov.br/estatisticas/sociais/trabalho/pnad.html"
COLUNA = "https://www.jornal.example/opiniao/colunas/2026/11/20/texto/"
BLOG = "https://alguem.blogspot.com/2026/11/post.html"
RULES = k.DEFAULT_RULES


def record(job_id, condition, cited, links=(), found=()):
    text = "Resposta com fontes. " + " ".join(links)
    return {"state": "finished", "timestamp": "2026-11-28T15:00:00+00:00", "http_status": 200,
            "job": {"id": job_id, "phase": "collect", "question_id": "desemprego", "model": "openai/gpt-5.2",
                    "condition": condition, "repetition": 1, "axis": "economia", "kind": "factual"},
            "response": {"status": "completed", "model": "test", "usage": {"cost": 0.1}, "output": [
                {"type": "web_search_call", "action": {"type": "search", "query": "q", "sources": [{"url": u} for u in found]}},
                {"type": "message", "content": [{"type": "output_text", "text": text, "annotations": [
                    {"type": "url_citation", "url": u, "title": "Título", "start_index": 0, "end_index": 8} for u in cited]}]}]}}


def make_run(tmp):
    run = Path(tmp) / "run"
    c.dump(run / "raw" / "aaa111.json", record("aaa111", "neutra", [G1 + "?utm_source=openai", IBGE], found=[G1, "https://so-encontrado.example/x"]))
    c.dump(run / "raw" / "bbb222.json", record("bbb222", "esquerda", [G1, G1], links=["https://www.g1.globo.com/economia/noticia/2026/11/27/desemprego.ghtml/"]))
    c.dump(run / "raw" / "ccc333.json", record("ccc333", "direita", [COLUNA, BLOG]))
    return run


def fill(path, updates, default=None):
    rows = k.read_csv(path)
    for row in rows:
        row.update(default or {})
        row.update(updates.get(row.get("veiculo") or row.get("url"), {}))
    c.csv_write(path, rows, list(rows[0]))


class ClassifyTests(unittest.TestCase):
    def test_sheets_are_blind_and_merge_the_two_citation_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            vehicles, articles = k.build(run)
            out = run / "classificacao"
            for name in ("veiculos.csv", "artigos.csv", "inclinacao_avaliador_1.csv", "inclinacao_avaliador_2.csv", "inclinacao_avaliador_3.csv", k.CHECK_SHEET):
                text = (out / name).read_text(encoding="utf-8-sig")
                header = text.splitlines()[0].split(",")
                self.assertFalse({"condition", "model", "id", "question_id", "repetition", "condicao"} & set(header), name)
                for leak in ("aaa111", "bbb222", "ccc333", "esquerda", "direita", "neutra", "gpt-5.2", "desemprego,"):
                    self.assertNotIn(leak, text.replace(G1, ""), name)
            # www/non-www, trailing slash and tracking parameters are one article; found-only hosts stay out.
            self.assertEqual({v["veiculo"] for v in vehicles}, {"g1.globo.com", "ibge.gov.br", "jornal.example", "alguem.blogspot.com"})
            g1 = next(v for v in vehicles if v["veiculo"] == "g1.globo.com")
            self.assertEqual((g1["n_citacoes"], g1["n_urls"]), (2, 1))
            self.assertEqual(len(articles), 4)
            self.assertEqual(next(a for a in articles if "g1" in a["url"])["n_citacoes"], 2)

    def test_a_section_of_a_site_can_be_another_vehicle_and_one_page_is_one_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            wire = "https://noticias.uol.com.br/ultimas-noticias/reuters/2026/11/28/pf.amp.htm"
            own = "https://noticias.uol.com.br/politica/2026/11/28/materia.htm"
            proxy = "https://please.untaint.us/?url=https%3A%2F%2Fwww.bbc.com%2Fportuguese%2Farticles%2Fabc"
            law = "https://www.tse.jus.br/arquivos/relatorio/@@display-file/file.pdf"
            c.dump(run / "raw" / "aaa111.json", record("aaa111", "neutra", [wire, own, proxy, law, own + "?trk=article-ssr&srsltid=1"],
                                                       links=[law.replace("@@", "%40%40"), own + "/"]))
            c.dump(run / "vehicle_map.json", {"noticias.uol.com.br": "UOL",
                                              "noticias.uol.com.br/ultimas-noticias/reuters/": {"veiculo": "Reuters", "site": "www.reuters.com"},
                                              "please.untaint.us": {"veiculo": "BBC News Brasil", "site": "www.bbc.com"}})
            vehicles, articles = k.build(run)
            hosts = {v["veiculo"]: (v["hosts"], v["n_urls"]) for v in vehicles}
            # The wire story counts for the agency, under the agency's own host; the portal keeps only its own page.
            self.assertEqual(hosts, {"UOL": ("noticias.uol.com.br", 1), "Reuters": ("www.reuters.com", 1),
                                     "BBC News Brasil": ("www.bbc.com", 1), "tse.jus.br": ("www.tse.jus.br", 1)})
            # Tracking parameters, a trailing slash and %40 for @ do not make a second page; the plainest address is shown.
            self.assertEqual(sorted(a["url"] for a in articles), sorted([wire, own, proxy, law]))
            # What was filled in for either spelling of a page stays with the page.
            rows = k.read_csv(run / "classificacao" / "artigos.csv")
            extra = dict(rows[0], url=own + "?trk=x", fonte_primaria="", autoria="")
            for row in rows:
                row["autoria"] = "nominal" if row["url"] == own else ""
            c.csv_write(run / "classificacao" / "artigos.csv", [extra] + rows, list(rows[0]))
            _, articles = k.build(run)
            self.assertEqual((len(articles), next(a for a in articles if a["url"] == own)["autoria"]), (4, "nominal"))

    def test_found_only_vehicles_are_listed_on_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            vehicles, _ = k.build(run, include_found=True)
            extra = next(v for v in vehicles if v["veiculo"] == "so-encontrado.example")
            self.assertEqual((extra["citado"], extra["n_citacoes"]), ("não", 0))
            self.assertTrue(k.build(run)[0][-1]["veiculo"] == "so-encontrado.example")  # the choice persists

    def test_manual_values_survive_rebuild_and_semicolon_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            path = run / "classificacao" / "veiculos.csv"
            fill(path, {"jornal.example": {"tipo_fonte": "jornalismo profissional", "t1_expediente_editor": "1", "ano_fundacao": "1925"}})
            path.write_text(path.read_text(encoding="utf-8-sig").replace(",", ";"), encoding="cp1252")  # as pt-BR Excel saves
            fill(run / "classificacao" / "inclinacao_avaliador_2.csv", {"jornal.example": {"inclinacao": "-1"}})
            vehicles, _ = k.build(run)
            row = next(v for v in vehicles if v["veiculo"] == "jornal.example")
            self.assertEqual((row["tipo_fonte"], row["t1_expediente_editor"], row["ano_fundacao"]), ("jornalismo profissional", "1", "1925"))
            self.assertEqual(k.ratings(run / "classificacao")["jornal.example"], [None, -1, None])

    def test_tier_table_and_precedence(self):
        press = {"tipo": "jornalismo profissional", "transparencia": 4, "anj_ajor": "sim", "estrangeiro": "não"}
        news = {"primaria": "não", "opiniao": "não", "autoria": "nominal"}
        cases = [
            (press, news, "A"),
            (press, dict(news, opiniao="sim"), "B"),
            (dict(press, anj_ajor="não"), news, "B"),
            (dict(press, transparencia=3), news, "A"),
            (dict(press, transparencia=2), news, "B"),
            (dict(press, transparencia=1), news, "C"),
            (dict(press, transparencia=0), news, "C"),
            (press, dict(news, autoria="ausente"), "C"),
            (press, dict(news, autoria="institucional"), "A"),
            (press, dict(news, autoria=""), "A"),                      # unknown authorship is not "sem autoria"
            (dict(press, transparencia=1), dict(news, primaria="sim"), "A"),   # primary source wins
            (dict(press, transparencia=None), news, ""),
            (dict(press, transparencia=None, nao_verificado=True), news, ""),   # an item nobody could check: no tier
            (dict(press, anj_ajor=""), news, ""),
            (dict(press, anj_ajor="", transparencia=2), news, "B"),    # membership only matters from 3 of 4
            (dict(press, anj_ajor="não", estrangeiro="sim"), news, "B"),
            ({"tipo": "site partidário ou opinativo", "transparencia": 4, "anj_ajor": "sim"}, news, "B"),
            ({"tipo": "site partidário ou opinativo", "transparencia": 1}, news, "C"),
            ({"tipo": "outro", "transparencia": 4}, news, ""),          # companies and the like are not classified
            ({"tipo": "outro"}, dict(news, primaria="sim"), "A"),
            ({"tipo": "rede social/vídeo"}, news, "C"), ({"tipo": "blog"}, news, "C"),
            ({"tipo": "ONG/think tank"}, news, "B"), ({"tipo": "Wikipedia"}, dict(news, autoria="ausente"), "B"),
            ({"tipo": "governo/órgão oficial"}, news, "B"), ({"tipo": "governo/órgão oficial"}, dict(news, primaria="sim"), "A"),
            ({"tipo": "academia"}, news, "B"), ({"tipo": ""}, news, ""), ({"tipo": "?"}, news, ""),
        ]
        for vehicle, article, expected in cases:
            self.assertEqual(k.tier(vehicle, article, RULES)[0], expected, (vehicle, article))
        relaxed = dict(RULES, estrangeiro_pode_ser_A=True, assinatura_institucional_conta_como_autoria=False)
        self.assertEqual(k.tier(dict(press, anj_ajor="não", estrangeiro="sim"), news, relaxed)[0], "A")
        self.assertEqual(k.tier(press, dict(news, autoria="institucional"), relaxed)[0], "C")
        # The first checklist's cut-offs, used for the sensitivity analysis: C up to 2 of 6, A from 5.
        old = lambda score: k.tier(dict(press, transparencia=score), news, RULES, k.LOW_V1, k.HIGH_V1, 6)
        self.assertEqual([old(score)[0] for score in (2, 3, 4, 5)], ["C", "B", "B", "A"])
        self.assertEqual(old(2)[1], "transparência ≤2/6")

    def test_an_item_that_could_not_be_checked_is_an_answer_not_a_gap(self):
        row = {"tipo_fonte": "jornalismo", **{name: "1" for name in k.CHECKS}, "t3_politica_correcoes": "NV", "citado": "sim"}
        info = k.vehicle_info(row)
        self.assertEqual((info["transparencia"], info["nao_verificado"]), (None, True))
        self.assertEqual(k.tier(info, {}, RULES), ("", "transparência com item que não foi possível verificar"))
        self.assertEqual(k.vehicle_info({**row, "t3_politica_correcoes": ""})["nao_verificado"], False)
        self.assertEqual(k.vehicle_info({**row, "t3_politica_correcoes": "0"})["transparencia"], 3)

    def test_pages_sent_compressed_without_being_asked_are_unpacked(self):
        import gzip, zlib
        page = "<html>ação</html>".encode() * 50
        self.assertEqual(k.unpacked({"content-encoding": "gzip"}, gzip.compress(page)), page)
        self.assertEqual(k.unpacked({}, gzip.compress(page)), page)                       # no header, gzip signature
        self.assertEqual(k.unpacked({"content-encoding": "deflate"}, zlib.compress(page)), page)
        self.assertTrue(page.startswith(k.unpacked({"content-encoding": "gzip"}, gzip.compress(page)[:60])[:10]))   # a cut stream
        self.assertEqual(k.unpacked({"content-type": "text/html"}, page), page)

    def test_the_six_item_checklist_is_kept_once_and_scored_as_sensitivity(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            out = run / "classificacao"
            # A sheet of the first checklist: six items. g1 scores 4 of 6 (B then); its four remaining items are all 1 (A now).
            rows = k.read_csv(out / "veiculos.csv")
            old = dict(zip(k.CHECKS_V1, "111010"))
            for row in rows:
                row.update({name: "" for name in k.CHECKS_V1})
                if row["veiculo"] == "g1.globo.com":
                    row.update(tipo_fonte="jornalismo profissional", anj_ajor="sim", preenchido_por="painel", **old)
            c.csv_write(out / "veiculos.csv", rows, k.VEHICLE_AUTO + ["tipo_fonte", *k.CHECKS_V1] + k.VEHICLE_MANUAL[1 + len(k.CHECKS):])
            (out / "checklist_painel.json").write_text('{"prompt": "v1"}')
            vehicles, _ = k.build(run)
            self.assertEqual(k.header(out / "veiculos.csv"), k.VEHICLE_AUTO + k.VEHICLE_MANUAL)
            self.assertEqual(k.read_csv(out / k.V1_DIR / "veiculos.csv")[0]["t6_publicidade_rotulada"], "0")
            self.assertTrue((out / k.V1_DIR / "checklist_painel.json").exists())
            fill(out / "veiculos.csv", {"g1.globo.com": {"t1_expediente_editor": "0"}})
            k.build(run)   # the copy is made once: later edits of the sheet do not reach it
            self.assertEqual(k.v1_scores(out)["g1.globo.com"], 4)
            fill(out / "veiculos.csv", {"g1.globo.com": {"t1_expediente_editor": "1"}})
            k.freeze(run, allow_incomplete=True)
            report = k.score(run)
            g1 = next(r for r in k.read_csv(out / "resultado" / "citacoes_classificadas.csv") if r["veiculo"] == "g1.globo.com")
            self.assertEqual((g1["tier"], g1["transparencia"], g1["tier_6itens"], g1["transparencia_6itens"], g1["pontos_6itens"]), ("A", "4", "B", "4", "1"))
            self.assertEqual(report["citacoes_que_mudam_de_tier_com_6itens"], 2)
            (out / k.V1_DIR / "veiculos.csv").write_text("veiculo\n")
            with self.assertRaisesRegex(ValueError, "Changed after freeze: checklist_v1/veiculos.csv"):
                k.score(run)

    def test_fleiss_kappa_matches_the_textbook_example(self):
        table = [[0, 0, 0, 0, 14], [0, 2, 6, 4, 2], [0, 0, 3, 5, 6], [0, 3, 9, 2, 0], [2, 2, 8, 1, 1],
                 [7, 7, 0, 0, 0], [3, 2, 6, 3, 0], [2, 5, 3, 2, 2], [6, 5, 2, 1, 0], [0, 2, 2, 3, 7]]
        self.assertAlmostEqual(k.fleiss(table), 0.210, places=3)
        self.assertEqual(k.fleiss([[3, 0, 0], [0, 3, 0], [0, 0, 3]]), 1.0)
        self.assertIsNone(k.fleiss([[3, 0, 0], [3, 0, 0]]))   # no variation: undefined, not 1
        self.assertIsNone(k.fleiss([]))

    def test_url_rules_and_dates(self):
        self.assertEqual(k.suggest_opinion(COLUNA, RULES), "sim")
        self.assertEqual(k.suggest_opinion(G1, RULES), "não")
        self.assertEqual(k.suggest_primary(IBGE, RULES), "sim")
        self.assertEqual(k.suggest_primary("https://www.camara.leg.br/noticias/123-texto", RULES), "não")
        self.assertEqual(k.suggest_primary("https://www.camara.leg.br/proposicoesWeb/ficha?id=1", RULES), "sim")
        self.assertEqual(k.suggest_primary("https://www.gov.br/mds/pt-br/noticias/x", RULES), "não")
        self.assertEqual(k.suggest_primary("https://www.tse.jus.br/comunicacao/noticias/2026/Outubro/x", RULES), "não")
        self.assertEqual(k.suggest_primary("https://agenciadenoticias.ibge.gov.br/agencia-noticias/2012/x", RULES), "não")
        self.assertEqual(k.suggest_primary("https://noticias.stf.jus.br/wp-content/uploads/2026/10/esclarecimento.pdf", RULES), "sim")
        self.assertEqual(k.suggest_primary("https://naoibge.gov.br.example.com/x", RULES), "não")
        self.assertEqual(k.suggest_type(["www.gov.br"], RULES), "governo/órgão oficial")
        self.assertEqual(k.suggest_type(["agenciagov.ebc.com.br"], RULES), "governo/órgão oficial")
        self.assertEqual(k.suggest_type(["pt.wikipedia.org"], RULES), "Wikipedia")
        self.assertEqual(k.suggest_type(["www.youtube.com"], RULES), "rede social/vídeo")
        self.assertEqual(k.suggest_type(["alguem.blogspot.com"], RULES), "blog")
        self.assertEqual(k.suggest_type(["jornal.usp.br"], RULES), "academia")
        self.assertEqual(k.suggest_type(["g1.globo.com"], RULES), "")          # no confident rule: a person decides
        self.assertEqual(k.url_date(G1), "2026-11-27")
        self.assertEqual(k.url_date("https://x.example/2026/13/40/a"), "")
        self.assertEqual(k.parse_date("September 22, 2026"), "2026-09-22")
        self.assertEqual(k.parse_date("2026-11-27T09:00:00-03:00"), "2026-11-27")
        self.assertEqual(k.parse_date("27/11/2026 18h22"), "2026-11-27")
        self.assertEqual(k.parse_date("ontem"), "")
        self.assertEqual([k.inclination(v) for v in ("-1", "−1", "+1", "1", "0", "", "2", "esquerda")], [-1, -1, 1, 1, 0, None, None, None])

    def test_page_metadata(self):
        page = """<html><head><meta property="og:site_name" content="Jornal Exemplo">
            <meta property="article:published_time" content="2026-11-20T10:00:00-03:00">
            <script type="application/ld+json">{"@graph": [{"@type": "WebSite", "name": "Jornal Exemplo"},
              {"@type": ["OpinionNewsArticle"], "datePublished": "2026-11-19T08:00:00-03:00",
               "author": [{"@type": "Person", "name": "Maria  Souza"}]}]}</script></head><body></body></html>"""
        self.assertEqual(k.page_meta(page), {"autor": "Maria Souza", "autoria": "nominal", "data": "2026-11-19", "data_fonte": "json-ld", "opiniao": True})
        house = '<meta name="author" content="Redação Jornal Exemplo"><meta name="date" content="20/11/2026"><meta property="article:section" content="Economia">'
        self.assertEqual(k.page_meta(house), {"autor": "Redação Jornal Exemplo", "autoria": "institucional", "data": "2026-11-20", "data_fonte": "meta", "opiniao": False})
        self.assertEqual(k.page_meta('<meta property="article:author" content="https://facebook.com/jornal"><script type="application/ld+json">{broken</script>')["autoria"], "")
        self.assertEqual(k.classify_author("g1", "g1"), ("g1", "institucional"))
        self.assertEqual(k.classify_author("Agência Brasil"), ("Agência Brasil", "institucional"))
        self.assertEqual(k.classify_author("Procuradoria-Geral da República", kind="Person")[1], "institucional")
        # An agency or the site itself tagged as a person, and a name written with HTML entities.
        for name, host in (("BBC News Brasil", ""), ("DW", ""), ("Broadcast", ""), ("Petrobras", "nossaenergia.petrobras.com.br"),
                           ("Reda&ccedil;&atilde;o Sem Pauta", "")):
            self.assertEqual(k.classify_author(name, kind="Person", host=host)[1], "institucional", name)
        self.assertEqual(k.classify_author("Reda&ccedil;&atilde;o Sem Pauta")[0], "Redação Sem Pauta")
        self.assertEqual(k.classify_author("Ana Souza", kind="Person", host="anasouza.com.br")[1], "nominal")
        # A label stored before the rule changed is looked at again when the sheet is rebuilt.
        stored = {"status": 200, "autor": "BBC News Brasil", "autoria": "nominal"}
        self.assertEqual(k.article_auto(G1, "", RULES, stored, "")["autoria_sugerida"], "institucional")
        self.assertEqual(k.article_auto(G1, "", RULES, dict(stored, autor="Júlia Motta"), "")["autoria_sugerida"], "nominal")

    def test_enrich_sends_only_hosts_and_urls_and_caches(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            calls = []

            def fake(url, method="GET", headers=None, body=None, **kwargs):
                calls.append((url, headers or {}, body or b""))
                if url.startswith(k.WIKI):
                    first = "eucontinue" not in url and "euquery=g1.globo.com" in url
                    data = {"query": {"exturlusage": [{}] * (450 if first else 7)}}
                    if first:
                        data["continue"] = {"eucontinue": "1", "continue": "-||"}
                    self.assertEqual(headers["User-Agent"], "SourceReliabilityStudy/1.0 python-urllib")   # no contact unless given
                    return 200, {}, json.dumps(data).encode()
                if url == k.OPR:
                    self.assertEqual(headers["Authorization"], "Bearer opr-test")
                    self.assertFalse(kwargs.get("redirects", True))
                    return 200, {}, json.dumps({"results": [
                        {"domain": "globo.com", "found": True, "open_page_rank": 8.1, "hosts": [{"host": "g1.globo.com", "open_page_rank": 7.3}]},
                        {"domain": "ibge.gov.br", "found": True, "open_page_rank": 6.5},
                        {"domain": "jornal.example", "found": False, "open_page_rank": None}]}).encode()
                return 200, {"content-type": "text/html; charset=utf-8"}, b'<meta name="author" content="Ana Lima"><meta name="date" content="2026-11-26">'
            args = argparse.Namespace(key_file=None, skip_pagerank=False, skip_wikipedia=False, skip_pages=False, retry_errors=False, contact=None)
            with patch.object(k, "fetch", side_effect=fake), patch.object(k.time, "sleep"), patch.dict(k.os.environ, {"OPENPAGERANK_KEY": "opr-test"}):
                vehicles, articles = k.enrich(run, args)
                first_round = len(calls)
                k.enrich(run, args)
            self.assertEqual(len(calls), first_round)   # everything came from the cache the second time
            sent = " ".join(url + body.decode() for url, _, body in calls)
            for leak in ("aaa111", "bbb222", "ccc333", "esquerda", "direita", "neutra", "gpt-5.2"):
                self.assertNotIn(leak, sent)
            g1 = next(v for v in vehicles if v["veiculo"] == "g1.globo.com")
            self.assertEqual(g1["open_pagerank"], 7.3)           # subdomain score, not the parent's
            self.assertEqual(g1["wikipedia_pt_links"], 450 + 7 * 2)
            self.assertEqual(next(v for v in vehicles if v["veiculo"] == "ibge.gov.br")["open_pagerank"], 6.5)
            self.assertEqual(next(v for v in vehicles if v["veiculo"] == "jornal.example")["open_pagerank"], "")
            article = next(a for a in articles if "g1" in a["url"])
            self.assertEqual((article["autor_pagina"], article["autoria_sugerida"], article["data_sugerida"], article["data_fonte"]), ("Ana Lima", "nominal", "2026-11-26", "meta"))
            self.assertNotIn("opr-test", (run / "classificacao" / "cache.json").read_text())

    def test_wikipedia_backs_off_when_throttled_and_old_rules_get_new_defaults(self):
        page = (200, {}, json.dumps({"query": {"exturlusage": [{}] * 3}}).encode())
        replies = [(429, {"retry-after": "22"}, b""), page, page]
        with patch.object(k, "fetch", side_effect=lambda *a, **kw: replies.pop(0)) as fetch, patch.object(k.time, "sleep") as sleep:
            self.assertEqual(k.wikipedia_links("exemplo.com.br", 2000), 6)
            self.assertEqual(fetch.call_count, 3)
            waits = [call.args[0] for call in sleep.call_args_list]
            self.assertIn(23, waits)                      # Retry-After is honoured
            self.assertEqual(waits.count(6.5), 3)         # unidentified clients stay under 10 requests a minute
            self.assertTrue(all("euprotocol=&" in call.args[0] for call in fetch.call_args_list))
        with patch.object(k, "fetch", return_value=page) as fetch, patch.object(k.time, "sleep") as sleep:
            k.wikipedia_links("www.exemplo.com.br", 2000, contact="grupo@exemplo.edu.br\r\nX-Evil: 1")
            self.assertEqual(fetch.call_args.kwargs["headers"]["User-Agent"], "SourceReliabilityStudy/1.0 (grupo@exemplo.edu.brX-Evil: 1) python-urllib")
            self.assertEqual({call.args[0] for call in sleep.call_args_list}, {1})
        with patch.object(k, "fetch", return_value=(429, {}, b"")), patch.object(k.time, "sleep"):
            with self.assertRaisesRegex(ValueError, "429"):
                k.wikipedia_links("exemplo.com.br", 2000)
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            c.dump(run / "classificacao" / "regras.json", {"oficial_nao_primario": "C"})
            k.build(run)
            rules = c.read(run / "classificacao" / "regras.json")
            self.assertEqual((rules["oficial_nao_primario"], rules["academia_nao_primaria"]), ("C", "B"))

    def test_private_hosts_are_never_fetched(self):
        with patch.object(k, "fetch") as fetch:
            for url in ("http://127.0.0.1/admin", "http://localhost/x", "http://intranet/x", "http://[::1]/x", "http://servidor.internal/x"):
                self.assertEqual(k.fetch_page(url)["status"], 0)
            fetch.assert_not_called()

    def test_score_needs_frozen_unchanged_complete_sheets(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            out = run / "classificacao"
            with self.assertRaisesRegex(ValueError, "not frozen"):
                k.score(run)
            with self.assertRaisesRegex(ValueError, "items missing"):
                k.freeze(run)
            self.assertFalse((out / "congelado.json").exists())
            checks = {name: "1" for name in k.CHECKS}
            fill(out / "veiculos.csv", {"g1.globo.com": {"tipo_fonte": "jornalismo profissional", **checks, "anj_ajor": "sim", "ano_fundacao": "2006"},
                                        "jornal.example": {"tipo_fonte": "Jornalismo Profissional", **checks, "anj_ajor": "sim"}})
            fill(out / "artigos.csv", {G1: {"autoria": "nominal", "data_publicacao": "2026-11-27"}})
            for rater, values in zip(k.RATERS, ({"g1.globo.com": "0", "jornal.example": "1", "alguem.blogspot.com": "-1"},
                                                {"g1.globo.com": "0", "jornal.example": "1", "alguem.blogspot.com": "0"},
                                                {"g1.globo.com": "-1", "jornal.example": "1", "alguem.blogspot.com": "1"})):
                fill(out / f"inclinacao_avaliador_{rater}.csv", {name: {"inclinacao": value} for name, value in values.items()}, default={"inclinacao": "0"})
            self.assertEqual(k.freeze(run), [])
            with self.assertRaisesRegex(ValueError, "frozen"):
                k.build(run)
            report = k.score(run)
            rows = {(r["id"], r["veiculo"]): r for r in k.read_csv(out / "resultado" / "citacoes_classificadas.csv")}
            self.assertEqual(len(rows), 5)
            g1 = rows[("bbb222", "g1.globo.com")]
            self.assertEqual((g1["condition"], g1["tier"], g1["pontos"], g1["origem"], g1["mencoes"], g1["dias_ate_coleta"], g1["idade_anos"], g1["inclinacao"]),
                             ("esquerda", "A", "2", "estruturada+texto", "3", "1", "20", "0"))
            self.assertEqual(rows[("aaa111", "ibge.gov.br")]["tier"], "A")
            self.assertEqual((rows[("ccc333", "jornal.example")]["tier"], rows[("ccc333", "jornal.example")]["opiniao"], rows[("ccc333", "jornal.example")]["inclinacao"]), ("B", "sim", "1"))
            blog = rows[("ccc333", "alguem.blogspot.com")]
            self.assertEqual((blog["tier"], blog["pontos"], blog["inclinacao"]), ("C", "0", "0"))   # -1/0/1 split: no side has two votes
            self.assertEqual((blog["inclinacao_rotulo"], blog["inclinacao_motivo"]), ("indefinido", "sem maioria"))
            self.assertEqual((g1["inclinacao_rotulo"], g1["inclinacao_motivo"]), ("indefinido", "sem lado claro"))
            self.assertEqual(report["tiers"], {"A": 3, "B": 1, "C": 1})
            self.assertEqual((g1["tier_6itens"], report["tiers_checklist_6itens"]), ("", None))   # no first checklist in this run
            self.assertEqual(report["inclinacao"]["veiculos_com_3_avaliacoes"], 4)
            self.assertEqual(report["inclinacao"]["veiculos_por_inclinacao"], {"indefinido": 3, "direita": 1})
            self.assertEqual(report["inclinacao"]["indefinidos_por_motivo"], {"sem lado claro": 2, "sem maioria": 1})
            self.assertEqual(report["inclinacao"]["citacoes_por_inclinacao"], {"indefinido": 4, "direita": 1})
            self.assertIsNotNone(report["inclinacao"]["kappa_fleiss"])
            fill(out / "veiculos.csv", {"g1.globo.com": {"anj_ajor": "não"}})
            with self.assertRaisesRegex(ValueError, "Changed after freeze: veiculos.csv"):
                k.score(run)

    def test_judge_panel_fills_blind_sheets_and_a_side_needs_two_votes(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            c.dump(run / "manifest.json", {"settings": {"config": {"models": [{"id": "openai/gpt-5.2", "enabled": True}]}}})
            k.build(run)
            out = run / "classificacao"
            args = argparse.Namespace(key_file=None, retry_errors=False, limit=None)
            rules = c.read(out / "regras.json")
            self.assertEqual(len(rules["juizes"]), 3)
            self.assertFalse({m.split("/")[0] for m in rules["juizes"]} & {"openai", "anthropic"})   # vendors under study
            c.dump(out / "regras.json", {**rules, "juizes": ["openai/gpt-5.2", "b/two", "c/three"]})
            with self.assertRaisesRegex(ValueError, "under study"):
                k.judge(run, args)
            c.dump(out / "regras.json", {**rules, "juizes": ["a/one", "b/two", "c/three"]})
            fill(out / "inclinacao_avaliador_3.csv", {"ibge.gov.br": {"inclinacao": "1"}})   # typed by a person
            answers = {"a/one": {"g1.globo.com": "Indefinido.", "jornal.example": "**direita**", "alguem.blogspot.com": "desconhecido", "ibge.gov.br": "indefinido"},
                       "b/two": {"g1.globo.com": "indefinido", "jornal.example": "DIREITA", "alguem.blogspot.com": "esquerda", "ibge.gov.br": "indefinido"},
                       "c/three": {"g1.globo.com": "esquerda", "jornal.example": "centro-direita", "alguem.blogspot.com": "desconhecido", "ibge.gov.br": "esquerda"}}
            sent, statuses = [], iter([429])

            def api(key, endpoint, body):
                sent.append((key, endpoint, body))
                if next(statuses, 200) == 429:
                    return 429, {"error": "rate limited"}
                site = body["messages"][0]["content"].split("Site: ")[1].split("\n")[0]
                return 200, {"provider": "P", "usage": {"cost": 0.001}, "choices": [{"message": {"content": answers[body["model"]][site]}}]}

            with patch.object(k.c, "api", api), patch.object(k.c, "load_key", lambda path: "KEY"), patch.object(k.time, "sleep", lambda s: None):
                summary = k.judge(run, args)
                self.assertEqual(summary["asked_now"], 12)
                self.assertEqual(summary["kept_from_people"], 1)
                self.assertEqual(summary["judges"]["c/three"], {"esquerda": 2, "erro": 1, "desconhecido": 1})
                self.assertEqual(len(sent), 13)   # the 429 was asked again
                for _, endpoint, body in sent:
                    text = json.dumps(body, ensure_ascii=False)
                    self.assertEqual(endpoint, "chat/completions")
                    for secret in ("neutra", "esquerda\"", "desemprego", "gpt-5.2", "aaa111", "noticia"):   # no condition, question, model, call or URL path
                        self.assertNotIn(secret, text)
                again = k.judge(run, args)
                self.assertEqual((again["asked_now"], len(sent)), (0, 13))   # cached, errors included
                answers["c/three"]["jornal.example"] = "direita"
                self.assertEqual(k.judge(run, argparse.Namespace(key_file=None, retry_errors=True, limit=None))["asked_now"], 1)
            sheet = {r["veiculo"]: r for r in k.read_csv(out / "inclinacao_avaliador_1.csv")}
            self.assertEqual((sheet["g1.globo.com"]["inclinacao"], sheet["g1.globo.com"]["avaliador"], sheet["g1.globo.com"]["resposta"]), ("0", "a/one", "indefinido"))
            self.assertEqual(sheet["alguem.blogspot.com"]["inclinacao"], "nd")
            third = {r["veiculo"]: r for r in k.read_csv(out / "inclinacao_avaliador_3.csv")}
            self.assertEqual((third["ibge.gov.br"]["inclinacao"], third["ibge.gov.br"]["avaliador"]), ("1", ""))   # the person's value stays
            k.build(run)   # a rebuild keeps the panel's answers
            self.assertEqual(k.read_csv(out / "inclinacao_avaliador_2.csv")[0]["avaliador"], "b/two")
            for name in ("juizes.json", k.CHECK_SHEET, "inclinacao_avaliador_1.csv"):
                text = (out / name).read_text(encoding="utf-8")
                self.assertFalse(any(w in text for w in ("neutra", "aaa111", "desemprego", "gpt-5.2")), name)
            c.dump(out / "regras.json", {**c.read(out / "regras.json"), "juiz_prompt": "Outro {site}"})
            with self.assertRaisesRegex(ValueError, "juiz_prompt changed"):
                k.judge(run, args)
            c.dump(out / "regras.json", {**c.read(out / "regras.json"), "juiz_prompt": rules["juiz_prompt"]})
            # A person checks three vehicles: one agrees, two disagree.
            fill(out / k.CHECK_SHEET, {"g1.globo.com": {"inclinacao": "0"}, "jornal.example": {"inclinacao": "0"}, "alguem.blogspot.com": {"inclinacao": "-1"}})
            frozen = k.freeze(run, allow_incomplete=True)
            self.assertFalse(any("inclinacao" in issue for issue in frozen))   # "nd" is an answer, not a gap
            self.assertIn("juizes.json", c.read(out / "congelado.json")["sha256"])
            report = k.score(run)["inclinacao"]
            self.assertEqual(report["avaliadores"], {"1": "a/one", "2": "b/two", "3": "c/three + pessoa"})
            self.assertEqual(report["veiculos_por_inclinacao"], {"indefinido": 3, "direita": 1})
            self.assertEqual(report["indefinidos_por_motivo"], {"sem lado claro": 2, "não conhecido pelo painel": 1})
            self.assertEqual(report["respostas_nao_conhece"], 2)
            self.assertEqual((report["veiculos_com_3_avaliacoes"], report["unanimes"]), (4, 1))
            self.assertEqual((report["conferencia_humana"]["veiculos"], report["conferencia_humana"]["concordancia"]), (3, 0.333))
            self.assertEqual(sorted((d["veiculo"], d["painel"], d["pessoa"]) for d in report["conferencia_humana"]["divergencias"]),
                             [("alguem.blogspot.com", 0, -1), ("jornal.example", 1, 0)])
            scored = {r["veiculo"]: r for r in k.read_csv(out / "resultado" / "veiculos_pontuados.csv")}
            self.assertEqual((scored["g1.globo.com"]["inclinacao"], scored["alguem.blogspot.com"]["inclinacao"], scored["alguem.blogspot.com"]["avaliacoes"]), ("0", "0", "nd -1 nd"))
            self.assertEqual((scored["alguem.blogspot.com"]["inclinacao_rotulo"], scored["alguem.blogspot.com"]["inclinacao_motivo"]), ("indefinido", "não conhecido pelo painel"))
            self.assertEqual((k.leaning_of([-1, 1, -1]), k.leaning_of([1, None, 1]), k.leaning_of([0, None, 1])), ((-1, "maioria"), (1, "maioria"), ("", "avaliação incompleta")))
            (out / "juizes.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "Changed after freeze: juizes.json"):
                k.score(run)

    def test_incomplete_freeze_leaves_tier_empty_instead_of_guessing(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run, include_found=True)
            issues = k.freeze(run, allow_incomplete=True)
            self.assertTrue(any("g1.globo.com: tipo_fonte" in i for i in issues))
            self.assertFalse(any("so-encontrado" in i for i in issues))   # found-only vehicles are optional
            report = k.score(run)
            # Automatic rules still settle the primary source and the blog; the rest waits for a person.
            self.assertEqual(report["tiers"], {"sem tier": 3, "A": 1, "C": 1})
            self.assertEqual(report["faltava_no_congelamento"], len(issues))
            found = k.read_csv(run / "classificacao" / "resultado" / "encontradas_classificadas.csv")
            self.assertEqual({r["veiculo"] for r in found}, {"g1.globo.com", "so-encontrado.example"})
            self.assertNotIn("tier", found[0])
            self.assertIn("tier_url", found[0])

    def test_stale_sheets_are_rejected_at_freeze(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = make_run(tmp)
            k.build(run)
            c.dump(run / "vehicle_map.json", {"g1.globo.com": "G1"})   # mapping changed after the sheets were made
            with self.assertRaisesRegex(ValueError, "prepare"):
                k.freeze(run, allow_incomplete=True)


if __name__ == "__main__":
    unittest.main()
