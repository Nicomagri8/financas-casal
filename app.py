import streamlit as st
import pandas as pd
from datetime import date
from supabase import create_client, Client

# Configuração da página (otimizada para PC e Celular)
st.set_page_config(page_title="Finanças do Casal", page_icon="💰", layout="centered")

# Conexão com o Supabase
@st.cache_resource
def init_connection():
    url: str = st.secrets["SUPABASE_URL"]
    key: str = st.secrets["SUPABASE_KEY"]
    return create_client(url, key)

supabase: Client = init_connection()

st.title("💰 Finanças do Casal")

# Carregar dados auxiliares (Usuários, Contas e Categorias)
usuarios_data = supabase.table("usuarios").select("*").execute().data
contas_data = supabase.table("contas_cartoes").select("*").execute().data
categorias_data = supabase.table("categorias").select("*").execute().data

# Dicionários para facilitar a exibição nos menus
mapa_usuarios = {u["nome"]: u["id"] for u in usuarios_data}
mapa_contas = {c["nome"]: c["id"] for c in contas_data}

# Criação das 3 abas principais
aba_lancar, aba_resumo, aba_contas = st.tabs(["📝 Novo Lançamento", "📊 Resumo & Extrato", "💳 Contas e Cartões"])

# ==========================================
# ABA 1: NOVO LANÇAMENTO
# ==========================================
with aba_lancar:
    st.subheader("Registrar Movimentação")
    
    if not contas_data:
        st.warning("⚠️ Cadastre primeiro uma conta ou cartão na aba **💳 Contas e Cartões** ao lado.")
    else:
        with st.form("form_transacao", clear_on_submit=True):
            col1, col2 = st.columns(2)
            with col1:
                tipo = st.selectbox("Tipo", ["Despesa", "Receita"])
            with col2:
                escopo = st.selectbox("Escopo", ["Casa/Compartilhado", "Individual"])
                
            descricao = st.text_input("Descrição (ex: Mercado, Conta de Luz, Salário)")
            
            col3, col4 = st.columns(2)
            with col3:
                valor = st.number_input("Valor (R$)", min_value=0.01, format="%.2f", step=10.0)
            with col4:
                data_transacao = st.date_input("Data", value=date.today(), format="DD/MM/YYYY")
                
            # Filtra categorias conforme Receita ou Despesa
            cats_filtradas = {c["nome"]: c["id"] for c in categorias_data if c["tipo"] == tipo}
            categoria_nome = st.selectbox("Categoria", list(cats_filtradas.keys()))
            
            col5, col6 = st.columns(2)
            with col5:
                usuario_nome = st.selectbox("Quem lançou?", list(mapa_usuarios.keys()))
            with col6:
                conta_nome = st.selectbox("Conta / Cartão", list(mapa_contas.keys()))
                
            total_parcelas = st.number_input("Número de parcelas (1 = à vista)", min_value=1, max_value=48, value=1, step=1)
            
            enviado = st.form_submit_button("💾 Salvar Lançamento", use_container_width=True)
            
            if enviado:
                if not descricao.strip():
                    st.error("Por favor, preencha a descrição.")
                else:
                    novo_registro = {
                        "descricao": descricao.strip(),
                        "valor": float(valor),
                        "data_transacao": str(data_transacao),
                        "tipo": tipo,
                        "escopo": escopo,
                        "parcela_atual": 1,
                        "total_parcelas": int(total_parcelas),
                        "usuario_id": mapa_usuarios[usuario_nome],
                        "conta_id": mapa_contas[conta_nome],
                        "categoria_id": cats_filtradas[categoria_nome]
                    }
                    supabase.table("transacoes").insert(novo_registro).execute()
                    st.success(f"✅ **{descricao}** (R$ {valor:.2f}) salvo com sucesso!")

# ==========================================
# ABA 2: RESUMO & EXTRATO
# ==========================================
with aba_resumo:
    st.subheader("Visão Geral")
    
    transacoes_data = supabase.table("transacoes").select("*").order("data_transacao", desc=True).execute().data
    
    if not transacoes_data:
        st.info("Nenhum lançamento registrado ainda. Use a primeira aba para começar!")
    else:
        df = pd.DataFrame(transacoes_data)
        
        # Mapear IDs para nomes legíveis
        id_para_usuario = {u["id"]: u["nome"] for u in usuarios_data}
        id_para_conta = {c["id"]: c["nome"] for c in contas_data}
        id_para_cat = {cat["id"]: cat["nome"] for cat in categorias_data}
        
        df["Quem"] = df["usuario_id"].map(id_para_usuario)
        df["Conta"] = df["conta_id"].map(id_para_conta)
        df["Categoria"] = df["categoria_id"].map(id_para_cat)
        
        # Filtro rápido por escopo
        filtro_escopo = st.radio("Filtrar visão:", ["Todos", "Casa/Compartilhado", "Individual"], horizontal=True)
        if filtro_escopo != "Todos":
            df = df[df["escopo"] == filtro_escopo]
            
        # Métricas principais
        receitas = df[df["tipo"] == "Receita"]["valor"].sum()
        despesas = df[df["tipo"] == "Despesa"]["valor"].sum()
        saldo = receitas - despesas
        
        m1, m2, m3 = st.columns(3)
        m1.metric("Receitas", f"R$ {receitas:,.2f}")
        m2.metric("Despesas", f"R$ {despesas:,.2f}")
        m3.metric("Saldo", f"R$ {saldo:,.2f}")
        
        st.divider()
        st.write("**Últimos Lançamentos**")
        
        # Tabela formatada para exibição
        df_exibir = df[["data_transacao", "descricao", "valor", "tipo", "escopo", "Categoria", "Conta", "Quem"]].copy()
        df_exibir.columns = ["Data", "Descrição", "Valor (R$)", "Tipo", "Escopo", "Categoria", "Conta", "Quem"]
        st.dataframe(df_exibir, use_container_width=True, hide_index=True)

# ==========================================
# ABA 3: CONTAS E CARTÕES
# ==========================================
with aba_contas:
    st.subheader("Cadastrar Nova Conta ou Cartão")
    with st.form("form_conta", clear_on_submit=True):
        nome_conta = st.text_input("Nome (ex: Nubank Wilson, Itaú Solange, Dinheiro)")
        tipo_conta = st.selectbox("Tipo", ["Conta Corrente", "Cartão de Crédito", "Dinheiro/Pix"])
        dono_nome = st.selectbox("Titular", ["Conjunta (Ambos)"] + list(mapa_usuarios.keys()))
        
        salvar_conta = st.form_submit_button("➕ Adicionar Conta/Cartão", use_container_width=True)
        
        if salvar_conta:
            if not nome_conta.strip():
                st.error("Digite o nome da conta ou cartão.")
            else:
                dono_id = None if dono_nome == "Conjunta (Ambos)" else mapa_usuarios[dono_nome]
                supabase.table("contas_cartoes").insert({
                    "nome": nome_conta.strip(),
                    "tipo": tipo_conta,
                    "dono_id": dono_id
                }).execute()
                st.success(f"Conta **{nome_conta}** cadastrada! Atualize a página (R) para usá-la.")
                
    if contas_data:
        st.write("**Contas e Cartões Cadastrados:**")
        for c in contas_data:
            st.write(f"- **{c['nome']}** ({c['tipo']})")
