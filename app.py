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
mapa_contas = {c["nome"]: c["id"] for c in contas_data}

aba_lancar, aba_resumo, aba_contas = st.tabs(["Novo lançamento", "Resumo", "Contas e cartões"])

# ---------- RESUMO ----------
with aba_resumo:
    transacoes_data = (supabase.table("transacoes").select("*")
                       .order("data_transacao", desc=True).execute().data)

    if not transacoes_data:
        st.info("Nenhum lançamento ainda. Use a aba **Novo lançamento** para começar.")
    else:
        df = pd.DataFrame(transacoes_data)
        df["data_transacao"] = pd.to_datetime(df["data_transacao"])
        df["valor"] = df["valor"].astype(float)
        df["Quem"] = df["usuario_id"].map({u["id"]: u["nome"] for u in usuarios_data})
        df["Conta"] = df["conta_id"].map({c["id"]: c["nome"] for c in contas_data})
        df["Categoria"] = df["categoria_id"].map({c["id"]: c["nome"] for c in categorias_data})
        df["mes"] = df["data_transacao"].dt.strftime("%Y-%m")

        col_mes, col_escopo = st.columns(2)
        mes_atual = hoje.strftime("%Y-%m")
        meses = sorted(set(df["mes"]) | {mes_atual}, reverse=True)
        mes = col_mes.selectbox("Mês", meses, index=meses.index(mes_atual),
                                format_func=lambda m: f"{m[5:]}/{m[:4]}")
        escopo_filtro = col_escopo.selectbox("Visão", ["Todos", "Casa/Compartilhado", "Individual"])

        df = df[df["mes"] == mes]
        if escopo_filtro != "Todos":
            df = df[df["escopo"] == escopo_filtro]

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

            st.subheader("Lançamentos")
            tabela = df[["data_transacao", "descricao", "valor", "tipo", "Categoria", "Conta", "Quem", "escopo"]].copy()
            tabela.columns = ["Data", "Descrição", "Valor", "Tipo", "Categoria", "Conta", "Quem", "Escopo"]
            st.dataframe(
                tabela.style.format({"Valor": brl, "Data": lambda d: d.strftime("%d/%m/%Y")}),
                hide_index=True, width="stretch",
            )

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
            valor = col1.number_input("Valor (R$)", min_value=0.01, value=None, step=10.0,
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
