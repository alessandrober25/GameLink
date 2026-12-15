import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
if str(RAIZ_PROJETO) not in sys.path:
    sys.path.insert(0, str(RAIZ_PROJETO))

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from core.ferramentas_cultura import obter_detalhes_completos_rawg, buscar_midia_completa_obra

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SQLITE_PATH = RAIZ_PROJETO / "gamelink_figma.db"

mcp = FastMCP("GameLinkCulturalMCP")

STATUS_VALIDOS = {"jogando", "finalizado", "quero_jogar"}
CATEGORIAS_FEED = {"jogos", "filmes", "livros", "musica", "historia"}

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
                max_size=5,
                kwargs={"row_factory": dict_row, "prepare_threshold": None},
            )
        except ImportError:
            _usar_pool = False
    return _pg_pool


def _executar_sql(query: str, params: tuple = (), fetch: bool = False):
    if DATABASE_URL:
        pg_query = query.replace("?", "%s")
        pool = _get_pg_pool()
        if pool:
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(pg_query, params)
                    res = cur.fetchall() if fetch else None
                conn.commit()
                return res
        else:
            import psycopg
            from psycopg.rows import dict_row

            with psycopg.connect(DATABASE_URL, row_factory=dict_row, prepare_threshold=None) as conn:
                with conn.cursor() as cur:
                    cur.execute(pg_query, params)
                    res = cur.fetchall() if fetch else None
                conn.commit()
                return res
    else:
        conn = sqlite3.connect(SQLITE_PATH)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(query, params)
        rows = [dict(r) for r in cur.fetchall()] if fetch else None
        conn.commit()
        conn.close()
        return rows


def _garantir_coluna(tabela: str, coluna: str, definicao: str):
    try:
        if DATABASE_URL:
            _executar_sql(f"ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS {coluna} {definicao};")
        else:
            cols = _executar_sql(f"PRAGMA table_info({tabela});", fetch=True) or []
            if not any(c["name"] == coluna for c in cols):
                _executar_sql(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {definicao};")
    except Exception:
        pass


def inicializar_banco():
    serial = "SERIAL PRIMARY KEY" if DATABASE_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ts = "TIMESTAMP DEFAULT CURRENT_TIMESTAMP" if DATABASE_URL else "DATETIME DEFAULT CURRENT_TIMESTAMP"

    _executar_sql(f"""
        CREATE TABLE IF NOT EXISTS usuarios (
            id {serial},
            nome TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            senha_hash TEXT NOT NULL,
            palavra_chave_recuperacao TEXT DEFAULT '',
            criado_em {ts}
        );
    """)

    _executar_sql(f"""
        CREATE TABLE IF NOT EXISTS backlog_jogos (
            id {serial},
            user_id INTEGER DEFAULT 1,
            rawg_id INTEGER,
            titulo TEXT NOT NULL,
            status TEXT NOT NULL,
            plataforma TEXT DEFAULT 'PC',
            tempo_jogo TEXT DEFAULT '',
            nota INTEGER DEFAULT 0,
            anotacao TEXT DEFAULT '',
            tag_principal TEXT DEFAULT '',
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

    _executar_sql(f"""
        CREATE TABLE IF NOT EXISTS discovery_feed (
            id {serial},
            user_id INTEGER DEFAULT 1,
            titulo_obra TEXT NOT NULL,
            subtitulo_autor TEXT DEFAULT '',
            ano TEXT DEFAULT '',
            categoria TEXT NOT NULL,
            jogo_origem TEXT NOT NULL,
            porque_conecta TEXT NOT NULL,
            descricao_obra TEXT DEFAULT '',
            screenshots_json TEXT DEFAULT '[]',
            video_url TEXT DEFAULT '',
            destaque INTEGER DEFAULT 0,
            imagem_url TEXT DEFAULT '',
            preview_url TEXT DEFAULT '',
            criado_em {ts}
        );
    """)

    _executar_sql(f"""
        CREATE TABLE IF NOT EXISTS perfil_cultural (
            id {serial},
            user_id INTEGER DEFAULT 1,
            tag TEXT NOT NULL,
            categoria_tag TEXT DEFAULT 'Temas históricos',
            jogo_origem TEXT DEFAULT 'Sessão recente',
            criado_em {ts}
        );
    """)

    _executar_sql(f"""
        CREATE TABLE IF NOT EXISTS colecoes (
            id {serial},
            user_id INTEGER DEFAULT 1,
            nome TEXT NOT NULL,
            descricao TEXT DEFAULT '',
            capa_url TEXT DEFAULT '',
            criado_em {ts}
        );
    """)

    _executar_sql(f"""
        CREATE TABLE IF NOT EXISTS colecao_itens (
            id {serial},
            colecao_id INTEGER NOT NULL,
            feed_id INTEGER NOT NULL,
            adicionado_em {ts}
        );
    """)

    # Migrações seguras caso as tabelas já existam no Neon/SQLite
    _garantir_coluna("usuarios", "palavra_chave_recuperacao", "TEXT DEFAULT ''")
    _garantir_coluna("backlog_jogos", "rawg_id", "INTEGER")
    _garantir_coluna("backlog_jogos", "anotacao", "TEXT DEFAULT ''")


inicializar_banco()


@mcp.tool()
def consultar_contexto_usuario(user_id: int = 1) -> str:
    """
    Lê o Perfil Cultural, o Backlog (com anotações do usuário) e a lista de obras JÁ EXISTENTES no Discovery
    para evitar qualquer recomendação duplicada.
    """
    perfil = _executar_sql(
        "SELECT tag, categoria_tag FROM perfil_cultural WHERE user_id = ? ORDER BY id DESC",
        (user_id,),
        fetch=True,
    ) or []
    jogos = _executar_sql(
        "SELECT titulo, status, tempo_jogo, nota, anotacao FROM backlog_jogos WHERE user_id = ? ORDER BY atualizado_em DESC",
        (user_id,),
        fetch=True,
    ) or []
    ja_recomendados = _executar_sql(
        "SELECT titulo_obra, categoria, jogo_origem FROM discovery_feed WHERE user_id = ? ORDER BY id DESC",
        (user_id,),
        fetch=True,
    ) or []

    tags_str = ", ".join(f"{p['tag']} [{p['categoria_tag']}]" for p in perfil) or "Ainda não há interesses salvos."
    jogos_str = "\n".join(
        f"- [{j['status'].upper()}] {j['titulo']} (Tempo: {j['tempo_jogo'] or 'N/A'} | Nota: {j['nota'] or 'N/A'}"
        + (f" | Nota pessoal: {j['anotacao']}" if j.get("anotacao") else "")
        + ")"
        for j in jogos
    ) or "Backlog vazio."
    rec_str = "\n".join(
        f"- {r['titulo_obra']} ({r['categoria']}, origem: {r['jogo_origem']})"
        for r in ja_recomendados
    ) or "Nenhuma obra recomendada ainda."

    return (
        f"=== PERFIL CULTURAL ===\n{tags_str}\n\n"
        f"=== BACKLOG DO JOGADOR ===\n{jogos_str}\n\n"
        f"=== OBRAS JÁ NO DISCOVERY (PROIBIDO REPETIR) ===\n{rec_str}"
    )


@mcp.tool()
def atualizar_perfil_cultural(
    novas_tags: str,
    categoria_tag: str = "Temas históricos",
    jogo_origem: str = "Sessão com o curador",
    user_id: int = 1,
) -> str:
    """Salva novos interesses no Perfil Cultural ('Temas históricos', 'Estilos de narrativa' ou 'Ritmo de gameplay')."""
    cats_validas = {"Temas históricos", "Estilos de narrativa", "Ritmo de gameplay"}
    cat = categoria_tag if categoria_tag in cats_validas else "Temas históricos"

    lista = [t.strip() for t in novas_tags.split(",") if len(t.strip()) >= 2]
    adicionadas = []
    for tag in lista:
        existe = _executar_sql(
            "SELECT id FROM perfil_cultural WHERE user_id = ? AND LOWER(tag) = LOWER(?)",
            (user_id, tag),
            fetch=True,
        )
        if not existe:
            _executar_sql(
                "INSERT INTO perfil_cultural (user_id, tag, categoria_tag, jogo_origem) VALUES (?, ?, ?, ?)",
                (user_id, tag, cat, jogo_origem.strip()),
            )
            adicionadas.append(tag)

    return f"Perfil atualizado em '{cat}': {', '.join(adicionadas) or 'tags já existentes'}."


@mcp.tool()
async def salvar_jogo_backlog(
    titulo: str,
    status: str,
    tempo_jogo: str = "",
    nota: int = 0,
    tag_principal: str = "",
    user_id: int = 1,
) -> str:
    """Salva ou atualiza um jogo no Backlog ('jogando', 'finalizado' ou 'quero_jogar')."""
    st = status.strip().lower()
    if st == "zerado":
        st = "finalizado"
    if st not in STATUS_VALIDOS:
        return f"ERRO: Status inválido. Use: {sorted(STATUS_VALIDOS)}."

    existentes = _executar_sql(
        "SELECT * FROM backlog_jogos WHERE user_id = ? AND LOWER(titulo) = LOWER(?)",
        (user_id, titulo.strip()),
        fetch=True,
    )

    if existentes:
        atual = existentes[0]
        _executar_sql(
            """
            UPDATE backlog_jogos
               SET status = ?,
                   tempo_jogo = ?,
                   nota = ?,
                   tag_principal = ?,
                   atualizado_em = CURRENT_TIMESTAMP
             WHERE id = ?
            """,
            (
                st,
                tempo_jogo.strip() or atual.get("tempo_jogo") or "",
                nota if nota > 0 else (atual.get("nota") or 0),
                tag_principal.strip() or atual.get("tag_principal") or "",
                atual["id"],
            ),
        )
        return f"Jogo '{atual['titulo']}' atualizado para '{st}'."

    dados = await obter_detalhes_completos_rawg(titulo.strip())
    nome_oficial = dados.get("titulo") or titulo.strip()

    _executar_sql(
        """
        INSERT INTO backlog_jogos
        (user_id, rawg_id, titulo, status, plataforma, tempo_jogo, nota, tag_principal, capa_url, screenshots_json, trailer_url, metacritic, lancamento, desenvolvedora, descricao)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            dados.get("rawg_id"),
            nome_oficial,
            st,
            dados.get("plataformas", "PC"),
            tempo_jogo.strip(),
            nota,
            tag_principal.strip() or (dados.get("generos", "").split(",")[0].strip() if dados.get("generos") else "Aventura"),
            dados.get("capa_url", ""),
            json.dumps(dados.get("screenshots", [])),
            dados.get("trailer_url", ""),
            dados.get("metacritic"),
            dados.get("lancamento", ""),
            dados.get("desenvolvedora", ""),
            dados.get("descricao", ""),
        ),
    )
    return f"Jogo '{nome_oficial}' adicionado ao Backlog em '{st}'!"


@mcp.tool()
async def publicar_lote_discovery_feed(
    jogo_origem: str,
    recomendacoes_json: str,
    user_id: int = 1,
) -> str:
    """
    Publica múltiplas recomendações culturais no Discovery em paralelo (bloqueando duplicatas por título).
    `recomendacoes_json` deve ser uma string JSON com lista de objetos:
    [{"titulo_obra": "...", "subtitulo_autor": "...", "ano": "...", "categoria": "filmes|jogos|livros|musica|historia", "porque_conecta": "..."}]
    """
    try:
        itens = json.loads(recomendacoes_json)
        if not isinstance(itens, list):
            return "ERRO: recomendacoes_json deve ser uma lista JSON."
    except Exception as e:
        return f"ERRO ao ler JSON: {e}"

    # Filtra categorias válidas e bloqueia títulos que já existem no Discovery do usuário
    existentes_rows = _executar_sql(
        "SELECT LOWER(titulo_obra) AS t FROM discovery_feed WHERE user_id = ?",
        (user_id,),
        fetch=True,
    ) or []
    titulos_existentes = {r["t"] for r in existentes_rows}

    novos_itens = []
    vistos_lote = set()
    for it in itens:
        cat = str(it.get("categoria", "")).strip().lower()
        titulo_obra = str(it.get("titulo_obra", "")).strip()
        chave = titulo_obra.lower()
        if cat in CATEGORIAS_FEED and titulo_obra and chave not in titulos_existentes and chave not in vistos_lote:
            vistos_lote.add(chave)
            novos_itens.append(it)

    if not novos_itens:
        return "Nenhuma obra nova para publicar (todas já existiam no Discovery)."

    midias = await asyncio.gather(
        *(buscar_midia_completa_obra(str(it["titulo_obra"]).strip(), str(it["categoria"]).strip().lower(), str(it("descricao_obra", "")).strip(),) for it in novos_itens)
    )

    salvos = []
    for it, midia in zip(novos_itens, midias):
        titulo_obra = str(it["titulo_obra"]).strip()
        cat = str(it["categoria"]).strip().lower()
        _executar_sql(
            """
            INSERT INTO discovery_feed
            (user_id, titulo_obra, subtitulo_autor, ano, categoria, jogo_origem, porque_conecta, descricao_obra, screenshots_json, video_url, destaque, imagem_url, preview_url)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                user_id,
                titulo_obra,
                str(it.get("subtitulo_autor", "")).strip(),
                str(it.get("ano", "")).strip(),
                cat,
                jogo_origem.strip(),
                str(it.get("porque_conecta", "")).strip(),
                midia.get("descricao_obra", ""),
                json.dumps(midia.get("screenshots", [])),
                midia.get("video_url", ""),
                midia.get("imagem_url", ""),
                midia.get("preview_url", ""),
            ),
        )
        salvos.append(f"{titulo_obra} ({cat})")

    return f"Publicadas {len(salvos)} obras inéditas no Discovery: {', '.join(salvos)}."


if __name__ == "__main__":
    mcp.run(transport="stdio")