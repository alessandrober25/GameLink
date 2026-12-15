import asyncio
import difflib
import hashlib
import json
import os
import random
import re
import sqlite3
from pathlib import Path
from dotenv import find_dotenv, load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from core.servicos import (
    buscar_jogos_catalogo,
    cruzar_jogos_cultural,
    enriquecer_midia_item,
    executar_chat_curadoria_stream,
    gerar_curadoria_unica,
    obter_ficha_jogo,
    obter_screenshots_jogo_por_nome,
)


def _carregar_env() -> None:
    try:
        caminho = find_dotenv(usecwd=True) or find_dotenv()
    except Exception:
        caminho = ""
    load_dotenv(caminho or None)


_carregar_env()

BASE_DIR = Path(__file__).resolve().parent
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SQLITE_PATH = BASE_DIR / "gamelink_local.db"

_pg_pool = None
_usar_pool = True


def _get_pg_pool():
    global _pg_pool, _usar_pool
    if _pg_pool is None and DATABASE_URL and _usar_pool:
        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            _pg_pool = ConnectionPool(
                conninfo=DATABASE_URL,
                min_size=1,
                max_size=6,
                kwargs={"row_factory": dict_row, "prepare_threshold": None},
            )
        except ImportError:
            _usar_pool = False
    return _pg_pool


def _sql(query: str, params: tuple = (), fetch: bool = False):
    if DATABASE_URL:
        query_pg = query.replace("?", "%s")
        pool = _get_pg_pool()
        if pool:
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(query_pg, params)
                    res = cur.fetchall() if fetch else None
                conn.commit()
            return res
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(DATABASE_URL, row_factory=dict_row, prepare_threshold=None) as conn:
            with conn.cursor() as cur:
                cur.execute(query_pg, params)
                res = cur.fetchall() if fetch else None
            conn.commit()
        return res

    conn = sqlite3.connect(SQLITE_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(query, params)
    rows = [dict(r) for r in cur.fetchall()] if fetch else None
    conn.commit()
    conn.close()
    return rows


def _garantir_tabelas():
    serial = "SERIAL PRIMARY KEY" if DATABASE_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ts = "TIMESTAMP DEFAULT CURRENT_TIMESTAMP" if DATABASE_URL else "DATETIME DEFAULT CURRENT_TIMESTAMP"

    _sql(f"""
        CREATE TABLE IF NOT EXISTS usuarios (
            id {serial},
            nome TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            senha_hash TEXT NOT NULL
        );
    """)
    _sql(f"""
        CREATE TABLE IF NOT EXISTS backlog_jogos (
            id {serial},
            user_id INTEGER NOT NULL DEFAULT 1,
            titulo TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'quero_jogar',
            plataforma TEXT DEFAULT 'PC',
            generos TEXT DEFAULT '',
            nota INTEGER DEFAULT 0,
            tempo_jogo TEXT DEFAULT '',
            anotacao TEXT DEFAULT '',
            capa_url TEXT DEFAULT '',
            screenshots_json TEXT DEFAULT '[]',
            trailer_url TEXT DEFAULT '',
            metacritic INTEGER,
            lancamento TEXT DEFAULT '',
            desenvolvedora TEXT DEFAULT '',
            descricao TEXT DEFAULT '',
            atualizado_em {ts}
        );
    """)
    _sql(f"""
        CREATE TABLE IF NOT EXISTS discovery_feed (
            id {serial},
            user_id INTEGER NOT NULL DEFAULT 1,
            jogo_origem TEXT NOT NULL,
            categoria TEXT NOT NULL,
            titulo_obra TEXT NOT NULL,
            subtitulo_autor TEXT DEFAULT '',
            ano TEXT DEFAULT '',
            porque_conecta TEXT NOT NULL,
            descricao_obra TEXT DEFAULT '',
            imagem_url TEXT DEFAULT '',
            preview_url TEXT DEFAULT '',
            video_url TEXT DEFAULT '',
            screenshots_json TEXT DEFAULT '[]',
            metadata_json TEXT DEFAULT '{{}}',
            favorito BOOLEAN DEFAULT FALSE
        );
    """)
    _sql(f"""
        CREATE TABLE IF NOT EXISTS chat_conversas (
            id {serial},
            user_id INTEGER NOT NULL DEFAULT 1,
            jogo_id INTEGER,
            titulo TEXT NOT NULL,
            jogo_ativo TEXT DEFAULT '',
            atualizado_em {ts}
        );
    """)
    _sql(f"""
        CREATE TABLE IF NOT EXISTS chat_mensagens (
            id {serial},
            conversa_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            conteudo TEXT NOT NULL,
            rec_ids_json TEXT DEFAULT '[]',
            criado_em {ts}
        );
    """)

    if DATABASE_URL:
        _sql("ALTER TABLE discovery_feed ADD COLUMN IF NOT EXISTS favorito BOOLEAN DEFAULT FALSE;")
        _sql("ALTER TABLE discovery_feed ADD COLUMN IF NOT EXISTS metadata_json TEXT DEFAULT '{}';")
        _sql("ALTER TABLE backlog_jogos ADD COLUMN IF NOT EXISTS generos TEXT DEFAULT '';")
        _sql("ALTER TABLE backlog_jogos ADD COLUMN IF NOT EXISTS anotacao TEXT DEFAULT '';")
        _sql("ALTER TABLE chat_conversas ADD COLUMN IF NOT EXISTS jogo_ativo TEXT DEFAULT '';")
        _sql("ALTER TABLE backlog_jogos DROP CONSTRAINT IF EXISTS backlog_jogos_titulo_key;")
        try:
            _sql("CREATE UNIQUE INDEX IF NOT EXISTS idx_backlog_user_titulo ON backlog_jogos (user_id, LOWER(titulo));")
        except Exception:
            pass
    else:
        for tabela, col, defn in [
            ("discovery_feed", "favorito", "BOOLEAN DEFAULT 0"),
            ("discovery_feed", "metadata_json", "TEXT DEFAULT '{}'"),
            ("backlog_jogos", "generos", "TEXT DEFAULT ''"),
            ("backlog_jogos", "anotacao", "TEXT DEFAULT ''"),
            ("chat_conversas", "jogo_ativo", "TEXT DEFAULT ''"),
        ]:
            cols = _sql(f"PRAGMA table_info({tabela});", fetch=True) or []
            if not any(c["name"] == col for c in cols):
                _sql(f"ALTER TABLE {tabela} ADD COLUMN {col} {defn};")


_garantir_tabelas()
app = FastAPI(title="GameLink")


def _hash_senha(senha: str) -> str:
    return hashlib.sha256(f"gamelink_salt_{senha}".encode("utf-8")).hexdigest()


def _parse_item(row: dict) -> dict:
    item = dict(row)
    raw = item.pop("screenshots_json", "[]")
    try:
        item["screenshots"] = json.loads(raw or "[]")
    except Exception:
        item["screenshots"] = []
    raw_meta = item.pop("metadata_json", "{}")
    try:
        item["metadata"] = json.loads(raw_meta or "{}")
    except Exception:
        item["metadata"] = {}
    if "favorito" in item:
        item["favorito"] = bool(item["favorito"])
    for dt_col in ("criado_em", "atualizado_em"):
        if item.get(dt_col) is not None:
            item[dt_col] = str(item[dt_col])
    return item


def _parse_mensagem(row: dict) -> dict:
    m = dict(row)
    raw_ids = m.pop("rec_ids_json", "[]")
    try:
        m["rec_ids"] = json.loads(raw_ids or "[]")
    except Exception:
        m["rec_ids"] = []
    if m.get("criado_em") is not None:
        m["criado_em"] = str(m["criado_em"])
    return m


def _serializar_conversa(row: dict) -> dict:
    c = dict(row)
    if c.get("atualizado_em") is not None:
        c["atualizado_em"] = str(c["atualizado_em"])
    return c


def _detectar_e_atualizar_status_jogo(
    user_id: int,
    mensagem: str,
    jogos_rows: list[dict],
    jogo_id: int | None = None,
    jogo_em_discussao: str = "",
) -> dict | None:
    """Atualiza o status do jogo na estante quando o usuario relata conclusao ou inicio no chat."""
    texto = (mensagem or "").lower().strip()
    if not texto or not jogos_rows:
        return None

    novo_status = None
    if re.search(r"\b(finalizei|zerei|terminei|fechei|completei|platinei|acabei de zerar|acabei de finalizar)\b", texto):
        novo_status = "finalizado"
    elif re.search(r"\b(estou jogando|comecei a jogar|jogando agora|voltei a jogar)\b", texto):
        novo_status = "jogando"
    elif re.search(r"\b(quero jogar|vou jogar|pretendo jogar|coloca na lista)\b", texto):
        novo_status = "quero_jogar"

    if not novo_status:
        return None

    alvo = None
    if jogo_id is not None:
        alvo = next((j for j in jogos_rows if j["id"] == jogo_id), None)

    if not alvo:
        for j in sorted(jogos_rows, key=lambda x: len(x["titulo"]), reverse=True):
            if j["titulo"].lower() in texto:
                alvo = j
                break

    if not alvo:
        # Match aproximado para pequenos erros de digitacao (ex: "Ghost of Tshushima")
        trecho_sem_verbo = re.sub(
            r"\b(finalizei|zerei|terminei|fechei|completei|platinei|estou jogando|comecei a jogar|quero jogar|vou jogar|pretendo jogar|o jogo|jogo)\b",
            " ",
            texto,
        )
        trecho_sem_verbo = re.split(r"[,.;!?]", trecho_sem_verbo)[0].strip()
        melhor_ratio = 0.0
        for j in jogos_rows:
            t_low = j["titulo"].lower()
            ratio = difflib.SequenceMatcher(None, trecho_sem_verbo, t_low).ratio()
            if ratio > melhor_ratio and ratio >= 0.78:
                melhor_ratio = ratio
                alvo = j

    if not alvo and jogo_em_discussao:
        alvo = next((j for j in jogos_rows if j["titulo"].lower() == jogo_em_discussao.lower()), None)

    if not alvo:
        return None

    if alvo["status"] != novo_status:
        _sql(
            "UPDATE backlog_jogos SET status = ?, atualizado_em = CURRENT_TIMESTAMP WHERE id = ?",
            (novo_status, alvo["id"]),
        )
        alvo["status"] = novo_status

    return {"id": alvo["id"], "titulo": alvo["titulo"], "status": novo_status}


class AuthPayload(BaseModel):
    nome: str = ""
    email: str
    senha: str


class NovoJogoPayload(BaseModel):
    user_id: int = 1
    jogo_ref: str = ""
    titulo: str
    status: str = "quero_jogar"
    capa_url: str = ""
    plataformas: str = "PC"
    generos: str = ""
    lancamento: str = ""
    metacritic: int | None = None
    desenvolvedora: str = ""
    descricao: str = ""
    trailer_url: str = ""
    screenshots: list[str] = []
    anotacao: str = ""


class AtualizarJogoPayload(BaseModel):
    status: str
    nota: int = 0
    tempo_jogo: str = ""
    anotacao: str = ""


class ChatPayload(BaseModel):
    user_id: int = 1
    mensagem: str
    conversa_id: int | None = None
    jogo_id: int | None = None
    pedir_recomendacoes: bool = False


class RenomearConversaPayload(BaseModel):
    titulo: str


class CruzarJogosPayload(BaseModel):
    user_id: int = 1
    jogo_id_1: int | None = None
    jogo_id_2: int | None = None


@app.get("/")
def home():
    return FileResponse(str(BASE_DIR / "static" / "index.html"))


# ================= AUTH =================

@app.post("/api/auth/cadastro")
def cadastro(payload: AuthPayload):
    nome = payload.nome.strip()
    email = payload.email.strip().lower()
    if len(nome) < 2 or len(payload.senha) < 4:
        raise HTTPException(status_code=400, detail="Informe nome valido e senha com 4+ caracteres.")
    if _sql("SELECT id FROM usuarios WHERE email = ?", (email,), fetch=True):
        raise HTTPException(status_code=400, detail="E-mail ja cadastrado.")
    _sql(
        "INSERT INTO usuarios (nome, email, senha_hash) VALUES (?, ?, ?)",
        (nome, email, _hash_senha(payload.senha)),
    )
    user = _sql("SELECT id, nome, email FROM usuarios WHERE email = ?", (email,), fetch=True)[0]
    return {"user": user}


@app.post("/api/auth/login")
def login(payload: AuthPayload):
    email = payload.email.strip().lower()
    rows = _sql("SELECT id, nome, email, senha_hash FROM usuarios WHERE email = ?", (email,), fetch=True)
    if not rows or rows[0]["senha_hash"] != _hash_senha(payload.senha):
        raise HTTPException(status_code=401, detail="E-mail ou senha invalidos.")
    u = rows[0]
    return {"user": {"id": u["id"], "nome": u["nome"], "email": u["email"]}}


# ================= CATALOGO & ESTANTE =================

@app.get("/api/catalogo/buscar")
async def buscar_catalogo(q: str = ""):
    return {"resultados": await buscar_jogos_catalogo(q, limite=8)}


@app.get("/api/catalogo/ficha/{jogo_ref}")
async def ficha_catalogo(jogo_ref: str):
    dados = await obter_ficha_jogo(jogo_ref)
    if not dados:
        raise HTTPException(status_code=404, detail="Ficha nao encontrada.")
    return dados


@app.get("/api/estado")
def obter_estado(user_id: int = 1):
    jogos_raw = _sql(
        "SELECT * FROM backlog_jogos WHERE user_id = ? ORDER BY atualizado_em DESC",
        (user_id,),
        fetch=True,
    ) or []
    feed_raw = _sql(
        "SELECT * FROM discovery_feed WHERE user_id = ? ORDER BY id DESC",
        (user_id,),
        fetch=True,
    ) or []
    conversas_raw = _sql(
        "SELECT id, user_id, jogo_id, titulo, jogo_ativo, atualizado_em FROM chat_conversas WHERE user_id = ? ORDER BY atualizado_em DESC, id DESC LIMIT 50",
        (user_id,),
        fetch=True,
    ) or []

    return {
        "jogos": [_parse_item(j) for j in jogos_raw],
        "feed": [_parse_item(f) for f in feed_raw],
        "conversas": [_serializar_conversa(c) for c in conversas_raw],
    }


@app.post("/api/backlog")
async def adicionar_jogo(payload: NovoJogoPayload):
    titulo = payload.titulo.strip()
    descricao = payload.descricao
    capa_url = payload.capa_url
    plataformas = payload.plataformas
    generos = payload.generos
    lancamento = payload.lancamento
    metacritic = payload.metacritic
    desenvolvedora = payload.desenvolvedora
    trailer_url = payload.trailer_url
    screenshots = payload.screenshots

    if (not descricao or not screenshots) and payload.jogo_ref:
        det = await obter_ficha_jogo(payload.jogo_ref)
        if det:
            descricao = descricao or det.get("descricao", "")
            capa_url = capa_url or det.get("capa_url", "")
            plataformas = det.get("plataformas") or plataformas or "PC"
            generos = generos or det.get("generos", "")
            lancamento = lancamento or det.get("lancamento", "")
            metacritic = metacritic if metacritic is not None else det.get("metacritic")
            desenvolvedora = desenvolvedora or det.get("desenvolvedora", "")
            trailer_url = trailer_url or det.get("trailer_url", "")
            screenshots = screenshots or det.get("screenshots", [])

    existe = _sql(
        "SELECT id FROM backlog_jogos WHERE user_id = ? AND LOWER(titulo) = LOWER(?)",
        (payload.user_id, titulo),
        fetch=True,
    )
    if existe:
        rows = _sql(
            """
            UPDATE backlog_jogos
               SET status = ?,
                   anotacao = CASE WHEN ? <> '' THEN ? ELSE anotacao END,
                   atualizado_em = CURRENT_TIMESTAMP
             WHERE id = ?
            RETURNING *
            """,
            (payload.status, payload.anotacao.strip(), payload.anotacao.strip(), existe[0]["id"]),
            fetch=True,
        )
        return {"ok": True, "jogo": _parse_item(rows[0]) if rows else None}

    rows = _sql(
        """
        INSERT INTO backlog_jogos
        (user_id, titulo, status, plataforma, generos, anotacao, capa_url, screenshots_json, trailer_url, metacritic, lancamento, desenvolvedora, descricao)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING *
        """,
        (
            payload.user_id,
            titulo,
            payload.status,
            plataformas or "PC",
            generos,
            payload.anotacao.strip(),
            capa_url,
            json.dumps(screenshots or []),
            trailer_url,
            metacritic,
            lancamento,
            desenvolvedora,
            descricao,
        ),
        fetch=True,
    )
    return {"ok": True, "jogo": _parse_item(rows[0]) if rows else None}


@app.patch("/api/backlog/{jogo_id}")
def atualizar_jogo(jogo_id: int, payload: AtualizarJogoPayload):
    _sql(
        """
        UPDATE backlog_jogos
           SET status = ?, nota = ?, tempo_jogo = ?, anotacao = ?, atualizado_em = CURRENT_TIMESTAMP
         WHERE id = ?
        """,
        (payload.status, payload.nota, payload.tempo_jogo.strip(), payload.anotacao.strip(), jogo_id),
    )
    return {"ok": True}


@app.delete("/api/backlog/{jogo_id}")
def remover_jogo(jogo_id: int):
    _sql("DELETE FROM backlog_jogos WHERE id = ?", (jogo_id,))
    return {"ok": True}


@app.post("/api/feed/{feed_id}/favorito")
def alternar_favorito(feed_id: int):
    rows = _sql("SELECT favorito FROM discovery_feed WHERE id = ?", (feed_id,), fetch=True)
    if not rows:
        raise HTTPException(status_code=404, detail="Item nao encontrado.")
    novo_valor = not bool(rows[0]["favorito"])
    _sql("UPDATE discovery_feed SET favorito = ? WHERE id = ?", (novo_valor, feed_id))
    return {"favorito": novo_valor}


@app.delete("/api/feed/{feed_id}")
def remover_recomendacao(feed_id: int):
    _sql("DELETE FROM discovery_feed WHERE id = ?", (feed_id,))
    return {"ok": True}


# ================= CRUZAMENTO DE DNA DO BACKLOG =================

@app.post("/api/curadoria/cruzar")
async def cruzar_dna_backlog(payload: CruzarJogosPayload):
    jogos_rows = _sql(
        "SELECT * FROM backlog_jogos WHERE user_id = ? ORDER BY atualizado_em DESC",
        (payload.user_id,),
        fetch=True,
    ) or []
    if len(jogos_rows) < 2:
        raise HTTPException(status_code=400, detail="Adicione pelo menos 2 jogos na estante para cruzar o DNA cultural.")

    j1 = next((j for j in jogos_rows if j["id"] == payload.jogo_id_1), None)
    j2 = next((j for j in jogos_rows if j["id"] == payload.jogo_id_2 and j["id"] != payload.jogo_id_1), None)
    if not j1 or not j2:
        escolhidos = random.sample(jogos_rows, 2)
        j1, j2 = escolhidos[0], escolhidos[1]

    feed_rows = _sql(
        "SELECT titulo_obra FROM discovery_feed WHERE user_id = ? ORDER BY id DESC LIMIT 40",
        (payload.user_id,),
        fetch=True,
    ) or []
    existentes_lower = {r["titulo_obra"].lower() for r in feed_rows}

    sintese = await cruzar_jogos_cultural(
        jogo_a=j1,
        jogo_b=j2,
        obras_ja_recomendadas=[r["titulo_obra"] for r in feed_rows],
    )

    shots_a = json.loads(j1.get("screenshots_json") or "[]")[:1]
    shots_b = json.loads(j2.get("screenshots_json") or "[]")[:1]
    shots_combinados = (shots_a + shots_b)[:2]

    novos_validos = [
        r for r in sintese["recomendacoes"]
        if r.titulo_obra.strip().lower() not in existentes_lower
    ]

    enriquecidos = await asyncio.gather(
        *(enriquecer_midia_item(r, jogo_screenshots=shots_combinados) for r in novos_validos)
    )
    enriquecidos = [item for item in enriquecidos if item is not None][:3]

    origem_cruzada = f"{j1['titulo']} × {j2['titulo']}"
    itens_gerados = []
    for item in enriquecidos:
        rows = _sql(
            """
            INSERT INTO discovery_feed
            (user_id, jogo_origem, categoria, titulo_obra, subtitulo_autor, ano, porque_conecta, descricao_obra, imagem_url, preview_url, video_url, screenshots_json, metadata_json, favorito)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING *
            """,
            (
                payload.user_id,
                origem_cruzada,
                item["categoria"],
                item["titulo_obra"],
                item["subtitulo_autor"],
                item["ano"],
                item["porque_conecta"],
                item["descricao_obra"],
                item["imagem_url"],
                item["preview_url"],
                item["video_url"],
                json.dumps(item["screenshots"]),
                json.dumps(item.get("metadata") or {}),
                False if DATABASE_URL else 0,
            ),
            fetch=True,
        )
        if rows:
            itens_gerados.append(_parse_item(rows[0]))

    return {
        "jogo_1": {"id": j1["id"], "titulo": j1["titulo"], "capa_url": j1.get("capa_url", "")},
        "jogo_2": {"id": j2["id"], "titulo": j2["titulo"], "capa_url": j2.get("capa_url", "")},
        "titulo_sintese": sintese["titulo_sintese"],
        "analise_dna": sintese["analise_dna"],
        "cards": itens_gerados,
    }


# ================= CONVERSAS & CHAT COM STREAMING SSE =================

@app.get("/api/chat/conversas/{conversa_id}")
def obter_conversa(conversa_id: int, user_id: int | None = None):
    if user_id is not None:
        convs = _sql(
            "SELECT id, user_id, jogo_id, titulo, jogo_ativo, atualizado_em FROM chat_conversas WHERE id = ? AND user_id = ?",
            (conversa_id, user_id),
            fetch=True,
        ) or []
    else:
        convs = _sql(
            "SELECT id, user_id, jogo_id, titulo, jogo_ativo, atualizado_em FROM chat_conversas WHERE id = ?",
            (conversa_id,),
            fetch=True,
        ) or []
    if not convs:
        raise HTTPException(status_code=404, detail="Conversa nao encontrada.")
    msgs = _sql(
        "SELECT id, conversa_id, role, conteudo, rec_ids_json, criado_em FROM chat_mensagens WHERE conversa_id = ? ORDER BY id ASC",
        (conversa_id,),
        fetch=True,
    ) or []
    return {
        "conversa": _serializar_conversa(convs[0]),
        "mensagens": [_parse_mensagem(m) for m in msgs],
    }


@app.patch("/api/chat/conversas/{conversa_id}")
def renomear_conversa(conversa_id: int, payload: RenomearConversaPayload):
    titulo = payload.titulo.strip()[:80]
    if not titulo:
        raise HTTPException(status_code=400, detail="Titulo invalido.")
    _sql(
        "UPDATE chat_conversas SET titulo = ?, atualizado_em = CURRENT_TIMESTAMP WHERE id = ?",
        (titulo, conversa_id),
    )
    return {"ok": True}


@app.delete("/api/chat/conversas/{conversa_id}")
def excluir_conversa(conversa_id: int):
    _sql("DELETE FROM chat_mensagens WHERE conversa_id = ?", (conversa_id,))
    _sql("DELETE FROM chat_conversas WHERE id = ?", (conversa_id,))
    return {"ok": True}


def _preparar_contexto_chat(payload: ChatPayload) -> dict:
    jogos_rows = _sql(
        "SELECT id, titulo, status, plataforma, generos, lancamento, desenvolvedora, tempo_jogo, nota, anotacao, descricao, screenshots_json FROM backlog_jogos WHERE user_id = ? ORDER BY atualizado_em DESC LIMIT 30",
        (payload.user_id,),
        fetch=True,
    ) or []
    feed_rows = _sql(
        "SELECT titulo_obra FROM discovery_feed WHERE user_id = ? ORDER BY id DESC LIMIT 40",
        (payload.user_id,),
        fetch=True,
    ) or []

    conversa = None
    if payload.conversa_id is not None:
        convs = _sql("SELECT * FROM chat_conversas WHERE id = ?", (payload.conversa_id,), fetch=True) or []
        if convs:
            conversa = convs[0]

    jogo_id_efetivo = payload.jogo_id if payload.jogo_id is not None else (conversa["jogo_id"] if conversa else None)
    jogo_foco = None
    if jogo_id_efetivo is not None:
        jogo_foco = next((j for j in jogos_rows if j["id"] == jogo_id_efetivo), None)
        if not jogo_foco:
            found = _sql("SELECT * FROM backlog_jogos WHERE id = ?", (jogo_id_efetivo,), fetch=True)
            if found:
                jogo_foco = found[0]

    jogo_em_discussao = (jogo_foco["titulo"] if jogo_foco else "") or (conversa.get("jogo_ativo") if conversa else "") or ""

    jogo_atualizado = _detectar_e_atualizar_status_jogo(
        user_id=payload.user_id,
        mensagem=payload.mensagem,
        jogos_rows=jogos_rows,
        jogo_id=jogo_id_efetivo,
        jogo_em_discussao=jogo_em_discussao,
    )
    if jogo_atualizado and not jogo_foco:
        jogo_foco = next((j for j in jogos_rows if j["id"] == jogo_atualizado["id"]), None)
        if jogo_foco:
            jogo_em_discussao = jogo_foco["titulo"]

    if not conversa:
        titulo_inicial = (
            f"Sobre {jogo_foco['titulo']}"
            if jogo_foco
            else (payload.mensagem.strip()[:48] + ("..." if len(payload.mensagem.strip()) > 48 else ""))
        ) or "Nova conversa"
        rows_conv = _sql(
            """
            INSERT INTO chat_conversas (user_id, jogo_id, titulo, jogo_ativo)
            VALUES (?, ?, ?, ?)
            RETURNING *
            """,
            (
                payload.user_id,
                jogo_foco["id"] if jogo_foco else jogo_id_efetivo,
                titulo_inicial,
                jogo_foco["titulo"] if jogo_foco else "",
            ),
            fetch=True,
        )
        conversa = rows_conv[0]

    msgs_raw = _sql(
        "SELECT role, conteudo FROM chat_mensagens WHERE conversa_id = ? ORDER BY id DESC LIMIT 8",
        (conversa["id"],),
        fetch=True,
    ) or []
    hist = [{"role": m["role"], "content": m["conteudo"]} for m in reversed(msgs_raw)]

    return {
        "conversa": _serializar_conversa(conversa),
        "jogos_rows": jogos_rows,
        "jogos_backlog": [r["titulo"] for r in jogos_rows],
        "obras_existentes": [r["titulo_obra"] for r in feed_rows],
        "jogo_foco": jogo_foco,
        "jogo_em_discussao": jogo_em_discussao,
        "jogo_atualizado": jogo_atualizado,
        "hist": hist,
    }


async def _persistir_recomendacoes_e_mensagens(
    payload: ChatPayload,
    ctx: dict,
    texto_resposta: str,
    identificado: str,
    recs: list,
) -> tuple[dict, list[dict]]:
    conversa = ctx["conversa"]
    conversa_id = conversa["id"]
    jogo_foco = ctx["jogo_foco"]
    jogos_rows = ctx["jogos_rows"]
    obras_existentes = ctx["obras_existentes"]
    jogo_em_discussao = ctx["jogo_em_discussao"]

    existentes_lower = {t.lower() for t in obras_existentes}
    vistos_lote: set[str] = set()
    novos_validos = []
    for r in recs:
        chave_obra = r.titulo_obra.strip().lower()
        if chave_obra and chave_obra not in existentes_lower and chave_obra not in vistos_lote:
            vistos_lote.add(chave_obra)
            novos_validos.append(r)

    itens_gerados: list[dict] = []
    origem = (
        (jogo_foco["titulo"] if jogo_foco else "")
        or identificado
        or jogo_em_discussao
        or "Curadoria"
    )

    if novos_validos:
        jogo_shots: list[str] = []
        if jogo_foco and jogo_foco.get("screenshots_json"):
            try:
                jogo_shots = json.loads(jogo_foco["screenshots_json"] or "[]")[:2]
            except Exception:
                jogo_shots = []
        if not jogo_shots:
            jogo_match = next((j for j in jogos_rows if j["titulo"].lower() == origem.lower()), None)
            if jogo_match and jogo_match.get("screenshots_json"):
                try:
                    jogo_shots = json.loads(jogo_match["screenshots_json"] or "[]")[:2]
                except Exception:
                    jogo_shots = []
        if not jogo_shots and origem != "Curadoria":
            jogo_shots = await obter_screenshots_jogo_por_nome(origem, limite=2)

        enriquecidos = await asyncio.gather(
            *(enriquecer_midia_item(r, jogo_screenshots=jogo_shots) for r in novos_validos)
        )
        enriquecidos = [item for item in enriquecidos if item is not None][:4]

        for item in enriquecidos:
            rows = _sql(
                """
                INSERT INTO discovery_feed
                (user_id, jogo_origem, categoria, titulo_obra, subtitulo_autor, ano, porque_conecta, descricao_obra, imagem_url, preview_url, video_url, screenshots_json, metadata_json, favorito)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING *
                """,
                (
                    payload.user_id,
                    origem,
                    item["categoria"],
                    item["titulo_obra"],
                    item["subtitulo_autor"],
                    item["ano"],
                    item["porque_conecta"],
                    item["descricao_obra"],
                    item["imagem_url"],
                    item["preview_url"],
                    item["video_url"],
                    json.dumps(item["screenshots"]),
                    json.dumps(item.get("metadata") or {}),
                    False if DATABASE_URL else 0,
                ),
                fetch=True,
            )
            if rows:
                itens_gerados.append(_parse_item(rows[0]))

    novo_jogo_ativo = (jogo_foco["titulo"] if jogo_foco else "") or identificado or jogo_em_discussao
    rec_ids = [it["id"] for it in itens_gerados]

    _sql(
        "INSERT INTO chat_mensagens (conversa_id, role, conteudo, rec_ids_json) VALUES (?, ?, ?, ?)",
        (conversa_id, "user", payload.mensagem, "[]"),
    )
    _sql(
        "INSERT INTO chat_mensagens (conversa_id, role, conteudo, rec_ids_json) VALUES (?, ?, ?, ?)",
        (conversa_id, "assistant", texto_resposta, json.dumps(rec_ids)),
    )
    rows_upd = _sql(
        """
        UPDATE chat_conversas
           SET jogo_ativo = ?, atualizado_em = CURRENT_TIMESTAMP
         WHERE id = ?
        RETURNING *
        """,
        (novo_jogo_ativo, conversa_id),
        fetch=True,
    )
    conversa_atualizada = _serializar_conversa(rows_upd[0]) if rows_upd else conversa
    return conversa_atualizada, itens_gerados


@app.post("/api/chat/stream")
async def chat_curadoria_stream(payload: ChatPayload):
    ctx = _preparar_contexto_chat(payload)

    async def event_generator():
        yield f"event: meta\ndata: {json.dumps({'conversa': ctx['conversa'], 'jogo_atualizado': ctx['jogo_atualizado']}, ensure_ascii=False, default=str)}\n\n"

        texto_visivel = ""
        identificado = ""
        recs = []
        sugestoes = []

        async for ev in executar_chat_curadoria_stream(
            mensagem_usuario=payload.mensagem,
            historico_recente=ctx["hist"],
            jogos_backlog=ctx["jogos_backlog"],
            obras_ja_recomendadas=ctx["obras_existentes"],
            jogo_foco=ctx["jogo_foco"],
            pedir_recomendacoes=payload.pedir_recomendacoes,
            jogo_em_discussao=ctx["jogo_em_discussao"],
        ):
            if ev["type"] == "token":
                yield f"event: token\ndata: {json.dumps({'text': ev['text']}, ensure_ascii=False)}\n\n"
            elif ev["type"] == "parsed":
                texto_visivel = ev["texto_visivel"]
                identificado = ev["jogo_identificado"]
                recs = ev["recomendacoes"]
                sugestoes = ev.get("sugestoes") or []

        conversa_upd, itens_gerados = await _persistir_recomendacoes_e_mensagens(
            payload=payload,
            ctx=ctx,
            texto_resposta=texto_visivel,
            identificado=identificado,
            recs=recs,
        )
        if itens_gerados:
            yield f"event: cards\ndata: {json.dumps({'cards': itens_gerados}, ensure_ascii=False, default=str)}\n\n"

        done_payload = {
            "conversa": conversa_upd,
            "resposta": texto_visivel,
            "sugestoes": sugestoes,
            "jogo_atualizado": ctx["jogo_atualizado"],
        }
        yield f"event: done\ndata: {json.dumps(done_payload, ensure_ascii=False, default=str)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/chat")
async def chat_curadoria(payload: ChatPayload):
    ctx = _preparar_contexto_chat(payload)
    resposta_ia = await gerar_curadoria_unica(
        mensagem_usuario=payload.mensagem,
        historico_recente=ctx["hist"],
        jogos_backlog=ctx["jogos_backlog"],
        obras_ja_recomendadas=ctx["obras_existentes"],
        jogo_foco=ctx["jogo_foco"],
        pedir_recomendacoes=payload.pedir_recomendacoes,
        jogo_em_discussao=ctx["jogo_em_discussao"],
    )
    conversa_upd, itens_gerados = await _persistir_recomendacoes_e_mensagens(
        payload=payload,
        ctx=ctx,
        texto_resposta=resposta_ia.mensagem_chat,
        identificado=resposta_ia.jogo_identificado.strip(),
        recs=resposta_ia.recomendacoes,
    )
    return {
        "conversa": conversa_upd,
        "resposta": resposta_ia.mensagem_chat,
        "sugestoes": resposta_ia.sugestoes_followup,
        "recomendacoes_geradas": itens_gerados,
        "jogo_atualizado": ctx["jogo_atualizado"],
    }