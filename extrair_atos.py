import io
import os
import re
import sys
import time
import unicodedata
from datetime import datetime

import pandas as pd
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from pypdf import PdfReader


def normalizar(txt):
    if not txt:
        return ""
    txt = "".join(
        c for c in unicodedata.normalize("NFD", str(txt))
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"\s+", " ", txt.upper()).strip()


# Mapeamento oficial das 17 ETECs (Nome -> Código SIGEDUCA)
MAPA_ETECS = {
    "AGUA BOA": 5002,
    "ALTA FLORESTA": 617,
    "BARRA DO GARCAS": 1437,
    "CACERES": 4858,
    "CAMPO VERDE": 2392,
    "CUIABA": 3905,
    "RONDONOPOLIS": 867,
    "DIAMANTINO": 321,
    "JUARA": 5009,
    "LUCAS DO RIO VERDE": 3337,
    "MATUPA": 5008,
    "POXOREU": 1621,
    "PRIMAVERA DO LESTE": 5003,
    "SORRISO": 5010,
    "TANGARA DA SERRA": 657,
    "VARZEA GRANDE": 5107,
    "SINOP": 656,
}

# Lista completa com os códigos das 17 escolas monitoradas
TODOS_OS_CODIGOS = list(MAPA_ETECS.values())

# Verifica se o GitHub Actions enviou um parâmetro
parametro = sys.argv[1].strip() if len(sys.argv) > 1 else "TODAS"

if parametro.isdigit():
    codigos = [int(parametro)]
    print(f"🎯 Extração específica por código: {codigos}")
elif parametro.upper() != "TODAS" and parametro:
    nome_limpo = (
        parametro.upper()
        .replace("Á", "A")
        .replace("É", "E")
        .replace("Í", "I")
        .replace("Ó", "O")
        .replace("Ú", "U")
        .replace("Ç", "C")
    )
    cod_encontrado = None
    for nome, cod in MAPA_ETECS.items():
        nome_normal = nome.replace("Ç", "C")
        if nome_normal in nome_limpo or nome_limpo in nome_normal:
            cod_encontrado = cod
            break
    codigos = [cod_encontrado] if cod_encontrado else TODOS_OS_CODIGOS
    print(f"🎯 Extração específica por nome ('{parametro}'): {codigos}")
else:
    codigos = TODOS_OS_CODIGOS
    print(f"🌐 Extração completa: varrendo todas as {len(codigos)} ETECs.")


# ==============================================================================
# 1. IDENTIFICADOR DE MODALIDADES TÉCNICAS
# ==============================================================================
def identificar_modalidade(ato_bruto):
    norm = re.sub(r"[^A-Z0-9]", "", normalizar(ato_bruto))

    if any(p in norm for p in ["POLO", "MUDANCA", "CREDENCIAMENTO", "NOVAAUTORIZACAO"]):
        return None

    if "AUTORIZACAODECURSO" in norm or norm.endswith("AUTORIZACAOCURSO"):
        return "AUTORIZAÇÃO DE CURSO"

    if "ESPECIALIZA" in norm:
        if "EAD" in norm:
            return "ESPECIALIZAÇÃO TÉCNICA DE NIVEL MÉDIO EAD"
        return "ESPECIALIZAÇÃO DE EDUCAÇÃO PROFISSIONAL NIVEL MÉDIO"

    if "TURMASESPECIAIS" in norm or "TURMAESPECIAL" in norm:
        if "CONVALIDACAO" in norm:
            return "AUTORIZAÇÃO PARA TURMAS ESPECIAIS CONVALIDAÇÃO DE ESTUDOS"
        return "AUTORIZAÇÃO PARA TURMAS ESPECIAIS"

    if "FORADESEDE" in norm or "FORADSEDE" in norm:
        if "CONVALIDACAO" in norm:
            return "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE SEDE CONVALIDAÇÃO DE ESTUDOS"
        if "ARTICULADO" in norm:
            return "AUTORIZAÇÃO CURSO FORA DE SEDE ARTICULADO CONCOMITANTE E SUBSEQUENTE"
        return "AUTORIZAÇÃO DA EDUCAÇÃO PROFISSIONAL TECNICA DE NIVEL MÉDIO FORA DE SEDE"

    if any(k in norm for k in ["CONCOMITANTE", "SUBSEQ", "INTEGRADO", "ARTICULADO"]):
        is_ead = "EAD" in norm
        is_articulado = "ARTICULADO" in norm
        is_convalida = "CONVALIDA" in norm

        if is_ead:
            if is_articulado:
                return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE EM EAD"
            return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE EM EAD"

        if is_convalida:
            if "INTEGRADO" in norm:
                return "AUTORIZAÇÃO ED. PROFISSIONAL ENSINO MEDIO INTEGRADO CONVALIDAÇÃO DE ESTUDOS"
            return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE CONVALIDAÇÃO DE ESTUDOS"

        if is_articulado:
            return "AUTORIZAÇÃO ED.PROFISSIONAL ARTICULADO CONCOMITANTE E SUBSEQUENTE"
        if "CONCOMITANTE" in norm and "SUBSEQ" in norm:
            return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE E SUBSEQUENTE"
        if "SUBSEQ" in norm:
            return "AUTORIZAÇÃO ED.PROFISSIONAL SUBSEQUENTE"
        if "CONCOMITANTE" in norm:
            return "AUTORIZAÇÃO ED.PROFISSIONAL CONCOMITANTE"

    if "AUTORIZACAO" in norm and "PROFISSIONAL" in norm:
        return ato_bruto.strip()

    return None


# ==============================================================================
# 2. PARSER DO RELATÓRIO PDF COM O NOME EXATO CAPTURADO DA PÁGINA
# ==============================================================================
def extrair_dados_do_pdf(conteudo_pdf_bytes, cod, nome_instituicao_web):
    try:
        reader = PdfReader(io.BytesIO(conteudo_pdf_bytes))
        paginas = [
            p.extract_text(extraction_mode="layout") or p.extract_text() or ""
            for p in reader.pages
        ]
        texto_completo = "\n".join(paginas)
    except Exception as e:
        print(f"  ❌ Erro ao ler PDF: {e}", flush=True)
        return []

    nome_instituicao = (
        nome_instituicao_web
        if (nome_instituicao_web and len(nome_instituicao_web) > 3)
        else f"Instituição Cód. {cod}"
    )

    # Município sede padrão a partir do mapa das ETECs ou do cabeçalho do PDF
    municipio_sede = "CUIABÁ"
    for nome_etec, codigo_etec in MAPA_ETECS.items():
        if codigo_etec == cod:
            municipio_sede = nome_etec
            break

    m_mun = re.search(r"Munic[íi]pio\s*:\s*([^;\n\r]+)", texto_completo[:1500], re.IGNORECASE)
    if m_mun:
        cand_m = m_mun.group(1).strip()
        partes_m = re.split(r"CNPJ|Tipo|Data|Mantenedora", cand_m, flags=re.IGNORECASE)
        if partes_m and partes_m[0].strip():
            municipio_sede = partes_m[0].strip().upper()

    # Fatiamento onde cada ato regulatório começa
    blocos = re.split(r"(?=Ato\s*Regulat[óo]rio\s*:)", texto_completo, flags=re.IGNORECASE)
    linhas_extraidas = []

    for bloco in blocos:
        m_ato = re.search(r"Ato\s*Regulat[óo]rio\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
        if not m_ato:
            continue

        partes_ato = re.split(r"Situa[çc][ãa]o", m_ato.group(1).strip(), flags=re.IGNORECASE)
        ato_bruto = partes_ato[0].strip() if partes_ato else ""
        modalidade = identificar_modalidade(ato_bruto)
        if not modalidade:
            continue

        # Situação
        m_sit = re.search(r"Situa[çc][ãa]o\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
        situacao = ""
        if m_sit:
            partes_sit = re.split(r"Modelo|Tipo|Data|N[º°\.]", m_sit.group(1).strip(), flags=re.IGNORECASE)
            if partes_sit and partes_sit[0].strip():
                situacao = partes_sit[0].strip().strip("*").strip()

        # Modelo de Documento
        m_mod = re.search(r"(?:Modelo|Tipo)\s*de\s*Documento\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
        modelo_doc = "ATO DE AUTORIZAÇÃO DE CURSO"
        if m_mod:
            partes_mod = re.split(r"Munic[íi]pio|Data|Nº", m_mod.group(1).strip(), flags=re.IGNORECASE)
            if partes_mod and partes_mod[0].strip():
                modelo_doc = partes_mod[0].strip()

        # Município do Curso
        m_mc = re.search(r"Munic[íi]pio do Curso\s*:\s*([^;\n\r]+)", bloco, re.IGNORECASE)
        municipio_curso = municipio_sede
        if m_mc:
            partes_mc = re.split(r"Data|Nº|Validade", m_mc.group(1).strip(), flags=re.IGNORECASE)
            if partes_mc and len(partes_mc[0].strip()) > 2:
                municipio_curso = partes_mc[0].strip().upper()

        # Nº Documento
        m_num = re.search(r"N[º°\.]?\s*Documento\s*:\s*([0-9\/\-\.A-Za-z]+)", bloco, re.IGNORECASE)
        num_doc = m_num.group(1).strip() if m_num else "S/N"

        # Data de Publicação
        m_pub = re.search(r"Data de Publica[çc][ãa]o\s*:\s*(\d{2}/\d{2}/\d{4})", bloco, re.IGNORECASE)
        data_pub = m_pub.group(1).strip() if m_pub else ""

        # Validade e data de referência
        m_val = re.search(
            r"Validade\s*:\s*(\d{2}/\d{2}/\d{4})\s*(?:[àaA-Z\s]+)?\s*(\d{2}/\d{2}/\d{4})?",
            bloco,
            re.IGNORECASE,
        )
        validade = "Não especificada"
        dt_fim_ref = datetime(1900, 1, 1)

        if m_val:
            d_ini = m_val.group(1)
            d_fim = m_val.group(2)
            if d_ini and d_fim:
                validade = f"{d_ini} a {d_fim}"
                try:
                    dt_fim_ref = datetime.strptime(d_fim, "%d/%m/%Y")
                except Exception:
                    pass
            elif d_ini:
                validade = f"Até {d_ini}"
                try:
                    dt_fim_ref = datetime.strptime(d_ini, "%d/%m/%Y")
                except Exception:
                    pass
        elif data_pub:
            try:
                dt_fim_ref = datetime.strptime(data_pub, "%d/%m/%Y")
            except Exception:
                pass

        # Página da Publicação
        m_pag = re.search(r"P[áa]gina da Publica[çc][ãa]o\s*:\s*([0-9\/\-\sE]+)", bloco, re.IGNORECASE)
        pag_pub = m_pag.group(1).strip() if m_pag else ""

        # Cursos vinculados ao bloco
        cursos = []
        for linha in bloco.splitlines():
            l_norm = normalizar(linha)
            if "TECNICO" in l_norm or "ESPECIALIZA" in l_norm:
                cand_c = re.sub(r"^[>\s\*]+", "", linha.strip()).strip()
                cand_c = re.sub(r"^Ato\s*Regulat[óo]rio\s*:\s*", "", cand_c, flags=re.IGNORECASE).strip()
                partes_limpas = re.split(r"Situa[çc][ãa]o\s*:", cand_c, flags=re.IGNORECASE)
                cand_c = partes_limpas[0].strip().strip("*").strip()

                if "TECNICO" in normalizar(cand_c) or "ESPECIALIZACAO" in normalizar(cand_c):
                    partes_c = re.split(r">", cand_c)
                    curso_final = partes_c[-1].strip()
                    if "TECNICO" in normalizar(curso_final) or "ESPECIALIZACAO" in normalizar(curso_final):
                        cursos.append(curso_final)

        cursos = list(dict.fromkeys(cursos))
        for c_final in cursos:
            linhas_extraidas.append({
                "Código Instituição": cod,
                "Nome da Instituição": nome_instituicao,
                "Município do Curso": municipio_curso,
                "Curso": c_final,
                "Ato Regulatório": modalidade,
                "Situação": situacao,
                "Modelo de Documento": modelo_doc,
                "Nº Documento": num_doc,
                "Validade": validade,
                "Data de Publicação": data_pub,
                "Pág.": pag_pub,
                "_dt_fim": dt_fim_ref,
            })

    # Consolidação: ato mais recente por (MUNICÍPIO + CURSO)
    consolidados = {}
    for item in linhas_extraidas:
        chave = (normalizar(item["Município do Curso"]), normalizar(item["Curso"]))
        try:
            data_item = datetime.strptime(item["Data de Publicação"], "%d/%m/%Y")
        except (TypeError, ValueError):
            data_item = datetime(1900, 1, 1)

        if chave not in consolidados:
            consolidados[chave] = (data_item, item)
        elif data_item > consolidados[chave][0]:
            consolidados[chave] = (data_item, item)

    saida = [registro for _, registro in consolidados.values()]
    for s in saida:
        s.pop("_dt_fim", None)

    return saida


# ==============================================================================
# 3. NAVEGAÇÃO, DOWNLOAD DO PDF E CONSOLIDAÇÃO DAS 17 ETECs
# ==============================================================================
todos_atos = []
arquivo_saida = "Atos_Instituicoes_MatoGrosso.xlsx"

print("Iniciando extração via PDF oficial da aba Atos (IMPRIMIR PDF)...\n", flush=True)

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
    )

    for i, cod in enumerate(codigos, start=1):
        url = f"http://sigeduca.seduc.mt.gov.br/cee/wmceeinfinstensino.aspx?{cod}"
        print(f"[{i}/{len(codigos)}] Consultando instituição {cod}...", flush=True)

        page = browser.new_page(accept_downloads=True)

        try:
            page.goto(url, timeout=35000)
            page.wait_for_load_state("domcontentloaded")
            time.sleep(2)

            botao = page.locator("input[name='BTATOSDAINSTITUICAO']")
            print("  👉 Abrindo aba de Atos da instituição (duplo clique)...", flush=True)
            botao.click()
            time.sleep(1.5)
            botao.click()
            page.wait_for_timeout(6000)

            # Captura o nome oficial da instituição na página HTML
            nome_instituicao_web = ""
            try:
                soup_inicial = BeautifulSoup(page.content(), "html.parser")
                linhas_geral = [
                    linha.strip()
                    for linha in soup_inicial.get_text(separator=" \n ").splitlines()
                    if linha.strip()
                ]
                for idx, l in enumerate(linhas_geral):
                    if (
                        "UNIDADE ESCOLAR" in l.upper()
                        or "IDENTIFICAÇÃO DA MANTIDA" in l.upper()
                        or "INSTITUIÇÃO:" in l.upper()
                    ):
                        cands = []
                        if ":" in l:
                            cands.append(l.split(":", 1)[-1].strip())
                        for off in [1, 2]:
                            if idx + off < len(linhas_geral):
                                cands.append(linhas_geral[idx + off].strip())
                        for c in cands:
                            c_limpo = re.sub(r"^\d+\s*[-–]?\s*", "", c).strip()
                            partes_limpas = re.split(
                                r"MUNIC[ÍI]PIO|CNPJ|MANTENEDORA\s*:",
                                c_limpo,
                                flags=re.IGNORECASE,
                            )
                            c_limpo = partes_limpas[0].strip() if partes_limpas else ""
                            if c_limpo and not c_limpo.isdigit() and len(c_limpo) > 3:
                                nome_instituicao_web = c_limpo
                                break
                        if nome_instituicao_web:
                            break
            except Exception as e_web:
                print(f"  ⚠️ Aviso ao ler nome na tela: {e_web}", flush=True)

            if not nome_instituicao_web:
                nome_instituicao_web = f"Instituição Cód. {cod}"

            print(f"  🏛️ Nome Oficial Extraído da Página: {nome_instituicao_web}", flush=True)

            btn_pdf = page.locator("input[name*='BTNIMPRIMIR'], input[value*='IMPRIMIR']")
            if btn_pdf.count() == 0 or not btn_pdf.first.is_visible():
                print("  ℹ️ Instituição sem atos cadastrados/impressão. Pulando...", flush=True)
                continue

            print("  📄 Clicando em IMPRIMIR PDF e capturando relatório...", flush=True)

            conteudo_pdf_bytes = None
            try:
                with page.expect_download(timeout=25000) as download_info:
                    btn_pdf.first.click()

                download = download_info.value
                caminho_pdf = download.path()

                if caminho_pdf and os.path.exists(caminho_pdf):
                    with open(caminho_pdf, "rb") as f:
                        conteudo_pdf_bytes = f.read()
                    os.remove(caminho_pdf)
            except Exception:
                print("  ⚠️ Download não disparado pelo sistema da SEDUC.", flush=True)

            if (
                conteudo_pdf_bytes
                and len(conteudo_pdf_bytes) > 500
                and conteudo_pdf_bytes.startswith(b"%PDF")
            ):
                print(f"  ✅ PDF capturado ({len(conteudo_pdf_bytes)} bytes)!", flush=True)
                atos_etec = extrair_dados_do_pdf(
                    conteudo_pdf_bytes, cod, nome_instituicao_web
                )
                print(f"  🔍 Atos consolidados e validados: {len(atos_etec)}", flush=True)
                todos_atos.extend(atos_etec)
            else:
                print("  ❌ Falha: Os bytes do PDF não foram recebidos.", flush=True)

        except Exception as e_geral:
            print(f"  ❌ Falha no processamento do código {cod}: {e_geral}", flush=True)

        finally:
            page.close()

    browser.close()


# ==============================================================================
# 4. EXPORTAÇÃO PARA EXCEL E ENVIO PARA O GOOGLE PLANILHAS (APPS SCRIPT)
# ==============================================================================
if todos_atos:
    df_final = pd.DataFrame(todos_atos)

    colunas_ordenadas = [
        "Código Instituição",
        "Nome da Instituição",
        "Município do Curso",
        "Curso",
        "Ato Regulatório",
        "Situação",
        "Modelo de Documento",
        "Nº Documento",
        "Validade",
        "Data de Publicação",
        "Pág.",
    ]
    df_final = df_final[[c for c in colunas_ordenadas if c in df_final.columns]]

    # 1. Salva no arquivo Excel padrão (backup no GitHub)
    df_final.to_excel(arquivo_saida, index=False)
    print("=" * 80)
    print(f"✓ Sucesso! {len(df_final)} cursos técnicos únicos gravados em '{arquivo_saida}'.")
    print("=" * 80)

    # 2. Envia para o Google Planilhas na Web (formato matriz esperado pelo Apps Script)
    url_webhook = os.getenv("URL_GOOGLE_PLANILHA") or os.getenv("WEBHOOK_DOCS_URL")
    if url_webhook:
        try:
            print("Enviando dados para a planilha do Google na Web...")
            linhas = [df_final.columns.tolist()] + df_final.fillna("").astype(str).values.tolist()
            resp = requests.post(url_webhook, json=linhas, timeout=30)
            if resp.status_code == 200:
                print("✓ Sucesso: Google Planilhas atualizado na Web com sucesso!")
            else:
                print(f"⚠️ Aviso ao enviar para o Google: {resp.text}")
        except Exception as err:
            print(f"⚠️ Não foi possível sincronizar com o Google: {err}")
    else:
        print("ℹ️ URL_GOOGLE_PLANILHA não configurada nos Secrets. Dados salvos apenas no Excel.")

    # Resumo de todas as cidades encontradas
    cidades = sorted(df_final["Município do Curso"].unique())
    print(f"\nTotal de cidades/polos identificados: {len(cidades)}")
    print("Cidades capturadas:")
    for cid in cidades:
        qtd = len(df_final[df_final["Município do Curso"] == cid])
        print(f" - {cid} ({qtd} cursos)")
else:
    print("Nenhum curso técnico encontrado.")
