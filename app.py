import csv
import io
import re
import unicodedata
from collections import Counter
import streamlit as st
import pandas as pd
from datetime import datetime
from zoneinfo import ZoneInfo
from supabase import create_client, Client

# Configuração da página (PC e celular)
st.set_page_config(page_title="Finanças do Casal", page_icon="📊", layout="centered")

st.markdown("""
<style>
.block-container {padding-top: 3rem; max-width: 860px;}
[data-testid="stMetric"] {background: #F3F5F8;}
[data-testid="stMetricValue"] {font-size: 1.6rem;}
</style>
""", unsafe_allow_html=True)


def brl(valor):
    """Formata no padrão brasileiro: R$ 1.234,56"""
    texto = f"{abs(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"-R$ {texto}" if valor < 0 else f"R$ {texto}"


def simples(texto):
    """Maiúsculas e sem acentos, para comparar textos"""
    t = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in t if not unicodedata.combining(c)).upper().strip()


# (nome sugerido, tipo, palavras no extrato, palavras no nome da categoria)
REGRAS = [
    ("Alimentação / Mercado", "Despesa", r"PAES|HORTIFRUTI|ASSAI|ATACAD|ACOUGUE|DIA BRASIL|SORVETE|\bCOOP\b|MERCADO\b|MINIMERCADO|PESCA|PASTELARIA|CHURROS", r"ALIMENT|MERCADO"),
    ("Transporte", "Despesa", r"POSTO|AUTOPASS|ESTACIONAMENTO|UBER", r"TRANSP|COMBUST"),
    ("Saúde / Farmácia", "Despesa", r"DROGA|FARMA|LABORATORIO", r"SAUDE|FARM"),
    ("Moradia / Contas da casa", "Despesa", r"CONDOMINIO|\bENEL\b|COMPANHIA DE GAS|TELEFONICA|\bTIM S", r"MORADIA|CASA|CONTAS"),
    ("Educação", "Despesa", r"FUNIBER|ESCOLA|FACULDADE|CURSOS", r"EDUCA"),
    ("Tarifas bancárias", "Despesa", r"TARIFA", r"TARIFA|BANC"),
    ("Outros", "Despesa", r"(?!)", r"OUTROS"),
    ("Salário", "Receita", r"PROVENTOS|SALARIO", r"SALARIO|PROVENTO"),
]


def ler_extrato_bb(conteudo, nomes_usuarios):
    """Lê o CSV de conta corrente do Banco do Brasil"""
    try:
        texto = conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = conteudo.decode("cp1252")
    leitor = csv.DictReader(io.StringIO(texto))
    if not {"Data", "Lançamento", "Detalhes", "Valor"} <= set(leitor.fieldnames or []):
        raise ValueError("Este arquivo não parece ser o CSV do Banco do Brasil.")

    linhas = []
    for r in leitor:
        lancamento, detalhes = r["Lançamento"].strip(), r["Detalhes"].strip()
        chave = simples(lancamento).replace(" ", "")
        # Saldos e aplicação/resgate automático não são gasto nem receita
        if chave.startswith("SALDO") or "RENDEFACIL" in chave:
            continue
        valor = float(r["Valor"].replace(".", "").replace(",", "."))
        data = datetime.strptime(r["Data"], "%d/%m/%Y").date()
        nome = detalhes
        achou = re.match(r"(\d{2})/(\d{2}) \d{2}:\d{2} (.*)", detalhes)
        if achou:  # usa a data real da compra
            dia, mes, nome = int(achou[1]), int(achou[2]), achou[3]
            data = data.replace(year=data.year - (mes > data.month), month=mes, day=dia)
        if not nome or nome.startswith("Cobrança"):
            nome = lancamento

        obs = ""
        if "PAGTOCARTAO" in chave:
            obs = "Pagamento de fatura"
        elif any(simples(u) in simples(nome) for u in nomes_usuarios):
            obs = "Transferência entre vocês"
        linhas.append({"data": data, "descricao": nome.strip(), "valor": abs(valor),
                       "tipo": "Receita" if valor > 0 else "Despesa",
                       "texto": f"{lancamento} {nome}", "obs": obs})
    return linhas


def ler_fatura(conteudo):
    """Lê o CSV de fatura de cartão. Cada compra entra no mês do vencimento."""
    leitor = csv.DictReader(io.StringIO(conteudo.decode("utf-8-sig")), delimiter=";")
    linhas = []
    for r in leitor:
        atual, total = (r["Parcela"] or "1/1").split("/")
        linhas.append({"data": datetime.strptime(r["Vencimento"], "%d/%m/%Y").date(),
                       "descricao": r["Descricao"], "tipo": "Despesa", "texto": r["Descricao"],
                       "valor": float(r["Valor"].replace(".", "").replace(",", ".")), "obs": "",
                       "parcela": int(atual), "parcelas": int(total),
                       "banco": r["Banco"], "titular": r["Titular"]})
    return linhas


def parcelas_futuras(transacoes):
    """Calcula o que ainda falta pagar. Nada é gravado no banco."""
    grupos = {}
    for t in transacoes:
        if t["tipo"] == "Despesa" and int(t.get("total_parcelas") or 1) > 1:
            chave = (t["conta_id"], simples(t["descricao"]), int(t["total_parcelas"]),
                     round(float(t["valor"]), 2))
            grupos.setdefault(chave, []).append(t)

    futuras = []
    for (conta_id, _, total, valor), itens in grupos.items():
        ultima = max(str(t["data_transacao"])[:10] for t in itens)
        for t in itens:  # só o registro mais recente de cada compra
            atual = int(t.get("parcela_atual") or 1)
            if str(t["data_transacao"])[:10] != ultima or atual >= total:
                continue
            fim = pd.Timestamp(ultima) + pd.DateOffset(months=total - atual)
            for k in range(1, total - atual + 1):
                data = pd.Timestamp(ultima) + pd.DateOffset(months=k)
                futuras.append({"compra": t["id"], "mes": data.strftime("%Y-%m"),
                                "conta_id": conta_id, "descricao": t["descricao"], "valor": valor,
                                "parcela": f"{atual + k}/{total}", "termina": fim.strftime("%Y-%m")})
    return futuras


def mes_br(mes):
    return f"{mes[5:]}/{mes[:4]}"


def sugerir_categoria(linha, categorias, historico):
    anterior = historico.get((simples(linha["descricao"]), linha["tipo"]))
    if anterior:
        return anterior
    for _, tipo, no_extrato, no_nome in REGRAS:
        if tipo == linha["tipo"] and re.search(no_extrato, simples(linha["texto"])):
            for c in categorias:
                if c["tipo"] == tipo and re.search(no_nome, simples(c["nome"])):
                    return c["nome"]
    return None


def buscar_transacoes():
    """Busca tudo em blocos (o Supabase limita cada resposta)"""
    todas = []
    while True:
        bloco = (supabase.table("transacoes").select("*")
                 .order("data_transacao", desc=True).order("id")
                 .range(len(todas), len(todas) + 999).execute().data)
        todas += bloco
        if len(bloco) < 1000:
            return todas


@st.cache_resource
def init_connection():
    url: str = st.secrets["SUPABASE_URL"]
    key: str = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)


supabase: Client = init_connection()
hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).date()

st.title("Finanças do Casal")
st.caption("Wilson & Solange · Controle financeiro")

# Mensagem de confirmação após salvar
if "aviso" in st.session_state:
    st.toast(st.session_state.pop("aviso"), icon="✅")

usuarios_data = supabase.table("usuarios").select("*").execute().data
contas_data = supabase.table("contas_cartoes").select("*").execute().data
categorias_data = supabase.table("categorias").select("*").execute().data

mapa_usuarios = {u["nome"]: u["id"] for u in usuarios_data}
donos = {u["id"]: u["nome"] for u in usuarios_data}
repetidos = Counter(c["nome"] for c in contas_data)
rotulos_contas = {
    c["id"]: (f'{c["nome"]} ({donos.get(c.get("dono_id"), "Conjunta").split()[0]})'
              if repetidos[c["nome"]] > 1 else c["nome"])
    for c in contas_data
}
mapa_contas = {rotulo: id_ for id_, rotulo in rotulos_contas.items()}
transacoes_data = buscar_transacoes()

aba_lancar, aba_importar, aba_resumo, aba_parcelas, aba_contas = st.tabs(
    ["Novo lançamento", "Importar", "Resumo", "Parcelas", "Contas e cartões"])

# ---------- RESUMO ----------
with aba_resumo:
    if not transacoes_data:
        st.info("Nenhum lançamento ainda. Use a aba **Novo lançamento** para começar.")
    else:
        df = pd.DataFrame(transacoes_data)
        df["data_transacao"] = pd.to_datetime(df["data_transacao"])
        df["valor"] = df["valor"].astype(float)
        df["Quem"] = df["usuario_id"].map({u["id"]: u["nome"] for u in usuarios_data})
        df["Conta"] = df["conta_id"].map(rotulos_contas)
        df["Categoria"] = df["categoria_id"].map({c["id"]: c["nome"] for c in categorias_data})
        df["mes"] = df["data_transacao"].dt.strftime("%Y-%m")

        col_mes, col_escopo = st.columns(2)
        mes_atual = hoje.strftime("%Y-%m")
        meses = sorted(set(df["mes"]) | {mes_atual}, reverse=True)
        mes = col_mes.selectbox("Mês", meses, index=meses.index(mes_atual),
                                format_func=lambda m: f"{m[5:]}/{m[:4]}")
        escopo_filtro = col_escopo.selectbox("Visão", ["Todos", "Casa/Compartilhado", "Individual"])

        if escopo_filtro != "Todos":
            df = df[df["escopo"] == escopo_filtro]
        mes_anterior = str(pd.Period(mes, freq="M") - 1)
        anterior = df[(df["mes"] == mes_anterior) & (df["tipo"] == "Despesa")]
        df = df[df["mes"] == mes]

        receitas = df.loc[df["tipo"] == "Receita", "valor"].sum()
        despesas = df.loc[df["tipo"] == "Despesa", "valor"].sum()

        m1, m2, m3 = st.columns(3)
        m1.metric("Receitas", brl(receitas), border=True)
        m2.metric("Despesas", brl(despesas), border=True)
        m3.metric("Saldo", brl(receitas - despesas), border=True)

        if df.empty:
            st.info("Sem lançamentos neste período.")
        else:
            gastos = df[df["tipo"] == "Despesa"]
            if despesas > 0:
                st.subheader("Despesas por categoria")
                total = gastos.groupby("Categoria")["valor"].sum().sort_values(ascending=False)
                for categoria, valor_cat in total.items():
                    parte = float(valor_cat / despesas)
                    rotulo = f"{categoria}: {brl(valor_cat)} ({parte:.0%})".replace("$", "\\$")
                    st.progress(min(max(parte, 0.0), 1.0), text=rotulo)

            if not gastos.empty:
                st.subheader("Onde mais gastou")
                locais = (gastos.groupby("descricao")["valor"].agg(["count", "sum"])
                          .sort_values("sum", ascending=False).head(10).reset_index())
                locais.columns = ["Local", "Vezes", "Total"]
                st.dataframe(locais.style.format({"Total": brl}), hide_index=True, width="stretch")

            if not gastos.empty and not anterior.empty:
                st.subheader("Comparação com o mês anterior")
                comp = pd.DataFrame({
                    "Mês anterior": anterior.groupby("Categoria")["valor"].sum(),
                    "Este mês": gastos.groupby("Categoria")["valor"].sum(),
                }).fillna(0)
                comp["Diferença"] = comp["Este mês"] - comp["Mês anterior"]
                st.dataframe(comp.sort_values("Diferença", ascending=False).style.format(brl),
                             width="stretch")

            st.subheader("Lançamentos")
            tabela = df[["data_transacao", "descricao", "valor", "tipo", "Categoria", "Conta", "Quem", "escopo"]].copy()
            tabela.columns = ["Data", "Descrição", "Valor", "Tipo", "Categoria", "Conta", "Quem", "Escopo"]
            st.dataframe(
                tabela.style.format({"Valor": brl, "Data": lambda d: d.strftime("%d/%m/%Y")}),
                hide_index=True, width="stretch",
            )

            with st.expander("Excluir lançamentos"):
                st.caption("Mostra o mês e a visão escolhidos acima.")
                opcoes = {
                    r["id"]: f'{r["data_transacao"]:%d/%m} · {r["descricao"]} · {brl(r["valor"])} · {r["Conta"]}'
                    for _, r in df.iterrows()
                }
                n_del = st.session_state.get("n_del", 0)
                apagar = st.multiselect("Lançamentos", list(opcoes), format_func=opcoes.get,
                                        placeholder="Digite para procurar", key=f"del_{n_del}")
                certeza = st.checkbox("Confirmo a exclusão (não dá para desfazer)", key=f"ok_{n_del}")
                if st.button("Excluir", disabled=not (apagar and certeza)):
                    supabase.table("transacoes").delete().in_("id", apagar).execute()
                    st.session_state["n_del"] = n_del + 1
                    st.session_state["aviso"] = f"{len(apagar)} lançamento(s) excluído(s)."
                    st.rerun()

# ---------- NOVO LANÇAMENTO ----------
with aba_lancar:
    if not contas_data:
        st.warning("Cadastre primeiro uma conta ou cartão na aba **Contas e cartões**.")
    else:
        # Fora do formulário para a lista de categorias atualizar na hora
        tipo = st.radio("Tipo", ["Despesa", "Receita"], horizontal=True)
        cats = {c["nome"]: c["id"] for c in categorias_data if c["tipo"] == tipo}

        with st.form("form_transacao", clear_on_submit=False):
            n = st.session_state.get("n_form", 0)  # muda após salvar, para limpar os campos
            descricao = st.text_input("Descrição", placeholder="Ex.: Mercado, conta de luz, salário",
                                      key=f"desc_{n}")

            col1, col2 = st.columns(2)
            valor = col1.number_input("Valor (R$) · se parcelado, o de cada parcela", min_value=0.01, value=None, step=10.0,
                                      format="%.2f", placeholder="0,00", key=f"valor_{n}")
            data_transacao = col2.date_input("Data", value=hoje, format="DD/MM/YYYY")

            col3, col4 = st.columns(2)
            categoria_nome = col3.selectbox("Categoria", list(cats))
            conta_nome = col4.selectbox("Conta / cartão", list(mapa_contas))

            col5, col6 = st.columns(2)
            usuario_nome = col5.selectbox("Quem lançou?", list(mapa_usuarios))
            escopo = col6.selectbox("Escopo", ["Casa/Compartilhado", "Individual"])

            total_parcelas = st.number_input("Número de parcelas (1 = à vista)",
                                             min_value=1, max_value=48, value=1, step=1,
                                             key=f"parc_{n}")

            if st.form_submit_button("Salvar lançamento", type="primary", width="stretch"):
                if not descricao.strip() or valor is None:
                    st.error("Preencha a descrição e o valor.")
                elif categoria_nome is None or usuario_nome is None:
                    st.error("Falta cadastrar categoria ou usuário.")
                else:
                    supabase.table("transacoes").insert({
                        "descricao": descricao.strip(),
                        "valor": float(valor),
                        "data_transacao": str(data_transacao),
                        "tipo": tipo,
                        "escopo": escopo,
                        "parcela_atual": 1,
                        "total_parcelas": int(total_parcelas),
                        "usuario_id": mapa_usuarios[usuario_nome],
                        "conta_id": mapa_contas[conta_nome],
                        "categoria_id": cats[categoria_nome],
                    }).execute()
                    st.session_state["n_form"] = n + 1
                    st.session_state["aviso"] = "Lançamento salvo."
                    st.rerun()

# ---------- IMPORTAR EXTRATO ----------
with aba_importar:
    st.caption("Extrato do Banco do Brasil ou fatura de cartão (CSV)")

    existentes = {(simples(c["nome"]), c["tipo"]) for c in categorias_data}
    faltam = [(nome, tipo) for nome, tipo, _, no_nome in REGRAS
              if not any(t == tipo and re.search(no_nome, n) for n, t in existentes)]
    with st.expander("Categorias"):
        if faltam:
            st.write("Sugeridas que faltam: " + ", ".join(n for n, _ in faltam))
            if st.button("Criar as sugeridas"):
                supabase.table("categorias").insert(
                    [{"nome": n, "tipo": t} for n, t in faltam]).execute()
                st.rerun()
        with st.form("form_categoria", clear_on_submit=True):
            nova = st.text_input("Nova categoria")
            tipo_nova = st.selectbox("Tipo da categoria", ["Despesa", "Receita"])
            if st.form_submit_button("Criar") and nova.strip():
                if (simples(nova), tipo_nova) in existentes:
                    st.error("Essa categoria já existe.")
                else:
                    supabase.table("categorias").insert(
                        {"nome": nova.strip(), "tipo": tipo_nova}).execute()
                    st.rerun()

    if not mapa_contas or not mapa_usuarios:
        st.warning("Cadastre uma conta antes de importar.")
    else:
        nomes = list(mapa_contas)
        padrao = next((i for i, n in enumerate(nomes) if simples(n) == "BANCO DO BRASIL"), 0)
        conta_imp = st.selectbox("Conta do extrato (ignorado para fatura)", nomes, index=padrao)
        col_q, col_e = st.columns(2)
        quem_imp = col_q.selectbox("Titular do extrato", list(mapa_usuarios))
        escopo_imp = col_e.selectbox("Escopo dos lançamentos", ["Casa/Compartilhado", "Individual"])
        arquivo = st.file_uploader("Arquivo CSV", type="csv",
                                   key=f"arq_{st.session_state.get('n_imp', 0)}")

        linhas = []
        if arquivo:
            try:
                bruto = arquivo.getvalue()
                if bruto.lstrip(b"\xef\xbb\xbf").startswith(b"Vencimento;"):
                    linhas = ler_fatura(bruto)
                    for l in linhas:  # escolhe o cartão e a pessoa pelo titular
                        pessoa = next((u for u in usuarios_data
                                       if simples(u["nome"]).startswith(simples(l["titular"]))), None)
                        cartao = next((c for c in contas_data if pessoa
                                       and c.get("dono_id") == pessoa["id"]
                                       and c["tipo"] == "Cartão de Crédito"
                                       and simples(l["banco"]) in simples(c["nome"])), None)
                        if not cartao:
                            raise ValueError(f'Cadastre o cartão {l["banco"]} de {l["titular"]}.')
                        l["conta_id"], l["usuario_id"] = cartao["id"], pessoa["id"]
                else:
                    linhas = ler_extrato_bb(bruto, list(mapa_usuarios))
                    for l in linhas:
                        l["conta_id"], l["usuario_id"] = mapa_contas[conta_imp], mapa_usuarios[quem_imp]
            except (ValueError, KeyError) as erro:
                linhas = []
                st.error(f"Não consegui ler o arquivo. {erro}")

        if linhas:
            id_cat = {c["id"]: c["nome"] for c in categorias_data}
            historico = {}
            for t in reversed(transacoes_data):  # o mais recente prevalece
                if t.get("categoria_id") in id_cat:
                    historico[(simples(t["descricao"]), t["tipo"])] = id_cat[t["categoria_id"]]
            ja = Counter((t["conta_id"], str(t["data_transacao"])[:10],
                          round(float(t["valor"]), 2), t["tipo"]) for t in transacoes_data)

            tabela = []
            for l in linhas:
                k = (l["conta_id"], str(l["data"]), round(l["valor"], 2), l["tipo"])
                obs = l["obs"]
                if ja[k] > 0:
                    ja[k] -= 1
                    obs = "Já lançado?"
                tabela.append({"Importar": not obs, "Data": l["data"], "Descrição": l["descricao"],
                               "Valor": l["valor"], "Tipo": l["tipo"],
                               "Categoria": sugerir_categoria(l, categorias_data, historico),
                               "Conta": rotulos_contas[l["conta_id"]], "Observação": obs})

            st.write("Confira e escolha a categoria de cada linha marcada.")
            editada = st.data_editor(
                pd.DataFrame(tabela), hide_index=True, width="stretch",
                key=f"ed_{arquivo.file_id}_{linhas[0]['conta_id']}",
                disabled=["Data", "Descrição", "Valor", "Tipo", "Conta", "Observação"],
                column_config={
                    "Data": st.column_config.DateColumn(format="DD/MM/YYYY"),
                    "Valor": st.column_config.NumberColumn("Valor (R$)", format="%.2f"),
                    "Categoria": st.column_config.SelectboxColumn(
                        options=sorted({c["nome"] for c in categorias_data})),
                },
            )

            marcadas = editada[editada["Importar"]]
            ids = {(c["nome"], c["tipo"]): c["id"] for c in categorias_data}
            pendentes = sum((r["Categoria"], r["Tipo"]) not in ids for _, r in marcadas.iterrows())
            total_d = marcadas.loc[marcadas["Tipo"] == "Despesa", "Valor"].sum()
            total_r = marcadas.loc[marcadas["Tipo"] == "Receita", "Valor"].sum()
            st.write(f"{len(marcadas)} marcadas · Despesas {brl(total_d)} · "
                     f"Receitas {brl(total_r)}".replace("$", "\\$"))
            if pendentes:
                st.warning(f"Faltam {pendentes} linhas com categoria válida para o tipo (despesa ou receita).")

            if st.button("Salvar importação", type="primary", width="stretch",
                         disabled=bool(pendentes) or marcadas.empty):
                supabase.table("transacoes").insert([{
                    "descricao": r["Descrição"], "valor": float(r["Valor"]),
                    "data_transacao": str(r["Data"])[:10], "tipo": r["Tipo"], "escopo": escopo_imp,
                    "parcela_atual": linhas[i].get("parcela", 1),
                    "total_parcelas": linhas[i].get("parcelas", 1),
                    "usuario_id": linhas[i]["usuario_id"], "conta_id": linhas[i]["conta_id"],
                    "categoria_id": ids[(r["Categoria"], r["Tipo"])],
                } for i, r in marcadas.iterrows()]).execute()
                st.session_state["n_imp"] = st.session_state.get("n_imp", 0) + 1
                st.session_state["aviso"] = f"{len(marcadas)} lançamentos importados."
                st.rerun()

# ---------- PARCELAS FUTURAS ----------
with aba_parcelas:
    mes_hoje = hoje.strftime("%Y-%m")
    futuras = [f for f in parcelas_futuras(transacoes_data) if f["mes"] >= mes_hoje]
    if not futuras:
        st.info("Nenhuma parcela futura. Importe uma fatura ou lance uma compra parcelada.")
    else:
        fut = pd.DataFrame(futuras)
        fut["Cartão"] = fut["conta_id"].map(rotulos_contas)
        cartao = st.selectbox("Cartão ou conta", ["Todos"] + sorted(fut["Cartão"].unique()))
        if cartao != "Todos":
            fut = fut[fut["Cartão"] == cartao]

        por_mes = fut.groupby("mes")["valor"].sum()
        c1, c2 = st.columns(2)
        c1.metric("Ainda falta pagar", brl(fut["valor"].sum()), border=True)
        c2.metric(f"Parcelas de {mes_br(por_mes.index[0])}", brl(por_mes.iloc[0]), border=True)

        st.subheader("Já comprometido por mês")
        for mes_f, total_f in por_mes.items():
            texto = f"{mes_br(mes_f)}: {brl(total_f)}".replace("$", "\\$")
            st.progress(float(total_f / por_mes.max()), text=texto)

        st.subheader("Quando cada compra termina")
        compras = (fut.groupby(["compra", "descricao", "Cartão", "valor", "termina"])
                   .agg(faltam=("mes", "size"), restante=("valor", "sum"), proxima=("parcela", "first"))
                   .reset_index().sort_values(["termina", "descricao"]))
        compras["termina"] = compras["termina"].map(mes_br)
        compras = compras[["descricao", "Cartão", "proxima", "valor", "faltam", "restante", "termina"]]
        compras.columns = ["Compra", "Cartão", "Próxima", "Parcela (R$)", "Faltam", "Restante", "Última em"]
        st.dataframe(compras.style.format({"Parcela (R$)": brl, "Restante": brl}),
                     hide_index=True, width="stretch")

        st.subheader("Detalhe de um mês")
        mes_det = st.selectbox("Mês da parcela", list(por_mes.index), format_func=mes_br)
        det = fut[fut["mes"] == mes_det][["descricao", "Cartão", "parcela", "valor"]].copy()
        det.columns = ["Compra", "Cartão", "Parcela", "Valor"]
        st.dataframe(det.style.format({"Valor": brl}), hide_index=True, width="stretch")

# ---------- CONTAS E CARTÕES ----------
with aba_contas:
    if contas_data:
        nomes_donos = {u["id"]: u["nome"] for u in usuarios_data}
        st.dataframe(
            pd.DataFrame([{"Nome": c["nome"], "Tipo": c["tipo"],
                           "Titular": nomes_donos.get(c.get("dono_id"), "Conjunta")}
                          for c in contas_data]),
            hide_index=True, width="stretch",
        )

    with st.expander("Adicionar conta ou cartão", expanded=not contas_data):
        with st.form("form_conta", clear_on_submit=True):
            nome_conta = st.text_input("Nome", placeholder="Ex.: Nubank Wilson, Itaú Solange")
            tipo_conta = st.selectbox("Tipo", ["Conta Corrente", "Cartão de Crédito", "Dinheiro/Pix"])
            dono_nome = st.selectbox("Titular", ["Conjunta (Ambos)"] + list(mapa_usuarios))

            if st.form_submit_button("Adicionar", type="primary", width="stretch"):
                if not nome_conta.strip():
                    st.error("Digite o nome da conta ou cartão.")
                else:
                    supabase.table("contas_cartoes").insert({
                        "nome": nome_conta.strip(),
                        "tipo": tipo_conta,
                        "dono_id": mapa_usuarios.get(dono_nome),
                    }).execute()
                    st.session_state["aviso"] = "Conta cadastrada."
                    st.rerun()
