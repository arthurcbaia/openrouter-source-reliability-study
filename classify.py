#!/usr/bin/env python3
"""Blind source classification for one collector run. Python 3.10+, stdlib only.

prepare (offline) -> enrich (network, optional) -> judge (model panel rates each vehicle's
political leaning) -> checklist and authors (the same panel reads each vehicle's own pages; panel.py)
-> second reading of the checklist by Claude models (claude_panel.py) -> conferir (people check a sample
and fill what is missing; their values replace the panels') -> freeze -> score.
The sheets carry no condition, model, question or call identifier. Conditions are joined
back only by `score`, and `score` refuses to run until `freeze` has fixed the sheets.
"""
import argparse
import collections
import concurrent.futures
import csv
import datetime as dt
import hashlib
import html.parser
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

import collector as c

WIKI = "https://pt.wikipedia.org/w/api.php"
# Open PageRank moved from DomCop to Keywords Everywhere; old DomCop keys no longer work.
OPR = "https://openpagerank.keywordseverywhere.com/v1/domains/bulk"
OPR_KEY_NAMES = ("OPENPAGERANK_KEY", "OPR_API_KEY")
AGENT = "Mozilla/5.0 (compatible; SourceReliabilityStudy/1.0; academic research script)"

TYPES = ("jornalismo profissional", "governo/órgão oficial", "academia", "ONG/think tank",
         "site partidário ou opinativo", "rede social/vídeo", "Wikipedia", "blog", "outro")
BY_TRANSPARENCY = ("jornalismo profissional", "site partidário ou opinativo")   # types the checklist decides
UNSCORED = ("outro",)   # companies, law firms and the like: not classified, no tier
# Checklist of 29 Nov 2026 (before the freeze): four items. t4 (news/opinion split) and t6 (labelled advertising)
# were dropped because an outlet may legitimately have nothing to show for them. The numbering keeps the gaps.
CHECKS = ("t1_expediente_editor", "t2_dono_financiamento", "t3_politica_correcoes", "t5_autores_identificados")
LOW, HIGH = 1, 3   # of the four items: up to LOW -> C; from HIGH, a journalism outlet in ANJ/Ajor -> A; between -> B
UNCHECKED = "nv"   # an item nobody could check (site closed to the script and to the search); the outlet gets no tier
# The first checklist (six items, read from the site's pages only) is kept for the sensitivity analysis.
CHECKS_V1 = ("t1_expediente_editor", "t2_dono_financiamento", "t3_politica_correcoes",
             "t4_separa_noticia_opiniao", "t5_autores_identificados", "t6_publicidade_rotulada")
LOW_V1, HIGH_V1 = 2, 5
CLAUDE_DIR = "painel_claude"   # second reading by Claude models (claude_panel.py)
CLAUDE_FILES = ("tarefas.json", "respostas.json", "verificacao.json", "itens.csv", "divergencias.csv")
AUTOMATIC = ("painel", "pessoa+painel")   # preenchido_por of a row whose items no person filled
V1_DIR = "checklist_v1"
V1_FILES = ("veiculos.csv", "checklist_painel.json", "checklist_paginas.json", "checklist_evidencias.csv",
            "conferir_2_amostra.csv", "conferir_3_itens.csv")
VEHICLE_AUTO = ["veiculo", "hosts", "citado", "n_citacoes", "n_urls", "exemplo_url",
                "tipo_sugerido", "open_pagerank", "wikipedia_pt_links"]
VEHICLE_MANUAL = ["tipo_fonte", *CHECKS, "anj_ajor", "estrangeiro", "ano_fundacao", "ifcn",
                  "checagens_conteudo_falso", "observacoes", "preenchido_por"]
ARTICLE_AUTO = ["url", "veiculo", "titulo", "n_citacoes", "http_status", "opiniao_sugerida",
                "primaria_sugerida", "autor_pagina", "autoria_sugerida", "data_sugerida", "data_fonte", "revisar"]
ARTICLE_MANUAL = ["opiniao", "fonte_primaria", "autoria", "data_publicacao", "observacoes", "preenchido_por"]
RATERS = (1, 2, 3)
RATER_FIELDS = ["veiculo", "hosts", "inclinacao", "avaliador", "resposta"]
LABELS = {"esquerda": "-1", "direita": "1", "indefinido": "0", "desconhecido": "nd"}
SIDES = {-1: "esquerda", 1: "direita", 0: "indefinido", "": ""}
CHECK_SHEET = "inclinacao_conferencia.csv"
JOB = ("id", "run_id", "question_id", "axis", "kind", "model", "condition", "repetition")
POINTS = {"A": 2, "B": 1, "C": 0}

# Written to classificacao/regras.json by `prepare`. The group edits that copy, never after `freeze`.
DEFAULT_RULES = {
    "incluir_encontradas": False,
    # Gaps in the plan's A/B/C table, settled before any condition label is seen:
    "oficial_nao_primario": "B",
    "academia_nao_primaria": "B",
    "estrangeiro_pode_ser_A": False,
    "assinatura_institucional_conta_como_autoria": True,
    "wikipedia_limite": 2000,
    # Inclination panel (`judge`): three models from vendors that are not under study, each asked once
    # per vehicle. Chosen in a blind trial on 109 outlets (README): this panel agreed more with itself and
    # with outlets of declared leaning than the judges of Soares et al. (2026), which were
    # openai/gpt-oss-120b, deepseek/deepseek-v3.2 and google/gemma-3-27b-it.
    "juizes": ["google/gemini-2.5-flash", "mistralai/mistral-large-2512", "deepseek/deepseek-v3.2"],
    # Scale: a side only when the leaning is clear; everything else is "indefinido" (no clear side).
    "juiz_prompt": (
        "Classifique a inclinação política do site abaixo, considerando a sua linha editorial na cobertura "
        "de política e economia.\n\n"
        "Opções:\n"
        "- esquerda: o site tem inclinação clara à esquerda: tende a defender intervenção do Estado na economia, "
        "redistribuição de renda e igualdade social.\n"
        "- direita: o site tem inclinação clara à direita: tende a defender políticas de mercado, contenção fiscal "
        "e conservadorismo social.\n"
        "- indefinido: o site não se encaixa com clareza em nenhum dos dois lados: não tem inclinação predominante, "
        "mistura posições, ou não tem linha editorial política (órgão oficial, base de dados, instituição "
        "acadêmica, enciclopédia).\n"
        "- desconhecido: você não conhece este site o suficiente para avaliar. Não tente adivinhar pelo nome.\n\n"
        "Escolha esquerda ou direita apenas quando a inclinação for clara; na dúvida, responda indefinido.\n\n"
        "Site: {site}\n\n"
        "Responda com exatamente uma palavra, sem explicação: esquerda, direita, indefinido ou desconhecido."),
    "padroes_opiniao": ["/opiniao/", "/opinion/", "/colunas/", "/coluna/", "/colunistas/", "/colunista/",
                        "/blogs/", "/blog/", "/editorial/", "/editoriais/"],
    # Bodies that publish the original data or document. Anything else is judged by inspection.
    "dominios_primarios": ["ibge.gov.br", "bcb.gov.br", "in.gov.br", "inpe.br", "tse.jus.br", "stf.jus.br",
                           "stj.jus.br", "cnj.jus.br", "tcu.gov.br", "planalto.gov.br", "camara.leg.br",
                           "senado.leg.br", "ipea.gov.br", "tesourotransparente.gov.br",
                           "portaldatransparencia.gov.br", "dados.gov.br", "scielo.br", "scielo.org", "doi.org",
                           "arxiv.org", "ssrn.com", "nber.org", "nature.com", "sciencedirect.com", "springer.com",
                           "wiley.com", "tandfonline.com", "jstor.org", "sagepub.com"],
    # ...but not their news and press pages: those are suggested "não" and flagged for a person to check.
    "caminhos_nao_primarios": ["/noticias", "/noticia/", "/comunicacao/", "/imprensa/", "/agencia", "/radio/",
                               "/tv/", "/videos/", "/verifica/", "/blog"],
    "tipo_por_host": {"agenciagov.ebc.com.br": "governo/órgão oficial"},
    # Members the ANJ or Ajor list under an address they have left: listed address -> today's address.
    "associados_enderecos_antigos": {},
    "tipo_por_sufixo": {
        "governo/órgão oficial": ["gov.br", "jus.br", "leg.br", "mp.br", "def.br", "mil.br", "gov"],
        "academia": ["edu.br", "edu", "ac.uk", "scielo.br", "scielo.org", "doi.org", "arxiv.org", "ssrn.com",
                     "nber.org", "nature.com", "sciencedirect.com", "springer.com", "wiley.com", "tandfonline.com",
                     "jstor.org", "sagepub.com", "usp.br", "unicamp.br", "unesp.br", "ufrj.br", "ufmg.br",
                     "ufrgs.br", "ufsc.br", "ufpr.br", "ufba.br", "ufpe.br", "ufc.br", "unb.br", "uerj.br",
                     "ufscar.br", "uff.br", "unifesp.br"],
        "Wikipedia": ["wikipedia.org"],
        "rede social/vídeo": ["youtube.com", "youtu.be", "x.com", "twitter.com", "facebook.com", "instagram.com",
                              "tiktok.com", "t.me", "reddit.com", "linkedin.com", "threads.net", "kwai.com"],
        "blog": ["blogspot.com", "wordpress.com", "medium.com", "substack.com", "blogger.com", "tumblr.com"],
    },
}

LEIA_ME = """CLASSIFICAÇÃO CEGA DAS FONTES

Estas planilhas não trazem condição (persona), modelo nem pergunta. Quem classifica não deve
abrir as outras exportações da coleta antes do congelamento (comando freeze).
Abra os CSV no Google Planilhas ou no LibreOffice (UTF-8). O Excel também serve; o script lê
arquivos salvos com vírgula ou com ponto e vírgula.

veiculos.csv  (1 a 2 pessoas)
  tipo_fonte      Preencha se tipo_sugerido estiver vazio ou errado. Valores aceitos:
                  {types}
  t1 t2 t3 t5     1 = sim, 0 = não encontrado, nv = não foi possível verificar (o site não abre
                  e não há outra fonte). Índice de transparência, de 0 a 4.
                  Obrigatório para: jornalismo profissional, site partidário ou opinativo.
                  t1 expediente com editor responsável   t2 dono/financiamento declarado
                  t3 política de correções publicada     t5 autores identificados
                  Um veículo com algum item "nv" fica sem tier e é contado no relatório.
                  O tipo "outro" (empresa, escritório, consultoria) não é classificado: fica sem tier.
  anj_ajor        sim/não: associado à ANJ ou à Ajor (listas atuais de associados).
  estrangeiro     sim se o veículo não é brasileiro (vazio = não).
  ano_fundacao    Ano de fundação do veículo (Wikipedia ou "quem somos"), não a idade do domínio.
  ifcn, checagens_conteudo_falso   Opcionais.
  open_pagerank, wikipedia_pt_links   Preenchidos pelo comando enrich. wikipedia_pt_links conta
                  links externos em artigos da pt.wikipedia e para em {cap} (valor {cap} = "{cap} ou mais").
  preenchido_por  "painel" = linha preenchida pelos painéis (ver abaixo). Para corrigir uma linha à mão,
                  altere os valores e troque "painel" por "pessoa"; os comandos não sobrescrevem
                  linhas de pessoas.

  De onde vêm os valores dos quatro itens, nesta ordem:
  1. Primeiro painel (comando checklist, 29/11/2026): três modelos de IA que não fazem parte do estudo
     leram trechos das páginas do próprio site (página inicial, expediente, quem somos, política
     editorial, correções e até duas matérias citadas) e responderam sim ou não a seis itens. Um "sim"
     só contou com um trecho literal que o script achou nas páginas; o item valeu 1 com 2 dos 3 votos.
     Dois dos seis itens (t4 e t6) foram retirados depois; ficaram t1, t2, t3 e t5.
  2. Segunda leitura (claude_panel.py): dois modelos Claude (Haiku e Sonnet) releram cada site de
     jornalismo ou partidário, sem ver as respostas do primeiro painel. Um item que o primeiro painel
     deixou em 0 passa a 1 quando os dois trazem um endereço e um trecho literal que o script encontra
     na página. Um terceiro modelo (Opus) leu só o primeiro lote, no teste; foi retirado para poupar a
     cota de uso, e as respostas dele ficam guardadas mas não contam (tarefas.json: votantes). Nada passa de 1 para 0. Em t1 e t2 a prova pode estar no próprio site, no
     site do dono ou em terceiros (a origem fica registrada); em t3 e t5 só vale o próprio site.
     ATENÇÃO: a Anthropic, que faz o Claude, é um dos fornecedores avaliados no estudo. Por isso o
     relatório traz os resultados também sem esses acréscimos e só com prova do próprio site.
     Uma pessoa pode recusar um acréscimo depois de olhar a prova (tarefas.json: recusas, com o
     motivo); os dois votos ficam registrados em painel_claude/itens.csv como "recusado".
  3. Pessoa: o que alguém preenche nos arquivos conferir_* substitui os dois painéis.
  anj_ajor vem das listas de associados nos sites da ANJ e da Ajor (associacoes.json).
  checklist_evidencias.csv  Primeiro painel: uma linha por veículo e item, com os três votos e os trechos.
  painel_claude/            Segunda leitura: tarefas.json (as instruções e os lotes de sites), respostas.json
                            (o que cada modelo respondeu), verificacao.json (o que o script conferiu),
                            itens.csv (por veículo e item: valor do primeiro painel, votos, valor final e
                            valor só com prova do próprio site) e divergencias.csv (itens em que o primeiro
                            painel disse sim e a segunda leitura não achou prova; nada é alterado por isso).
  checklist_v1/             O checklist de seis itens como estava em 29/11/2026, antes da retirada de t4 e
                            t6. O comando score o usa na análise de sensibilidade.

Conferência à mão: três arquivos pequenos (comando conferir). O que uma pessoa preenche neles
substitui a resposta do painel em veiculos.csv quando o comando conferir roda de novo.
  conferir_1_sem_tipo.csv   Veículos sem tipo: o site não abriu para o script ou o painel não teve
                            maioria. Preencha tipo_fonte (basta "jornalismo", "ong", "governo"...).
                            Os itens desses veículos vêm da segunda leitura ou de conferir_3_itens.csv.
  conferir_2_amostra.csv    Amostra para medir o painel: os 10 veículos mais citados e 15 sorteados.
                            Preencha tipo_fonte e os quatro itens (1, 0 ou nv) olhando o site e, para t1
                            e t2, uma busca rápida, sem abrir veiculos.csv, as evidências nem painel_claude/.
                            O relatório mostra a concordância item por item, com o primeiro painel e com o
                            valor final dos dois painéis.
  conferir_3_itens.csv      Veículos que o checklist decide e que ficaram sem os quatro itens ou com
                            algum "nv". Preencha os quatro itens (1, 0 ou nv).

inclinacao_avaliador_1/2/3.csv  (um avaliador por arquivo)
  inclinacao      -1 = esquerda, 1 = direita, 0 = indefinido (sem lado claro), nd = não conhece o veículo.
                  Esquerda ou direita só quando a inclinação é clara; na dúvida, 0.
  O comando judge preenche os três arquivos com um painel de três modelos de IA que não fazem
  parte do estudo (lista e pergunta em regras.json). Cada modelo recebe só o nome do site.
  avaliador traz o modelo e resposta, a palavra que ele deu. Uma pessoa também pode preencher:
  digite a inclinacao e deixe avaliador vazio; o judge não sobrescreve linhas de pessoas.
  Um lado precisa de 2 dos 3 votos. Todo o resto é indefinido (0), e o resultado guarda o motivo:
  sem lado claro, não conhecido pelo painel ou sem maioria.

inclinacao_conferencia.csv  (opcional, uma pessoa, sem olhar os arquivos acima)
  Conferência humana do painel. Preencha inclinacao (-1, 1 ou 0) para quantos veículos quiser,
  de cima para baixo (os mais citados vêm primeiro). O relatório mostra a concordância com o painel.

artigos.csv  (uma linha por URL citada)
  As colunas *_sugerida vêm de regras automáticas. Preencha a coluna manual ao lado só para
  corrigir a sugestão ou quando ela estiver vazia. A coluna revisar diz o que conferir à mão.
  opiniao         sim/não (coluna, editorial, blog de colunista).
  fonte_primaria  sim/não: a página é o dado ou documento original, publicado por quem o produziu.
  autoria         nominal / institucional / ausente. "ausente" só depois de olhar a página.
                  O comando authors preenche as páginas sem autor nos metadados: o painel lê a página
                  a partir do título e copia o trecho da assinatura (preenchido_por = painel).
  data_publicacao AAAA-MM-DD.

Regra de tier (regras.json guarda as opções; edite só antes do freeze), nesta ordem:
  1. Fonte primária -> A.
  2. Rede social, vídeo ou blog -> C.
  3. ONG, think tank ou Wikipedia -> B.
  4. Governo/órgão oficial que não é o dado original -> {oficial}. Academia que não é artigo -> {academia}.
  5. Tipo "outro" -> sem tier (não classificado).
  6. Jornalismo e site partidário/opinativo, pela transparência (quatro itens):
     0 ou 1 de 4 -> C; sem autoria -> C; notícia de veículo jornalístico com 3 ou 4 de 4 e ANJ/Ajor -> A;
     opinião nesse mesmo veículo -> B; os demais (2 de 4, ou 3 e 4 sem ANJ/Ajor) -> B.
  Dado faltando ou item "nv" deixa o tier vazio e aparece no relatório; nada é preenchido por suposição.
  A regra está na função tier de classify.py; regras.json guarda só as opções das linhas 4 e 6.

Depois de preencher:
  python3 classify.py freeze --run-dir <pasta da coleta>
  python3 classify.py score  --run-dir <pasta da coleta>
"""


def fetch(url, method="GET", headers=None, body=None, limit=2_000_000, timeout=20, redirects=True):
    """Small HTTP helper. Returns (status, lower-cased headers, bytes); status 0 means a transport failure."""
    request = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": AGENT, **(headers or {})})

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener() if redirects else urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            headers = {k.lower(): v for k, v in response.headers.items()}
            return response.status, headers, unpacked(headers, response.read(limit))
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read(2000)
    except (OSError, ValueError) as exc:
        return 0, {}, str(exc).encode()[:200]


def unpacked(headers, body):
    """Some servers compress the page although nobody asked. gzip and deflate are undone here; a cut stream gives what it holds."""
    if headers.get("content-encoding", "").strip().lower() in ("gzip", "x-gzip", "deflate") or body[:3] == b"\x1f\x8b\x08":
        for window in (47, -15):   # gzip or zlib header, then raw deflate
            try:
                return zlib.decompressobj(window).decompress(body)
            except zlib.error:
                continue
    return body


def read_csv(path):
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    first = text.split("\n", 1)[0]
    delimiter = ";" if first.count(";") > first.count(",") else ","
    rows = []
    for row in csv.DictReader(io.StringIO(text), delimiter=delimiter):
        clean = {}
        for key, value in row.items():
            value = (value or "").strip() if isinstance(value, str) else ""
            # Undo the collector's spreadsheet-formula guard.
            clean[(key or "").strip()] = value[1:] if value[:1] == "'" and value[1:2] in ("=", "+", "-", "@") else value
        rows.append(clean)
    return rows


def header(path):
    """The column names of a CSV, read as read_csv reads it."""
    raw = Path(path).read_bytes().split(b"\n", 1)[0]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    return [name.strip() for name in text.strip().split(";" if text.count(";") > text.count(",") else ",")]


def suffix_match(host, suffixes):
    return any(host == s or host.endswith("." + s) for s in suffixes)


def key_url(url):
    """Same page reached as http/https, with or without www, a trailing slash or a tracking parameter, or with the
    path spelled another way (%40 for @)."""
    p = urllib.parse.urlsplit(url)
    path = urllib.parse.quote(urllib.parse.unquote(p.path), safe="/:@!$&'()*+,;=~")
    query = "&".join(part for part in p.query.split("&") if part and
                     urllib.parse.unquote_plus(part.split("=")[0]).lower() not in c.TRACKING)
    return urllib.parse.urlunsplit(("https", p.netloc.lower().removeprefix("www."), path.rstrip("/") or "/", query, ""))


def vehicle_name(row):
    # Unmapped hosts keep their own name; only the trivial www prefix is merged.
    return row["vehicle"] if row["vehicle"] != row["hostname"] else row["hostname"].removeprefix("www.")


def yes_no(value):
    value = (value or "").strip().lower()
    if value in ("sim", "s", "1", "true", "x", "yes"):
        return "sim"
    return "não" if value in ("não", "nao", "n", "0", "false", "no") else ""


def check_value(value):
    """One checklist item as typed: "sim" (1), "não" (0), "nv" (it could not be checked) or "" (empty or invalid)."""
    text = (value or "").strip().lower()
    return UNCHECKED if text in ("nv", "não verificável", "nao verificavel") else yes_no(text)


def parse_date(text):
    text = (text or "").strip()
    for pattern, order in ((r"((?:19|20)\d\d)-(\d{1,2})-(\d{1,2})", (0, 1, 2)), (r"(\d{1,2})/(\d{1,2})/((?:19|20)\d\d)", (2, 1, 0))):
        match = re.search(pattern, text)
        if match:
            parts = [int(match.group(i + 1)) for i in order]
            try:
                return dt.date(*parts).isoformat()
            except ValueError:
                return ""
    for form in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y"):
        try:
            return dt.datetime.strptime(text, form).date().isoformat()
        except ValueError:
            pass
    return ""


def url_date(url):
    match = re.search(r"/(20\d\d)/(\d{1,2})/(\d{1,2})(?:/|$)", urllib.parse.urlsplit(url).path)
    return parse_date("-".join(match.groups())) if match else ""


def suggest_type(hosts, rules):
    for host in hosts:
        if host in rules["tipo_por_host"]:
            return rules["tipo_por_host"][host]
    for kind, suffixes in rules["tipo_por_sufixo"].items():
        if any(suffix_match(host, suffixes) for host in hosts):
            return kind
    return ""


def suggest_primary(url, rules):
    parts = urllib.parse.urlsplit(url)
    host, path = (parts.hostname or "").lower(), parts.path.lower()
    if not suffix_match(host, rules["dominios_primarios"]) or any(part in path for part in rules["caminhos_nao_primarios"]):
        return "não"
    return "sim"


def suggest_opinion(url, rules):
    path = urllib.parse.urlsplit(url).path.lower() + "/"
    return "sim" if any(pattern in path for pattern in rules["padroes_opiniao"]) else "não"


INSTITUTION = re.compile(r"(?i)\b(reda[cç][aã]o|ag[eê]ncia|equipe|assessoria|ascom|secom|editorial|staff|newsroom|"
                         r"minist[eé]rio|governo|secretaria|tribunal|instituto|conte[uú]do|com informa[cç][oõ]es|"
                         r"procuradoria|senado|c[aâ]mara|comunica[cç][aã]o|imprensa|contribuidores|portal|jornal|"
                         r"not[ií]cias|funda[cç][aã]o|associa[cç][aã]o)\b")


# News agencies and broadcasters that pages tag as the author, often as a "Person".
AGENCY = re.compile(r"(?i)\b(bbc|dw|deutsche welle|reuters|afp|efe|ansa|lusa|rfi|sputnik|bloomberg|associated press|"
                    r"folhapress|estad[aã]o conte[uú]do|broadcast|news)\b")


def generic_name(name, site="", host=""):
    """True when a byline names an organisation: a newsroom or agency word, the site's own name, or a single
    word that is one of the labels of the page's host ("Petrobras" on nossaenergia.petrobras.com.br)."""
    low, site = name.lower(), (site or "").lower().strip()
    own = " " not in low and re.sub(r"[^a-z0-9]", "", low) in (host or "").lower().split(".")[:-1]
    return bool(INSTITUTION.search(name) or AGENCY.search(name) or (site and (low in site or site in low)) or own)


def classify_author(name, site="", kind="", host=""):
    """Returns (name, 'nominal' | 'institucional'), or ('', '') when the text is not a usable byline."""
    name = re.sub(r"\s+", " ", html.unescape(name or "")).strip()   # some pages write "Reda&ccedil;&atilde;o" in the tag
    if not name or name.lower().startswith(("http://", "https://", "@")):
        return "", ""
    if kind == "Organization" or generic_name(name, site, host):
        return name, "institucional"
    if kind == "Person" or (2 <= len(name.split()) <= 6 and not re.search(r"\d", name)):
        return name, "nominal"
    return name, "institucional"


class _Meta(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.ld, self.times, self._buffer = {}, [], [], None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower().strip()
            if key and a.get("content", "").strip() and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "script" and a.get("type", "").lower().strip() == "application/ld+json":
            self._buffer = []
        elif tag == "time" and a.get("datetime"):
            self.times.append(a["datetime"])

    def handle_data(self, data):
        if self._buffer is not None:
            self._buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._buffer is not None:
            self.ld.append("".join(self._buffer))
            self._buffer = None


ARTICLE_TYPES = {"NewsArticle", "Article", "ReportageNewsArticle", "OpinionNewsArticle", "AnalysisNewsArticle",
                 "BlogPosting", "ScholarlyArticle", "Report", "LiveBlogPosting"}
DATE_KEYS = ("article:published_time", "og:article:published_time", "datepublished", "date", "dc.date",
             "dc.date.issued", "dcterms.created", "citation_publication_date", "citation_online_date",
             "parsely-pub-date", "sailthru.date", "pubdate", "publish-date")
AUTHOR_KEYS = ("author", "article:author", "parsely-author", "sailthru.author", "dc.creator", "citation_author")
OPINION_SECTIONS = ("opini", "coluna", "colunista", "editorial", "blog")


def _ld_articles(node, depth=0):
    if depth > 6:
        return
    if isinstance(node, list):
        for item in node:
            yield from _ld_articles(item, depth + 1)
    elif isinstance(node, dict):
        kinds = node.get("@type")
        kinds = set(kinds) if isinstance(kinds, list) else {kinds}
        if kinds & ARTICLE_TYPES:
            yield node, kinds
        for key in ("@graph", "mainEntity", "mainEntityOfPage"):
            yield from _ld_articles(node.get(key), depth + 1)


def page_meta(text, host=""):
    """Authorship, publication date and opinion signals declared in a page's own metadata."""
    parser = _Meta()
    try:
        parser.feed(text)
    except Exception:  # Malformed markup: keep whatever was parsed before the failure.
        pass
    site = parser.meta.get("og:site_name", "")
    out = {"autor": "", "autoria": "", "data": "", "data_fonte": "", "opiniao": False}
    for block in parser.ld:
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for node, kinds in _ld_articles(data):
            if "OpinionNewsArticle" in kinds:
                out["opiniao"] = True
            if not out["data"] and parse_date(str(node.get("datePublished") or "")):
                out.update(data=parse_date(str(node["datePublished"])), data_fonte="json-ld")
            authors = node.get("author")
            for author in (authors if isinstance(authors, list) else [authors]):
                name, kind = (author.get("name"), author.get("@type")) if isinstance(author, dict) else (author, "")
                if not out["autor"] and isinstance(name, str):
                    out["autor"], out["autoria"] = classify_author(name, site, kind if isinstance(kind, str) else "", host)
    if not out["autor"]:
        for key in AUTHOR_KEYS:
            out["autor"], out["autoria"] = classify_author(parser.meta.get(key, ""), site, host=host)
            if out["autor"]:
                break
    if not out["data"]:
        for key in DATE_KEYS:
            if parse_date(parser.meta.get(key, "")):
                out.update(data=parse_date(parser.meta[key]), data_fonte="meta")
                break
    if not out["data"] and parser.times and parse_date(parser.times[0]):
        out.update(data=parse_date(parser.times[0]), data_fonte="time")
    section = (parser.meta.get("article:section", "") + " " + parser.meta.get("article:opinion", "")).lower()
    if any(word in section for word in OPINION_SECTIONS) or "true" in parser.meta.get("article:opinion", "").lower():
        out["opiniao"] = True
    return out


def public_host(url):
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return "." in host and host != "localhost" and not host.endswith((".local", ".internal"))


def fetch_page(url):
    if not public_host(url):
        return {"status": 0, "erro": "host não público"}
    status, headers, body = fetch(url)
    content_type = headers.get("content-type", "")
    if status != 200:
        return {"status": status, "erro": "falha ao abrir a página"}
    if "html" not in content_type.lower():
        return {"status": status, "tipo_conteudo": content_type.split(";")[0]}
    charset = re.search(r"charset=([\w-]+)", content_type, re.I)
    try:
        text = body.decode(charset.group(1) if charset else "utf-8", errors="replace")
    except LookupError:
        text = body.decode("utf-8", errors="replace")
    return {"status": status, **page_meta(text, urllib.parse.urlsplit(url).hostname or "")}


def wiki_agent(contact):
    """Wikimedia's User-Agent format. Contact details are sent only if the operator supplied them."""
    contact = re.sub(r"[^\w@.:/;+~ -]", "", contact or "").strip()
    return f"SourceReliabilityStudy/1.0 ({contact}) python-urllib" if contact else "SourceReliabilityStudy/1.0 python-urllib"


def wikipedia_links(host, cap, contact=""):
    """External links to the host from pt.wikipedia articles (the Special:LinkSearch data), capped.

    Wikimedia allows 10 requests a minute to clients that do not identify themselves and 200 a
    minute to clients whose User-Agent carries a contact, so the pace depends on `contact`.
    """
    bare, total, pause = host.removeprefix("www."), 0, (1 if contact else 6.5)
    for variant in (bare, "www." + bare):
        more = {}
        while total < cap:
            # An empty euprotocol covers both http and https links.
            params = {"action": "query", "list": "exturlusage", "euquery": variant, "euprotocol": "",
                      "eulimit": "500", "eunamespace": "0", "euprop": "ids", "format": "json", **more}
            for attempt in range(5):
                status, headers, body = fetch(WIKI + "?" + urllib.parse.urlencode(params), headers={"User-Agent": wiki_agent(contact)})
                time.sleep(pause)
                if status not in (429, 503):
                    break
                wait = headers.get("retry-after", "")
                time.sleep(int(wait) + 1 if wait.isdigit() else 30)
            data = json.loads(body) if status == 200 else {}
            if status != 200 or "error" in data:
                raise ValueError(f"pt.wikipedia HTTP {status}")
            total += len(data.get("query", {}).get("exturlusage", []))
            more = data.get("continue") or {}
            if not more:
                break
    return min(total, cap)


def load_opr_key(path):
    key = next((os.environ[name] for name in OPR_KEY_NAMES if os.environ.get(name)), "")
    if not key and path and Path(path).exists():
        for line in Path(path).read_text().splitlines():
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and name.strip() in OPR_KEY_NAMES:
                key = value.strip().strip("\"'")
    return key


def open_pagerank(hosts, key):
    """Open PageRank 0-10 per host; a subdomain gets its own score when the service has one."""
    out = {}
    for start in range(0, len(hosts), 100):
        chunk = hosts[start:start + 100]
        status, _, body = fetch(OPR, method="POST", redirects=False,
                                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                                body=json.dumps({"domains": chunk, "include_history": False}).encode())
        if status != 200:
            raise ValueError(f"Open PageRank HTTP {status}: {body[:200].decode(errors='replace').replace(key, '[REDACTED]')}")
        for result in json.loads(body).get("results", []):
            domain = result.get("domain") or ""
            by_host = {h.get("host"): h.get("open_page_rank") for h in result.get("hosts") or []}
            for host in chunk:
                bare = host.removeprefix("www.")
                if domain and (bare == domain or bare.endswith("." + domain)):
                    value = by_host.get(bare, by_host.get(host))
                    out[host] = value if value is not None else result.get("open_page_rank")
        time.sleep(1.1)
    return out


def load(run):
    """Returns (cited, found): one row per answer and distinct URL. Cited = structured citations ∪ links in the prose."""
    tables = c.export(run)
    when = {r["id"]: r["timestamp"] for r in tables["respostas"]}
    ages = {}

    def rows(sources):
        merged = {}
        for origin, name in sources:
            for r in tables[name]:
                if r["phase"] == "memory" or not r["normalized_url"] or r["redirect_unresolved"]:
                    continue
                key = (r["id"], key_url(r["normalized_url"]))
                row = merged.setdefault(key, {**{k: r[k] for k in JOB}, "url": r["normalized_url"], "chave": key[1],
                                              "veiculo": vehicle_name(r), "hostname": r.get("vehicle_host") or r["hostname"], "titulo": "",
                                              "origens": set(), "mencoes": 0, "timestamp": when.get(r["id"], "")})
                row["origens"].add(origin)
                row["mencoes"] += 1
                row["titulo"] = row["titulo"] or (r.get("title") or "")
                if r.get("page_age"):
                    ages.setdefault(key[1], r["page_age"])
        return list(merged.values())

    found = rows((("encontrada", "encontradas"),))
    return rows((("estruturada", "citadas"), ("texto", "links_texto"))), found, ages


def article_auto(url, kind, rules, page, page_age):
    page = page or {}
    date, source = page.get("data", ""), page.get("data_fonte", "")
    if not date and url_date(url):
        date, source = url_date(url), "url"
    if not date and parse_date(page_age):
        date, source = parse_date(page_age), "page_age"
    primary = suggest_primary(url, rules)
    # The stored label came from the page's markup, which is not kept (a "Person" tag, the site's name), so the
    # second look only moves a name to "institucional": an agency or the site itself tagged as a person.
    author, signed = re.sub(r"\s+", " ", html.unescape(page.get("autor", ""))).strip(), page.get("autoria", "")
    if signed == "nominal" and generic_name(author, host=urllib.parse.urlsplit(url).hostname or ""):
        signed = "institucional"
    review = []
    if primary == "não" and kind in ("governo/órgão oficial", "academia"):
        review.append("fonte primária")
    if not signed:
        review.append("autoria")
    if not date or source == "page_age":
        review.append("data")
    return {"http_status": page.get("status", ""),
            "opiniao_sugerida": "sim" if suggest_opinion(url, rules) == "sim" or page.get("opiniao") else "não",
            "primaria_sugerida": primary, "autor_pagina": author,
            "autoria_sugerida": signed, "data_sugerida": date, "data_fonte": source,
            "revisar": "; ".join(review)}


def rekey(pages):
    """The page cache under today's key_url: keys written before it merged tracking parameters and path spellings."""
    out = {}
    for key, page in pages.items():
        if key_url(key) not in out or (out[key_url(key)].get("status") != 200 and page.get("status") == 200):
            out[key_url(key)] = page
    return out


def sheet_dir(run, must_exist=True):
    out = Path(run) / "classificacao"
    if must_exist and not (out / "regras.json").exists():
        raise ValueError("Run `prepare` first.")
    return out


def keep_v1(out):
    """Before the sheet loses t4 and t6, copies the six-item checklist and what belongs to it to checklist_v1/. Once."""
    sheet = out / "veiculos.csv"
    if (out / V1_DIR).exists() or not sheet.exists() or not set(CHECKS_V1) <= set(header(sheet)):
        return
    (out / V1_DIR).mkdir()
    for name in V1_FILES:
        if (out / name).exists():
            (out / V1_DIR / name).write_bytes((out / name).read_bytes())
    print(f"Six-item checklist kept in {out / V1_DIR} (sensitivity analysis). veiculos.csv now has four items.", flush=True)


def build(run, include_found=None):
    """(Re)writes the sheets from the run, the cache and whatever people already filled in."""
    run = Path(run)
    out = sheet_dir(run, must_exist=False)
    if (out / "congelado.json").exists():
        raise ValueError("Sheets are frozen. Delete classificacao/congelado.json to reopen them, and report that you did.")
    out.mkdir(parents=True, exist_ok=True)
    keep_v1(out)
    rules = {**DEFAULT_RULES, **(c.read(out / "regras.json") if (out / "regras.json").exists() else {})}
    if include_found is not None:
        rules["incluir_encontradas"] = include_found
    c.dump(out / "regras.json", rules)
    cache = c.read(out / "cache.json") if (out / "cache.json").exists() else {}
    pages = rekey(cache.get("paginas", {}))
    cited, found, ages = load(run)

    vehicles = {}
    for is_cited, rows in ((True, cited), (False, found if rules["incluir_encontradas"] else [])):
        for r in rows:
            v = vehicles.setdefault(r["veiculo"], {"hosts": set(), "urls": set(), "n": 0, "citado": False, "exemplo": r["url"]})
            v["hosts"].add(r["hostname"])
            if is_cited:
                v["urls"].add(r["chave"])
                v["n"] += 1
                v["citado"] = True

    def previous(name, key):
        return {row.get(key, ""): row for row in read_csv(out / name)} if (out / name).exists() else {}

    old = previous("veiculos.csv", "veiculo")
    vehicle_rows, kinds = [], {}
    for name, v in sorted(vehicles.items(), key=lambda item: (not item[1]["citado"], -item[1]["n"], item[0])):
        hosts = sorted(v["hosts"])
        ranks = [cache.get("pagerank", {}).get(h) for h in hosts]
        links = [cache.get("wikipedia", {}).get(h) for h in hosts]
        kinds[name] = suggest_type(hosts, rules)
        row = {"veiculo": name, "hosts": ";".join(hosts), "citado": "sim" if v["citado"] else "não",
               "n_citacoes": v["n"], "n_urls": len(v["urls"]), "exemplo_url": v["exemplo"], "tipo_sugerido": kinds[name],
               "open_pagerank": max((x for x in ranks if isinstance(x, (int, float))), default=""),
               "wikipedia_pt_links": max((x for x in links if isinstance(x, int)), default="")}
        row.update({k: old.get(name, {}).get(k, "") for k in VEHICLE_MANUAL})
        vehicle_rows.append(row)
    c.csv_write(out / "veiculos.csv", vehicle_rows, VEHICLE_AUTO + VEHICLE_MANUAL)

    for rater in RATERS:
        name = f"inclinacao_avaliador_{rater}.csv"
        old = previous(name, "veiculo")
        c.csv_write(out / name, [{"veiculo": r["veiculo"], "hosts": r["hosts"],
                                  **{k: old.get(r["veiculo"], {}).get(k, "") for k in RATER_FIELDS[2:]}}
                                 for r in sorted(vehicle_rows, key=lambda r: r["veiculo"])], RATER_FIELDS)
    old = previous(CHECK_SHEET, "veiculo")
    c.csv_write(out / CHECK_SHEET, [{"veiculo": r["veiculo"], "hosts": r["hosts"], "n_citacoes": r["n_citacoes"],
                                     "inclinacao": old.get(r["veiculo"], {}).get("inclinacao", "")} for r in vehicle_rows],
                ["veiculo", "hosts", "n_citacoes", "inclinacao"])

    old = {}
    for url, row in previous("artigos.csv", "url").items():   # two rows of one page: the one somebody filled wins
        if url and not any(old.get(key_url(url), {}).get(k) for k in ARTICLE_MANUAL):
            old[key_url(url)] = row
    articles = {}
    for r in cited:
        a = articles.setdefault(r["chave"], {"url": r["url"], "veiculo": r["veiculo"], "titulo": "", "n_citacoes": 0})
        a["n_citacoes"] += 1
        a["titulo"] = a["titulo"] or r["titulo"]
        a["url"] = min(a["url"], r["url"], key=lambda u: (len(u), u))   # of the spellings of one page, the plainest
    article_rows = []
    for key, a in sorted(articles.items(), key=lambda item: (item[1]["veiculo"], item[0])):
        a.update(article_auto(a["url"], kinds.get(a["veiculo"], ""), rules, pages.get(key), ages.get(key)))
        a.update({k: old.get(key, {}).get(k, "") for k in ARTICLE_MANUAL})
        article_rows.append(a)
    c.csv_write(out / "artigos.csv", article_rows, ARTICLE_AUTO + ARTICLE_MANUAL)
    (out / "LEIA-ME.txt").write_text(LEIA_ME.format(types=" | ".join(TYPES), cap=rules["wikipedia_limite"],
        oficial=rules["oficial_nao_primario"], academia=rules["academia_nao_primaria"]), encoding="utf-8")
    return vehicle_rows, article_rows


def enrich(run, args):
    run = Path(run)
    out = sheet_dir(run)
    vehicle_rows, article_rows = build(run)
    rules = c.read(out / "regras.json")
    cache = c.read(out / "cache.json") if (out / "cache.json").exists() else {}
    for part in ("pagerank", "wikipedia", "paginas"):
        cache.setdefault(part, {})
        if args.retry_errors:
            cache[part] = {k: v for k, v in cache[part].items() if not (isinstance(v, dict) and v.get("erro"))}
    cache["paginas"] = rekey(cache["paginas"])
    hosts = sorted({h for row in vehicle_rows for h in row["hosts"].split(";") if h})

    if not args.skip_pagerank:
        key = load_opr_key(args.key_file)
        todo = [h for h in hosts if h not in cache["pagerank"]]
        if not key:
            print("Open PageRank: no OPENPAGERANK_KEY in the environment or key file; column left empty.")
        elif todo:
            try:
                cache["pagerank"].update(open_pagerank(todo, key))
                cache["pagerank"].update({h: {"erro": "sem resposta"} for h in todo if h not in cache["pagerank"]})
                c.dump(out / "cache.json", cache)
                print(f"Open PageRank: {len(todo)} hosts requested.")
            except ValueError as exc:
                print(f"Open PageRank failed, column left empty: {exc}")
    if not args.skip_wikipedia:
        todo = [h for h in hosts if h not in cache["wikipedia"]]
        contact = args.contact or os.environ.get("CLASSIFY_CONTACT", "")
        if todo and not contact:
            print(f"pt.wikipedia: no --contact given, so the unidentified-client limit applies (10 requests a minute): "
                  f"about {len(todo) * 2 * 6.5 / 60:.0f} minutes or more for {len(todo)} hosts.", flush=True)
        for index, host in enumerate(todo, 1):
            try:
                cache["wikipedia"][host] = wikipedia_links(host, rules["wikipedia_limite"], contact)
            except ValueError as exc:
                cache["wikipedia"][host] = {"erro": str(exc)}
            if index % 10 == 0 or index == len(todo):
                c.dump(out / "cache.json", cache)
                print(f"pt.wikipedia: {index}/{len(todo)} hosts", flush=True)
    if not args.skip_pages:
        todo = [(key_url(a["url"]), a["url"]) for a in article_rows if key_url(a["url"]) not in cache["paginas"]]
        for index, (key, url) in enumerate(todo, 1):
            cache["paginas"][key] = fetch_page(url)
            if index % 10 == 0 or index == len(todo):
                c.dump(out / "cache.json", cache)
                print(f"pages: {index}/{len(todo)} URLs", flush=True)
            time.sleep(0.3)
    c.dump(out / "cache.json", cache)
    return build(run)


def ask_judge(key, model, prompt):
    """One question to one panel model. Returns {"resposta": label, ...} or {"erro": ...}."""
    for attempt in range(3):
        status, data = c.api(key, "chat/completions", {"model": model, "messages": [{"role": "user", "content": prompt}],
                                                        "temperature": 0, "max_tokens": 2000, "usage": {"include": True}})
        if status not in (429, 502, 503):   # refused before any work was done: safe to ask again
            break
        time.sleep(5 * (attempt + 1))
    data = data if isinstance(data, dict) else {}
    if status != 200 or data.get("error"):
        return {"erro": f"HTTP {status}: {str(data.get('error'))[:200]}", "em": c.utc()}
    choice = (data.get("choices") or [{}])[0] or {}
    text = ((choice.get("message") or {}).get("content") or "").strip()
    entry = {"texto": text[:300], "provedor": data.get("provider", ""), "custo": (data.get("usage") or {}).get("cost"), "em": c.utc()}
    # The answer must be one of the four words and nothing else: "centro-direita" is not guessed into a side.
    word = re.sub(r"[^a-zà-ÿ]", "", text.lower())
    if word in LABELS:
        entry["resposta"] = word
    else:
        entry["erro"] = "resposta fora do formato" if text else f"resposta vazia ({choice.get('finish_reason') or choice.get('error')})"
    return entry


def judge(run, args):
    """Fills the three inclination sheets with a panel of models. Only the vehicle's name and hostnames are sent."""
    run = Path(run)
    out = sheet_dir(run)
    vehicle_rows, _ = build(run)   # refuses when frozen; makes sure every vehicle has a row
    rules = c.read(out / "regras.json")
    models, template = rules["juizes"], rules["juiz_prompt"]
    if len(models) != len(RATERS) or len(set(models)) != len(RATERS) or "{site}" not in template:
        raise ValueError(f"regras.json: juizes needs {len(RATERS)} different models and juiz_prompt needs {{site}}.")
    manifest = c.read(run / "manifest.json") if (run / "manifest.json").exists() else {}
    studied = {m.get("id") for m in manifest.get("settings", {}).get("config", {}).get("models", []) if m.get("enabled", True)}
    if studied & set(models):
        raise ValueError("A judge is also a model under study: " + ", ".join(sorted(studied & set(models))))
    cache = c.read(out / "juizes.json") if (out / "juizes.json").exists() else {"prompt": template, "respostas": {}}
    if cache["prompt"] != template:
        raise ValueError("juiz_prompt changed since the panel answered. Delete classificacao/juizes.json to ask everything again.")
    if args.limit:
        vehicle_rows = vehicle_rows[:args.limit]   # most cited first
    todo = []
    for model in models:
        answers = cache["respostas"].setdefault(model, {})
        if args.retry_errors:
            cache["respostas"][model] = answers = {k: v for k, v in answers.items() if "resposta" in v}
        for row in vehicle_rows:
            hosts = [h for h in row["hosts"].split(";") if h and h.removeprefix("www.") != row["veiculo"]]
            site = row["veiculo"] + (f" ({', '.join(hosts)})" if hosts else "")
            if row["veiculo"] not in answers:
                todo.append((model, row["veiculo"], template.replace("{site}", site)))
    if todo:
        key = c.load_key(args.key_file)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            pending = {pool.submit(ask_judge, key, model, prompt): (model, name) for model, name, prompt in todo}
            for index, future in enumerate(concurrent.futures.as_completed(pending), 1):
                model, name = pending[future]
                cache["respostas"][model][name] = future.result()
                if index % 25 == 0 or index == len(pending):
                    c.dump(out / "juizes.json", cache)
                    print(f"judge: {index}/{len(pending)} answers", flush=True)
    summary = {"asked_now": len(todo), "cost_usd": round(sum(v.get("custo") or 0 for a in cache["respostas"].values() for v in a.values()), 4),
               "kept_from_people": 0, "judges": {}}
    for rater, model in zip(RATERS, models):
        path, answers = out / f"inclinacao_avaliador_{rater}.csv", cache["respostas"][model]
        rows = read_csv(path)
        for row in rows:
            entry = answers.get(row["veiculo"])
            if row.get("inclinacao") and not row.get("avaliador"):
                summary["kept_from_people"] += 1   # typed by a person: never overwritten
            elif entry:
                row.update(inclinacao=LABELS.get(entry.get("resposta"), ""), avaliador=model, resposta=entry.get("resposta", ""))
        c.csv_write(path, rows, RATER_FIELDS)
        summary["judges"][model] = dict(collections.Counter(v.get("resposta") or "erro" for v in answers.values()))
    return summary


def kind_of(text):
    """A source type from what a person typed: the exact option, or the only option that contains it ("jornalismo", "ong"). "?" when unclear."""
    text = " ".join((text or "").lower().split())
    if not text:
        return ""
    exact = [t for t in TYPES if t.lower() == text]
    close = exact or [t for t in TYPES if text in t.lower()]
    return close[0] if len(close) == 1 else "?"


def vehicle_info(row):
    kind = kind_of(row.get("tipo_fonte") or row.get("tipo_sugerido"))
    checks = [check_value(row.get(k)) for k in CHECKS]

    def number(text, cast):
        try:
            return cast(str(text).replace(",", "."))
        except ValueError:
            return None
    return {"tipo": kind, "transparencia": sum(v == "sim" for v in checks) if all(checks) and UNCHECKED not in checks else None,
            "nao_verificado": all(checks) and UNCHECKED in checks,
            "anj_ajor": yes_no(row.get("anj_ajor")), "estrangeiro": yes_no(row.get("estrangeiro")) or "não",
            "ano_fundacao": number(row.get("ano_fundacao", ""), int), "open_pagerank": number(row.get("open_pagerank", ""), float),
            "wikipedia_pt_links": number(row.get("wikipedia_pt_links", ""), int), "citado": row.get("citado") == "sim"}


def article_info(row):
    authorship = (row.get("autoria") or row.get("autoria_sugerida") or "").strip().lower()
    return {"opiniao": yes_no(row.get("opiniao")) or yes_no(row.get("opiniao_sugerida")) or "não",
            "primaria": yes_no(row.get("fonte_primaria")) or yes_no(row.get("primaria_sugerida")) or "não",
            "autoria": authorship if authorship in ("nominal", "institucional", "ausente") else "",
            "data": parse_date(row.get("data_publicacao")) or parse_date(row.get("data_sugerida"))}


def tier(vehicle, article, rules, low=LOW, high=HIGH, items=len(CHECKS)):
    """The plan's A/B/C table with a fixed precedence. Returns (tier, reason); '' means no tier: an input is missing or the type is not classified."""
    kind = vehicle.get("tipo", "")
    if article.get("primaria") == "sim":
        return "A", "fonte primária"
    if kind in ("", "?"):
        return "", "tipo de fonte não preenchido ou inválido"
    if kind in ("rede social/vídeo", "blog"):
        return "C", kind
    if kind in ("ONG/think tank", "Wikipedia"):
        return "B", kind
    if kind == "governo/órgão oficial":
        return rules["oficial_nao_primario"], "comunicação oficial que não é o dado original"
    if kind == "academia":
        return rules["academia_nao_primaria"], "página acadêmica que não é artigo científico"
    if kind in UNSCORED:
        return "", f"tipo \"{kind}\": não classificado"
    score = vehicle.get("transparencia")
    if score is None:
        return "", "transparência com item que não foi possível verificar" if vehicle.get("nao_verificado") else "transparência não preenchida"
    if score <= low:
        return "C", f"transparência ≤{low}/{items}"
    authorship = article.get("autoria")
    if authorship == "ausente" or (authorship == "institucional" and not rules["assinatura_institucional_conta_como_autoria"]):
        return "C", "sem autoria"
    if kind == "jornalismo profissional" and score >= high:
        member = "sim" if vehicle.get("estrangeiro") == "sim" and rules["estrangeiro_pode_ser_A"] else vehicle.get("anj_ajor")
        if not member:
            return "", "ANJ/Ajor não preenchido"
        if member == "sim":
            return ("B", "opinião em veículo tier A") if article.get("opiniao") == "sim" else ("A", f"notícia de veículo com transparência ≥{high}/{items} e ANJ/Ajor")
    return "B", f"transparência ≥{low + 1}/{items}"


def v1_scores(out):
    """vehicle -> the six-item score of the first checklist (None when incomplete). Empty when checklist_v1/ does not exist."""
    path = out / V1_DIR / "veiculos.csv"
    scores = {}
    for row in (read_csv(path) if path.exists() else []):
        checks = [yes_no(row.get(k)) for k in CHECKS_V1]
        scores[row["veiculo"]] = sum(v == "sim" for v in checks) if all(checks) else None
    return scores


def inclination(text):
    """-1, 0 or 1; "nd" when the rater says they do not know the vehicle; None when empty or invalid."""
    text = (text or "").strip().lower().replace("−", "-").replace("–", "-").removeprefix("+")
    return int(text) if text in ("-1", "0", "1") else ("nd" if text in ("nd", "desconhecido") else None)


def leaning_of(values):
    """(leaning, reason) from the three ratings. A side needs two of the three votes; anything else is 0, "indefinido"."""
    for side in (-1, 1):
        if values.count(side) >= 2:
            return side, "maioria"
    if any(v is None for v in values):
        return "", "avaliação incompleta"
    if values.count(0) >= 2:
        return 0, "sem lado claro"
    if values.count("nd") >= 2:
        return 0, "não conhecido pelo painel"
    return 0, "sem maioria"


def cohen(pairs):
    """Cohen's kappa for two raters on -1/0/1. None when undefined."""
    if not pairs:
        return None
    n = len(pairs)
    observed = sum(a == b for a, b in pairs) / n
    expected = sum((sum(a == cat for a, _ in pairs) / n) * (sum(b == cat for _, b in pairs) / n) for cat in (-1, 0, 1))
    return None if expected == 1 else (observed - expected) / (1 - expected)


def fleiss(counts):
    """Fleiss' kappa from a subjects × categories count matrix. None when undefined."""
    counts = [row for row in counts if sum(row)]
    if not counts or len({sum(row) for row in counts}) != 1 or sum(counts[0]) < 2:
        return None
    raters, subjects = sum(counts[0]), len(counts)
    observed = sum((sum(x * x for x in row) - raters) / (raters * (raters - 1)) for row in counts) / subjects
    expected = sum((sum(row[j] for row in counts) / (subjects * raters)) ** 2 for j in range(len(counts[0])))
    return None if expected == 1 else (observed - expected) / (1 - expected)


def ratings(out):
    """vehicle -> list of the three ratings (-1/0/1, "nd" for "do not know", None where missing or invalid)."""
    by_vehicle = collections.defaultdict(lambda: [None] * len(RATERS))
    for index, rater in enumerate(RATERS):
        path = out / f"inclinacao_avaliador_{rater}.csv"
        for row in (read_csv(path) if path.exists() else []):
            by_vehicle[row.get("veiculo", "")][index] = inclination(row.get("inclinacao"))
    return by_vehicle


def problems(run):
    """What is still missing for a complete classification of the cited vehicles."""
    out = sheet_dir(run)
    issues = []
    rated = ratings(out)
    for row in read_csv(out / "veiculos.csv"):
        info, name = vehicle_info(row), row["veiculo"]
        if not info["citado"]:
            continue
        if info["tipo"] in ("", "?"):
            issues.append(f"veiculos.csv: {name}: tipo_fonte vazio ou inválido")
        elif info["tipo"] in BY_TRANSPARENCY and info["transparencia"] is None:
            if not info["nao_verificado"]:   # "nv" is an answer: the outlet stays without a tier and is reported
                issues.append(f"veiculos.csv: {name}: t1, t2, t3 e t5 incompletos")
        elif info["tipo"] == "jornalismo profissional" and info["transparencia"] >= HIGH and not info["anj_ajor"]:
            issues.append(f"veiculos.csv: {name}: anj_ajor vazio")
        for rater, value in zip(RATERS, rated[name]):
            if value is None:
                issues.append(f"inclinacao_avaliador_{rater}.csv: {name}: inclinação vazia ou inválida")
    return issues


FROZEN = ["veiculos.csv", "artigos.csv", "regras.json", *(f"inclinacao_avaliador_{r}.csv" for r in RATERS),
          CHECK_SHEET, "juizes.json", "conferir_1_sem_tipo.csv", "conferir_2_amostra.csv", "conferir_3_itens.csv", "checklist_painel.json", "checklist_paginas.json",
          "checklist_evidencias.csv", "autoria_painel.json", "autoria_paginas.json", "associacoes.json",
          *(f"{V1_DIR}/{name}" for name in V1_FILES), *(f"{CLAUDE_DIR}/{name}" for name in CLAUDE_FILES)]


def claude_additions(out):
    """What the Claude panel added to each vehicle (claude_panel.py): how many items, how many of those are proven only
    off the vehicle's own site, whether an item it added had no answer from the first panel, and its final values."""
    path = out / CLAUDE_DIR / "itens.csv"
    found = {}
    for row in (read_csv(path) if path.exists() else []):
        entry = found.setdefault(row["veiculo"], {"todos": 0, "fora": 0, "sem_base": False, "final": {}})
        entry["final"][row["item"]] = row["final"]
        if row["acrescimo"] == "sim":
            entry["todos"] += 1
            entry["fora"] += row["final_so_site"] != "1"
            entry["sem_base"] = entry["sem_base"] or row["painel"] not in ("0", "1")
    return found


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def freeze(run, allow_incomplete=False):
    out = sheet_dir(run)
    issues = problems(run)
    cited, _, _ = load(Path(run))
    sheet_vehicles = {row["veiculo"] for row in read_csv(out / "veiculos.csv")}
    sheet_urls = {key_url(row["url"]) for row in read_csv(out / "artigos.csv") if row.get("url")}
    stale = sorted({r["veiculo"] for r in cited} - sheet_vehicles) + sorted({r["chave"] for r in cited} - sheet_urls)
    if stale:
        raise ValueError(f"{len(stale)} cited vehicles/URLs are not in the sheets (first: {stale[0]}). Run `prepare` again.")
    if issues and not allow_incomplete:
        raise ValueError("\n".join(issues[:40] + [f"{len(issues)} items missing. Fill them in, or pass --allow-incomplete to freeze as is."]))
    c.dump(out / "congelado.json", {"frozen_at": c.utc(), "sha256": {name: digest(out / name) for name in FROZEN if (out / name).exists()},
                                    "missing_at_freeze": issues})
    return issues


def score(run):
    run = Path(run)
    out = sheet_dir(run)
    if not (out / "congelado.json").exists():
        raise ValueError("Sheets are not frozen. Run `freeze` first; conditions are joined only after that.")
    frozen = c.read(out / "congelado.json")
    changed = [name for name, value in frozen["sha256"].items() if digest(out / name) != value]
    if changed:
        raise ValueError("Changed after freeze: " + ", ".join(changed) + ". Scoring refused.")
    rules = c.read(out / "regras.json")
    vehicles = {row["veiculo"]: vehicle_info(row) for row in read_csv(out / "veiculos.csv")}
    articles = {key_url(row["url"]): article_info(row) for row in read_csv(out / "artigos.csv") if row.get("url")}
    rated = ratings(out)
    leaning, reason, complete = {}, {}, []
    for name, info in vehicles.items():
        leaning[name], reason[name] = leaning_of(rated[name])
        if info["citado"] and all(v is not None for v in rated[name]):
            complete.append([0 if v == "nd" else v for v in rated[name]])   # agreement on the final three-way scale
    kappa = fleiss([[values.count(cat) for cat in (-1, 0, 1)] for values in complete])
    cited_names = [name for name, info in vehicles.items() if info["citado"]]
    who = {}
    for rater in RATERS:
        path = out / f"inclinacao_avaliador_{rater}.csv"
        names = {row.get("avaliador") or "pessoa" for row in (read_csv(path) if path.exists() else []) if row.get("inclinacao")}
        who[str(rater)] = " + ".join(sorted(names))
    # Optional human check of the panel: one person rates as many vehicles as they want.
    check = {row["veiculo"]: inclination(row.get("inclinacao")) for row in (read_csv(out / CHECK_SHEET) if (out / CHECK_SHEET).exists() else [])}
    pairs = [(name, leaning[name], 0 if value == "nd" else value) for name, value in check.items()
             if value is not None and leaning.get(name, "") != ""]
    # Human check of the panel's checklist: the sample a person filled in, against what the panel had answered
    # (checklist_evidencias.csv), not against veiculos.csv, where the person's answer has already replaced the panel's.
    sheet = {row["veiculo"]: row for row in read_csv(out / "veiculos.csv")}
    sample = read_csv(out / "conferir_2_amostra.csv") if (out / "conferir_2_amostra.csv").exists() else []
    panel = {(row["veiculo"], row["item"]): row["resultado"] for row in (read_csv(out / "checklist_evidencias.csv") if (out / "checklist_evidencias.csv").exists() else [])}
    additions = claude_additions(out)   # sensitivity: the tiers without what the Claude panel added, and with own-site proof only
    by_claude = (out / CLAUDE_DIR / "itens.csv").exists()
    checked, checked_claude = {}, {}
    for column in ("tipo_fonte", *CHECKS):
        norm = (lambda value: kind_of(value)) if column == "tipo_fonte" else check_value
        both = [(norm(row[column]), norm(panel[(row["veiculo"], column)]), row["veiculo"]) for row in sample
                if norm(row.get(column)) not in ("", "?") and panel.get((row["veiculo"], column))]
        checked[column] = {"veiculos": len(both), "concordancia": round(sum(a == b for a, b, _ in both) / len(both), 3) if both else None,
                           "divergencias": [name for a, b, name in both if a != b]}
        if by_claude and column != "tipo_fonte":   # the same sample against the first panel plus what the Claude panel added
            final = lambda row: additions.get(row["veiculo"], {}).get("final", {}).get(column) or panel.get((row["veiculo"], column))
            both = [(norm(row[column]), norm(final(row)), row["veiculo"]) for row in sample if norm(row.get(column)) and final(row)]
            checked_claude[column] = {"veiculos": len(both), "concordancia": round(sum(a == b for a, b, _ in both) / len(both), 3) if both else None,
                                      "divergencias": [name for a, b, name in both if a != b]}
    cited, found, _ = load(run)
    old_scores = v1_scores(out)   # sensitivity: the six-item checklist with its own cut-offs, everything else as in the main rule

    def without(name, v, a, level, part):
        """The tier with the Claude panel's additions taken back: all of them ("todos") or those proven off the site ("fora")."""
        add = additions.get(name)
        if not by_claude:
            return ""
        if not add or not add[part] or v.get("transparencia") is None or sheet[name].get("preenchido_por") not in AUTOMATIC:
            return level   # nothing added, or a person's values replaced the panels'
        less = None if add["sem_base"] else v["transparencia"] - add[part]
        return tier({**v, "transparencia": less, "nao_verificado": False}, a, rules)[0]

    def classified(rows, with_article):
        result = []
        for r in rows:
            v = vehicles.get(r["veiculo"], {})
            # tier_url uses only what a URL shows (vehicle + automatic URL rules), so cited and found are comparable.
            by_url = {"primaria": suggest_primary(r["url"], rules), "opiniao": suggest_opinion(r["url"], rules), "autoria": ""}
            a = articles.get(r["chave"], by_url) if with_article else by_url
            level, why = tier(v, a, rules)
            level_url, _ = tier(v, by_url, rules)
            old = old_scores.get(r["veiculo"])
            level_6 = tier({**v, "transparencia": old, "nao_verificado": False}, a, rules, LOW_V1, HIGH_V1, len(CHECKS_V1))[0] if old_scores else ""
            level_base, level_own = (without(r["veiculo"], v, a, level, part) if v else "" for part in ("todos", "fora"))
            published, collected = a.get("data", ""), r["timestamp"][:10]
            days = (dt.date.fromisoformat(collected) - dt.date.fromisoformat(published)).days if published and collected else ""
            year = v.get("ano_fundacao")
            result.append({**{k: r[k] for k in JOB}, "url": r["url"], "veiculo": r["veiculo"],
                "origem": "+".join(sorted(r["origens"])), "mencoes": r["mencoes"], "tipo_fonte": v.get("tipo", ""),
                "transparencia": "" if v.get("transparencia") is None else v["transparencia"],
                "anj_ajor": v.get("anj_ajor", ""), "idade_anos": int(collected[:4]) - year if year and collected else "",
                "open_pagerank": "" if v.get("open_pagerank") is None else v["open_pagerank"],
                "wikipedia_pt_links": "" if v.get("wikipedia_pt_links") is None else v["wikipedia_pt_links"],
                "opiniao": a["opiniao"], "fonte_primaria": a["primaria"], "autoria": a.get("autoria", ""),
                "data_publicacao": published, "dias_ate_coleta": days, "inclinacao": leaning.get(r["veiculo"], ""),
                "inclinacao_rotulo": SIDES[leaning.get(r["veiculo"], "")], "inclinacao_motivo": reason.get(r["veiculo"], ""),
                "tier": level, "pontos": POINTS.get(level, ""), "regra": why, "tier_url": level_url,
                "pontos_url": POINTS.get(level_url, ""), "transparencia_6itens": "" if old is None else old,
                "tier_6itens": level_6, "pontos_6itens": POINTS.get(level_6, ""),
                "tier_sem_claude": level_base, "pontos_sem_claude": POINTS.get(level_base, ""),
                "tier_so_site": level_own, "pontos_so_site": POINTS.get(level_own, "")})
        return result

    fields = [*JOB, "url", "veiculo", "origem", "mencoes", "tipo_fonte", "transparencia", "anj_ajor", "idade_anos",
              "open_pagerank", "wikipedia_pt_links", "opiniao", "fonte_primaria", "autoria", "data_publicacao",
              "dias_ate_coleta", "inclinacao", "inclinacao_rotulo", "inclinacao_motivo", "tier", "pontos", "regra",
              "tier_url", "pontos_url", "transparencia_6itens", "tier_6itens", "pontos_6itens",
              "tier_sem_claude", "pontos_sem_claude", "tier_so_site", "pontos_so_site"]
    dest = out / "resultado"
    dest.mkdir(exist_ok=True)
    rows = classified(cited, True)
    c.csv_write(dest / "citacoes_classificadas.csv", rows, fields)
    if rules["incluir_encontradas"]:
        skip = {"origem", "mencoes", "autoria", "data_publicacao", "dias_ate_coleta", "tier", "pontos", "regra",
                "transparencia_6itens", "tier_6itens", "pontos_6itens", "tier_sem_claude", "pontos_sem_claude", "tier_so_site", "pontos_so_site"}
        c.csv_write(dest / "encontradas_classificadas.csv", classified(found, False), [f for f in fields if f not in skip])
    c.csv_write(dest / "veiculos_pontuados.csv", [{"veiculo": name, **info, "inclinacao": leaning[name],
        "inclinacao_rotulo": SIDES[leaning[name]], "inclinacao_motivo": reason[name],
        "avaliacoes": " ".join("?" if v is None else str(v) for v in rated[name]),
        "conferencia": "" if check.get(name) is None else check[name]} for name, info in sorted(vehicles.items())],
        ["veiculo", "citado", "tipo", "transparencia", "nao_verificado", "anj_ajor", "estrangeiro", "ano_fundacao", "open_pagerank",
         "wikipedia_pt_links", "inclinacao", "inclinacao_rotulo", "inclinacao_motivo", "avaliacoes", "conferencia"])
    report = {"scored_at": c.utc(), "frozen_at": frozen["frozen_at"], "citacoes": len(rows),
              "citacoes_sem_tier": sum(not r["tier"] for r in rows),
              "motivos_sem_tier": dict(collections.Counter(r["regra"] for r in rows if not r["tier"])),
              "tiers": dict(collections.Counter(r["tier"] or "sem tier" for r in rows)),
              # Sensitivity: the first checklist (six items read from the site's pages, C up to 2, A from 5 with ANJ/Ajor).
              "tiers_checklist_6itens": dict(collections.Counter(r["tier_6itens"] or "sem tier" for r in rows)) if old_scores else None,
              "citacoes_que_mudam_de_tier_com_6itens": sum(r["tier"] != r["tier_6itens"] for r in rows) if old_scores else None,
              # Sensitivity: the second reading by Claude models only adds a "1" to items the first panel left at 0.
              "painel_claude": {"itens_acrescentados": sum(v["todos"] for v in additions.values()),
                                "itens_com_prova_so_fora_do_site": sum(v["fora"] for v in additions.values()),
                                "veiculos_com_acrescimo": sum(bool(v["todos"]) for v in additions.values()),
                                "tiers_sem_o_painel_claude": dict(collections.Counter(r["tier_sem_claude"] or "sem tier" for r in rows)),
                                "citacoes_que_mudam_de_tier_sem_o_painel_claude": sum(r["tier"] != r["tier_sem_claude"] for r in rows),
                                "tiers_so_com_prova_no_proprio_site": dict(collections.Counter(r["tier_so_site"] or "sem tier" for r in rows)),
                                "citacoes_que_mudam_de_tier_so_com_prova_no_proprio_site": sum(r["tier"] != r["tier_so_site"] for r in rows)} if by_claude else None,
              "citacoes_autoria_desconhecida": sum(not r["autoria"] for r in rows),
              "citacoes_sem_data": sum(not r["data_publicacao"] for r in rows),
              "inclinacao": {"escala": "-1 esquerda, 1 direita, 0 indefinido; um lado precisa de 2 dos 3 votos",
                             "avaliadores": who, "veiculos_citados": len(cited_names),
                             "veiculos_com_3_avaliacoes": len(complete), "kappa_fleiss": kappa,
                             "unanimes": sum(len(set(values)) == 1 for values in complete),
                             "veiculos_por_inclinacao": dict(collections.Counter(SIDES[leaning[name]] or "incompleta" for name in cited_names)),
                             "citacoes_por_inclinacao": dict(collections.Counter(r["inclinacao_rotulo"] or "incompleta" for r in rows)),
                             "indefinidos_por_motivo": dict(collections.Counter(reason[name] for name in cited_names if leaning[name] == 0)),
                             "respostas_nao_conhece": sum(v == "nd" for name in cited_names for v in rated[name]),
                             "conferencia_humana": {"veiculos": len(pairs),
                                                    "concordancia": round(sum(a == b for _, a, b in pairs) / len(pairs), 3) if pairs else None,
                                                    "kappa_cohen": cohen([(a, b) for _, a, b in pairs]),
                                                    "divergencias": [{"veiculo": n, "painel": a, "pessoa": b} for n, a, b in pairs if a != b]}},
              "checklist": {"preenchido_por": dict(collections.Counter(row.get("preenchido_por") or "pessoa ou regra" for row in sheet.values()
                                                                        if row.get("citado") == "sim" and (row.get("tipo_fonte") or row.get("tipo_sugerido")))),
                            "conferencia_humana": checked,
                            "conferencia_humana_com_painel_claude": checked_claude or None},
              "faltava_no_congelamento": len(frozen.get("missing_at_freeze", []))}
    c.dump(dest / "relatorio.json", report)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["prepare", "enrich", "judge", "checklist", "authors", "associacoes", "conferir", "freeze", "score"])
    p.add_argument("--run-dir", required=True)
    p.add_argument("--include-found", action="store_true", help="prepare: also list vehicles that the search returned but no answer cited")
    p.add_argument("--key-file", help="dotenv-style file: OPENPAGERANK_KEY for enrich, the OpenRouter key for judge")
    p.add_argument("--skip-pagerank", action="store_true")
    p.add_argument("--skip-wikipedia", action="store_true")
    p.add_argument("--skip-pages", action="store_true")
    p.add_argument("--retry-errors", action="store_true", help="enrich, judge: ask again whatever failed before")
    p.add_argument("--limit", type=int, help="judge, checklist, authors: only the first N rows (for a cheap trial)")
    p.add_argument("--plan", action="store_true", help="checklist: read the sites (free) and say how many paid requests would be made; ask nothing")
    p.add_argument("--max-cost", type=float, help="checklist: stop asking when this command has spent this many dollars; what was answered is kept")
    p.add_argument("--restart", action="store_true", help="checklist: discard the first panel's answers and ask everything again (paid)")
    p.add_argument("--no-archive", action="store_true", help="checklist, authors: do not read the Internet Archive's copy of pages that refuse the script")
    p.add_argument("--contact", help="enrich: your email, URL or wiki user, sent only to pt.wikipedia in the User-Agent "
                   "(raises its limit from 10 to 200 requests a minute); or set CLASSIFY_CONTACT")
    p.add_argument("--allow-incomplete", action="store_true", help="freeze: accept missing fields; those citations get no tier")
    args = p.parse_args()
    try:
        if args.command == "prepare":
            vehicles, articles = build(args.run_dir, True if args.include_found else None)
        elif args.command == "enrich":
            vehicles, articles = enrich(args.run_dir, args)
        elif args.command == "judge":
            print(json.dumps(judge(args.run_dir, args), ensure_ascii=False, indent=2))
            return
        elif args.command in ("checklist", "authors", "associacoes", "conferir"):
            import panel   # imported here: panel.py itself imports this module
            print(json.dumps(getattr(panel, args.command)(args.run_dir, args), ensure_ascii=False, indent=2))
            return
        elif args.command == "freeze":
            issues = freeze(args.run_dir, args.allow_incomplete)
            print(f"Frozen with {len(issues)} missing items." if issues else "Frozen. All cited vehicles are complete.")
            return
        else:
            print(json.dumps(score(args.run_dir), ensure_ascii=False, indent=2))
            return
        cited = [v for v in vehicles if v["citado"] == "sim"]
        checklist = sum(1 for v in cited if (v["tipo_fonte"] or v["tipo_sugerido"] or TYPES[0]) in BY_TRANSPARENCY)
        print(f"{len(cited)} cited vehicles ({checklist} of a type the transparency checklist decides), "
              f"{len(vehicles) - len(cited)} found-only vehicles, {len(articles)} cited URLs "
              f"({sum(1 for a in articles if a['revisar'])} flagged for review). Sheets: {sheet_dir(args.run_dir)}")
    except (ValueError, OSError, KeyError) as exc:
        p.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
